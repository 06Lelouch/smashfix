"""Word unigram/bigram language model (Norvig's Google-Web n-gram counts)
plus a character trigram model for judging how word-like an unknown token is.
"""
import math
import os
import pickle

import numpy as np

from keyboard_model import LETTERS, PAD

MAXLEN = 20


class LanguageModel:
    def __init__(self, data_dir, vocab_size=80000, backoff=0.4):
        cache = os.path.join(data_dir, "lm_cache.pkl")
        if os.path.exists(cache):
            with open(cache, "rb") as f:
                d = pickle.load(f)
        else:
            d = self._build(data_dir)
            with open(cache, "wb") as f:
                pickle.dump(d, f, protocol=pickle.HIGHEST_PROTOCOL)
        self.uni = d["uni"]
        self.bi = d["bi"]
        self.total = d["total"]
        self.start_total = d["start_total"]
        self.log_total = math.log(self.total)
        self.backoff_cost = -math.log(backoff)
        self._build_vocab(vocab_size)
        self._build_char_model()

    # ------------------------------------------------------------------ build
    @staticmethod
    def _build(data_dir):
        uni, total = {}, 0
        with open(os.path.join(data_dir, "count_1w.txt"), encoding="utf-8") as f:
            for line in f:
                w, c = line.rstrip("\n").split("\t")
                c = int(c)
                total += c
                w = w.lower()
                if w.isascii() and w.isalpha():
                    uni[w] = uni.get(w, 0) + c
        bi, start_total = {}, 0
        with open(os.path.join(data_dir, "count_2w.txt"), encoding="utf-8") as f:
            for line in f:
                k, c = line.rstrip("\n").rsplit("\t", 1)
                parts = k.lower().split(" ")
                if len(parts) != 2:
                    continue
                a, b = parts
                if not (b.isascii() and b.isalpha()):
                    continue
                if a != "<s>" and not (a.isascii() and a.isalpha()):
                    continue
                c = int(c)
                bi[(a, b)] = bi.get((a, b), 0) + c
                if a == "<s>":
                    start_total += c
        return dict(uni=uni, bi=bi, total=total, start_total=start_total)

    def _build_vocab(self, vocab_size):
        words = [w for w in self.uni if len(w) <= MAXLEN]
        words.sort(key=lambda w: -self.uni[w])
        words = words[:vocab_size]
        # single letters other than a/i are mostly noise as candidates
        words = [w for w in words if len(w) > 1 or w in ("a", "i")]
        self.vocab = words
        self.vocab_index = {w: i for i, w in enumerate(words)}
        n = len(words)
        codes = np.full((n, MAXLEN), PAD, dtype=np.int64)
        for i, w in enumerate(words):
            codes[i, : len(w)] = [ord(c) - 97 for c in w]
        self.codes = codes
        self.lens = np.array([len(w) for w in words], dtype=np.int64)
        self.vocab_ucost = np.array([self.ucost(w) for w in words], dtype=np.float32)
        self.by_len = {L: np.nonzero(self.lens == L)[0] for L in range(1, MAXLEN + 1)}

    def _build_char_model(self, k=0.3):
        # trigram over symbols: 0..25 letters, 26 = boundary, 27 = other
        counts = np.full((28, 28, 28), k, dtype=np.float64)
        for w in self.vocab[:60000]:
            s = [26, 26] + [ord(c) - 97 for c in w] + [26]
            for i in range(2, len(s)):
                counts[s[i - 2], s[i - 1], s[i]] += 1
        probs = counts / counts.sum(axis=2, keepdims=True)
        self.char_nll_table = -np.log(probs)

    # ------------------------------------------------------------------ query
    def known(self, w):
        return w in self.uni

    def ucost(self, w):
        c = self.uni.get(w)
        if not c:
            return 30.0
        return self.log_total - math.log(c)

    def count(self, w):
        if w == "<s>":
            return self.start_total
        return self.uni.get(w, 0)

    def cost(self, w, prev=None):
        """-ln P(w | prev) with stupid backoff."""
        if prev is not None:
            c2 = self.bi.get((prev, w))
            if c2:
                cp = self.count(prev)
                if cp > c2:
                    return math.log(cp) - math.log(c2)
                return 0.05
            return self.backoff_cost + self.ucost(w)
        return self.ucost(w)

    def char_nll(self, token):
        s = [26, 26] + [(ord(c) - 97) if c in LETTERS else 27 for c in token.lower()] + [26]
        t = self.char_nll_table
        return float(sum(t[s[i - 2], s[i - 1], s[i]] for i in range(2, len(s))))
