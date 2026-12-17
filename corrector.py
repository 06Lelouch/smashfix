"""Noisy-channel corrector.

score(word) = keyboard typo cost(typed | word) + LM cost(word | neighbours)

Decoded with forward-backward over a per-token candidate lattice, so every
proposed fix carries a posterior probability. A fix is applied only when that
posterior clears the mode's threshold -> false positives are explicitly
traded away for missed fixes.
"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from keyboard_model import BIG, PAD, TYPED_INDEX, CostModel, base_key
from lm import MAXLEN, LanguageModel
from spelling import Spelling

WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[';\[][A-Za-z0-9]+)*")
CODEY_RE = re.compile(r"[@/\\_=<>#$%&*+`~|{}^]|://|[A-Za-z0-9]\.[A-Za-z0-9]")
SENT_END_RE = re.compile(r"([.!?][\"')\]]*\s+|\n)\s*$")
# contractions are never corrected, but still give context to the next word
CONTRACTION_CTX = {"ll": "will", "re": "are", "ve": "have", "d": "would", "t": "not", "s": "is", "m": "am"}
# player ids / names: an unknown word right after one of these is left alone ("gg idolcon", "add tenz")
NAME_CUES = {"gg", "ggs", "wp", "vs", "versus", "ty", "thx", "add", "invite", "ping", "dm", "msg", "tag"}
# handle-shaped tokens: xxsniperxx, sooo, brrr
HANDLE_RE = re.compile(r"^xx|xx$|(.)\1\1")
CTX_WINDOW = 5  # words on each side counted as context for the AI model

ENGINE_DEFAULTS = dict(
    vocab_size=80000,
    top_k=12,
    band=2,               # max length difference typed vs intended
    complete_cost=0.3,    # extra cost when the last, unfinished token is a word prefix
    oov_base=4.0,         # keep-cost of an unknown token = oov_base + char_scale * char-trigram NLL
    char_scale=1.0,
    lm_weight=1.0,
    min_len=2,
    protect_names=True,   # capitalised words mid-sentence are left alone
    common_lo=11.0,       # unigram cost at/below which a real word is fully protected
    common_hi=16.0,       # ... above which it gets no extra protection
    skip_common=10.0,     # words this common are only checked for swapped letters (os -> so)
    swap_common=True,     # ... and not even that when False
    names_bonus=3.0,      # in chat apps full of player ids, changing an unknown or rare word costs this much more
    # edit budget: a fix may cost at most budget_base + budget_per_char * len(typed) in
    # keyboard-typo cost. Blocks 0 of 1506 real typo fixes in eval.py, but stops
    # keyboard mashes being turned into words (skdhfkjasdf -> discussed costs 29.7).
    budget_base=8.0,
    budget_per_char=1.5,
)

MODE_DEFAULTS = {
    # Tuned with eval.py (clean modern text + book text must stay untouched).
    # explicit trigger (keyboard smash / hotkey): user asked for fixes
    # swap_protect: share of common_penalty kept when a very common word is one letter
    # swap from another ("os" -> "so"). Only those one or two candidates are looked
    # at, so the guard can be lower. 0.25 made the first wrong fix, 0.5 none.
    "smash": dict(threshold=0.80, common_penalty=6.0, change_penalty=0.5,
                  oov_base=6.0, char_scale=0.6, swap_protect=0.5),
    # background auto-correct while typing: false positives are very bad
    "auto": dict(threshold=0.97, common_penalty=8.0, change_penalty=1.5,
                 oov_base=6.0, char_scale=0.75, swap_protect=0.5),
}


@dataclass
class TokenInfo:
    start: int
    end: int
    text: str
    protected: bool = False
    in_progress: bool = False
    replacement: str = ""
    posterior: float = 1.0
    changed: bool = False
    alternatives: list = field(default_factory=list)


def match_case(src: str, word: str) -> str:
    if len(src) > 1 and src.isupper():
        return word.upper()
    if src[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


class Corrector:
    def __init__(self, data_dir, engine=None, modes=None, cost_params=None, user_words=()):
        self.e = dict(ENGINE_DEFAULTS)
        if engine:
            self.e.update(engine)
        self.modes = {k: dict(v) for k, v in MODE_DEFAULTS.items()}
        for k, v in (modes or {}).items():
            self.modes.setdefault(k, {}).update(v)
        self.lm = LanguageModel(data_dir, vocab_size=self.e["vocab_size"])
        self.cm = CostModel(cost_params)
        self.user_words = {w.lower() for w in user_words}
        p = self.cm.p
        codes = self.lm.codes
        delc = np.full(codes.shape, p["del_base"], dtype=np.float32)
        delc[:, 1:][codes[:, 1:] == codes[:, :-1]] = p["del_double"]
        delc[codes == PAD] = BIG
        self.delc = delc
        self._gen = lru_cache(maxsize=20000)(self._generate)
        self.slm = None  # optional reranker, see slm.py
        self.bias = {}   # word -> learned keep bias in nats (memory.WordBias.values)
        self.spell = Spelling(self.lm.vocab_index)
        self.british = False  # spelling of fixes: colour/centre/realise, or color/center/realize

    # ----------------------------------------------------------- candidates
    def _generate(self, typed: str, prefix: bool):
        """Top-k vocabulary words for a normalised typed token.
        Returns [(word, channel_cost, completed)]."""
        t_idx = [TYPED_INDEX.get(c, -1) for c in typed]
        if -1 in t_idx:
            return []
        L, band = len(t_idx), self.e["band"]
        M = min(L + band, MAXLEN)
        lens_all = self.lm.lens
        if prefix:
            rows = np.nonzero(lens_all >= max(1, L - band))[0]
        else:
            rows = np.nonzero((lens_all >= max(1, L - band)) & (lens_all <= L + band))[0]
        if rows.size == 0:
            return []
        W = self.lm.codes[rows, :M]
        DEL = self.delc[rows, :M]
        lens = lens_all[rows]
        N = rows.size
        ins = self.cm.ins_costs(typed)
        sub = self.cm.sub
        letter = [ti if ti < 26 else -1 for ti in t_idx]

        D = np.full((L + 1, M + 1, N), BIG, dtype=np.float32)
        D[0, 0] = 0.0
        for j in range(1, min(M, band) + 1):
            D[0, j] = D[0, j - 1] + DEL[:, j - 1]
        for i in range(1, L + 1):
            subrow = sub[t_idx[i - 1]]
            trans = self.cm.trans_cost(typed[i - 2], typed[i - 1]) if i >= 2 else BIG
            jlo, jhi = max(0, i - band), min(M, i + band)
            if jlo == 0:
                D[i, 0] = D[i - 1, 0] + ins[i - 1]
                jlo = 1
            for j in range(jlo, jhi + 1):
                best = D[i - 1, j - 1] + subrow[W[:, j - 1]]
                np.minimum(best, D[i - 1, j] + ins[i - 1], out=best)
                np.minimum(best, D[i, j - 1] + DEL[:, j - 1], out=best)
                if i >= 2 and j >= 2:
                    a, b = letter[i - 2], letter[i - 1]
                    if a >= 0 and b >= 0 and a != b:
                        mask = (W[:, j - 1] == a) & (W[:, j - 2] == b)
                        if mask.any():
                            best = np.where(mask, np.minimum(best, D[i - 2, j - 2] + trans), best)
                D[i, j] = best

        ar = np.arange(N)
        full_ok = (lens <= M) & (np.abs(lens - L) <= band)
        full = np.where(full_ok, D[L, np.minimum(lens, M), ar], BIG)
        completed = np.zeros(N, dtype=bool)
        if prefix:
            cc = self.e["complete_cost"]
            for j in range(max(1, L - band), M + 1):
                cj = np.where(j < lens, D[L, j] + cc, BIG)
                better = cj < full
                completed |= better
                full = np.where(better, cj, full)
        score = full + self.lm.vocab_ucost[rows] * self.e["lm_weight"]
        k = min(self.e["top_k"], N)
        top = np.argpartition(score, k - 1)[:k]
        top = top[np.argsort(score[top])]
        out = []
        for t in top:
            if full[t] >= BIG / 2:
                continue
            out.append((self.lm.vocab[rows[t]], float(full[t]), bool(completed[t])))
        return out

    def _swaps(self, typed: str):
        """Vocabulary words one swap of neighbouring letters away ("os" -> "so").
        The only search done for very common words: they are typed on purpose
        far more often than not, so nothing looser is worth the risk."""
        out = []
        for i in range(len(typed) - 1):
            a, b = typed[i], typed[i + 1]
            if a == b or not (a.isalpha() and b.isalpha()):
                continue
            w = typed[:i] + b + a + typed[i + 2:]
            if w in self.lm.vocab_index:
                out.append((w, self.cm.trans_cost(a, b), False))
        return out

    def _spelling_variant(self, typed: str, word: str) -> bool:
        """British vs American spelling (colour/color, metre/meter): a choice, not a
        typo, whichever spelling the user picked. Beyond the word list, any -re/-er
        pair counts, but only when what was typed is itself a word: "numbre" is a
        swap typo."""
        if self.spell.is_twin(typed, word):
            return True
        return (len(typed) >= 5 and typed[:-2] == word[:-2]
                and {typed[-2:], word[-2:]} == {"re", "er"} and typed in self.lm.vocab_index)

    # ------------------------------------------------------------- analysis
    def _protected(self, text, start, end, sentence_initial):
        tok = text[start:end]
        if any(c.isdigit() for c in tok) or "'" in tok:
            return True
        if len(tok) < self.e["min_len"] or len(tok) > MAXLEN:
            return True
        if tok.lower() in self.user_words:
            return True
        upp = sum(c.isupper() for c in tok)
        if upp > 1 or (upp == 1 and not tok[0].isupper()):
            return True  # ALLCAPS / camelCase
        if upp == 1 and not sentence_initial and self.e["protect_names"]:
            return True
        ls = start
        while ls > 0 and not text[ls - 1].isspace():
            ls -= 1
        re_ = end
        while re_ < len(text) and not text[re_].isspace():
            re_ += 1
        return bool(CODEY_RE.search(text[ls:re_]))

    @staticmethod
    def _name_like(low, known, prev, unknown_counts):
        """Cheap signs that a token is a player id / name rather than a typo."""
        if HANDLE_RE.search(low):
            return True
        if known:
            return False
        if prev in NAME_CUES:
            return True
        return unknown_counts[low] >= 2  # typos rarely repeat letter for letter

    def analyze(self, text, mode="smash", prefix_last=False, start_context="<s>", names=False):
        """Return a TokenInfo for every word token in text.
        names=True: the text comes from an app full of player ids (chat, game
        launchers), so unknown words are cheaper to keep."""
        mp = self.modes[mode]
        e = self.e
        infos, nodes = [], []
        prev_end = 0
        matches = list(WORD_RE.finditer(text))
        lows = [m.group().lower() for m in matches]
        knowns = [lw.isalpha() and self.lm.known(lw) for lw in lows]
        unknown_counts = Counter(lw for lw, kn in zip(lows, knowns) if not kn)
        for n, m in enumerate(matches):
            s, t = m.span()
            tok = m.group()
            between = text[prev_end:s]
            if n == 0:
                initial = start_context == "<s>" or tok[:1].isupper()
            else:
                initial = bool(SENT_END_RE.search(between))
            in_prog = prefix_last and n == len(matches) - 1 and t == len(text)
            info = TokenInfo(s, t, tok, in_progress=in_prog, replacement=tok)
            low, known = lows[n], knowns[n]
            info.protected = (self._protected(text, s, t, initial)
                              or self._name_like(low, known, lows[n - 1] if n else None, unknown_counts))
            keep_cost = 0.0 if known else (mp.get("oov_base", e["oov_base"])
                                           + mp.get("char_scale", e["char_scale"]) * self.lm.char_nll(low))
            # candidate: (word, emit_cost, lm_word or None, is_keep, completed, oov_lm_part_of_emit)
            lmw = self.spell.lm_word(low)  # "colour" is scored as "color": the data is mostly American
            ctx_word = lmw if known else None
            if "'" in low and low.replace("'", "").isalpha():
                keep_cost, ctx_word = 0.0, CONTRACTION_CTX.get(low.rsplit("'", 1)[1])
            cands = [(low, keep_cost, ctx_word, True, False, keep_cost)]
            very_common = known and not in_prog and self.lm.ucost(lmw) < e["skip_common"]
            if not info.protected and (not very_common or e["swap_common"]):
                typed = "".join(base_key(c) for c in low)
                prot = 0.0
                if known:
                    u = self.lm.ucost(lmw)
                    frac = (e["common_hi"] - u) / (e["common_hi"] - e["common_lo"])
                    prot = mp["common_penalty"] * min(1.0, max(0.0, frac))
                    if very_common:
                        prot *= mp.get("swap_protect", 1.0)
                budget = e["budget_base"] + e["budget_per_char"] * len(low)
                learned = self.bias.get(low, 0.0)  # + after rewinds, slightly - after accepted fixes
                if names and (not known or self.lm.ucost(lmw) >= e["common_hi"]):
                    learned += e["names_bonus"]  # unknown or rare word in a chat app: likely a name
                gen = self._swaps(typed) if very_common else self._gen(typed, in_prog)
                fixes = {}
                for w, ch, comp in gen:
                    if w == low or ch > budget or self._spelling_variant(low, w):
                        continue
                    out = self.spell.prefer(w, self.british)  # the user's spelling of that word
                    if out == low:
                        continue
                    cost = ch + prot + mp["change_penalty"] + learned
                    if out in fixes:  # both spellings were candidates: their evidence adds up
                        old = fixes[out]
                        comp = old[4] if old[1] <= cost else comp
                        cost = -float(np.logaddexp(-old[1], -cost))
                    fixes[out] = (out, cost, self.spell.lm_word(out), False, comp, 0.0)
                cands += fixes.values()
            ctx = "<s>" if initial else (None if n == 0 else "prev")
            nodes.append((cands, ctx))
            infos.append(info)
            prev_end = t
        if not nodes:
            return infos
        post = self._forward_backward(nodes)
        slm = self.slm  # read once: settings may switch it off from another thread
        if slm is not None and mode in slm.modes:
            post = self._slm_rerank(slm, text, infos, nodes, post)
        for info, (cands, _), p in zip(infos, nodes, post):
            order = np.argsort(-p)
            info.alternatives = [(cands[i][0], float(p[i])) for i in order[:4]]
            b = int(order[0])
            info.posterior = float(p[b])
            if not cands[b][3] and p[b] >= mp["threshold"]:
                info.changed = True
                info.replacement = match_case(info.text, cands[b][0])
        return infos

    def _lm_cost(self, c, prev_word, ctx):
        lm, word = self.lm, c[2]
        if word is None:
            return 0.0  # unknown token: its keep-cost is already the emit cost
        if ctx == "<s>":
            return lm.cost(word, "<s>")
        if ctx is None:
            return lm.ucost(word)
        if prev_word is None:
            return lm.backoff_cost + lm.ucost(word)
        return lm.cost(word, prev_word)

    def _slm_rerank(self, slm, text, infos, nodes, post):
        """Re-score uncertain tokens sentence by sentence with the SLM.

        Hypotheses come from a beam over the lattice. The SLM replaces the
        n-gram LM, but only as far as the word has context: with no solid
        words around it the SLM is just guessing (a lone "idolcon" became
        "solving"), so its say grows as 1 - exp(-n / tau) with n = solid
        neighbours, and the n-gram LM keeps the rest.

        An unknown word that is kept is NOT charged for its own spelling by
        the SLM (that made every name lose to any real word); it pays the
        capped unknown-word cost instead, and the SLM only judges whether
        the words around it fit."""
        K = len(nodes)
        tau = float(getattr(slm, "context_tau", 1.5))
        solid = [info.protected or (nodes[j][0][0][2] is not None and post[j][0] >= 0.9)
                 for j, info in enumerate(infos)]
        alpha = {}
        for k in range(K):
            if len(nodes[k][0]) > 1 and post[k][0] < 0.995:
                n = sum(solid[j] for j in range(max(0, k - CTX_WINDOW), min(K, k + CTX_WINDOW + 1)) if j != k)
                a = 1.0 - math.exp(-n / tau) if tau > 0 else 1.0
                if a > 0.05:
                    alpha[k] = a
        if not alpha:
            return post
        starts = sorted({0} | {k for k in range(K) if nodes[k][1] == "<s>"})
        jobs = []  # (a, ks, beam, items) per sentence; all items scored in one batched call
        for a, b in zip(starts, starts[1:] + [K]):
            ks = sorted((k for k in range(a, b) if k in alpha), key=lambda k: post[k][0])[:8]
            if not ks:
                continue
            kset = set(ks)
            beam = [(0.0, 0.0, [])]  # (emit sum incl. unknown-word keep cost, n-gram LM sum, choices)
            for k in range(a, b):
                cands, ctx = nodes[k]
                if k in kset:
                    opts = [int(i) for i in np.argsort(-post[k])[: slm.per_token]]
                    if 0 not in opts:
                        opts.append(0)
                else:
                    opts = [int(np.argmax(post[k]))]
                new = []
                for es, ns, ch in beam:
                    prev_word = nodes[k - 1][0][ch[-1]][2] if ch else None
                    for o in opts:
                        c = cands[o]
                        new.append((es + c[1], ns + self._lm_cost(c, prev_word, ctx), ch + [o]))
                new.sort(key=lambda h: h[0] + h[1])
                beam = new[: slm.beam]
            s0, s1 = infos[a].start, infos[b - 1].end
            left, right = text[max(0, s0 - 120):s0], text[s1:s1 + 60]
            items = []
            for _, _, ch in beam:
                parts, pos, cur, mask = [left], s0, len(left), []
                for k, o in zip(range(a, b), ch):
                    info, c = infos[k], nodes[k][0][o]
                    gap = text[pos:info.start]
                    word = info.text if c[3] else match_case(info.text, c[0])
                    cur += len(gap)
                    if c[3] and c[2] is None:  # kept unknown word: SLM must not judge its spelling
                        mask.append((cur, cur + len(word)))
                    parts += [gap, word]
                    cur += len(word)
                    pos = info.end
                parts += [text[pos:s1], right]
                items.append(("".join(parts), tuple(mask)))
            jobs.append((a, ks, beam, items))
        if not jobs:
            return post
        flat = slm.nll([it for *_, items in jobs for it in items])
        i = 0
        for a, ks, beam, items in jobs:
            nll, i = np.array(flat[i:i + len(items)]), i + len(items)
            E = np.array([h[0] for h in beam])
            N = np.array([h[1] for h in beam])
            S = slm.weight * nll + slm.ngram_weight * N
            for k in ks:
                sc = E + (1.0 - alpha[k]) * N + alpha[k] * S
                p = np.exp(-(sc - sc.min()))
                p /= p.sum()
                newp = np.zeros(len(nodes[k][0]))
                for (_, _, ch), pk in zip(beam, p):
                    newp[ch[k - a]] += pk
                post[k] = newp
        return post

    def _forward_backward(self, nodes):
        w_lm = self.e["lm_weight"]
        lm_cost = self._lm_cost

        K = len(nodes)
        emits = [np.array([c[1] for c in cands]) for cands, _ in nodes]
        trans = [None] * K
        cands0, ctx0 = nodes[0]
        init = np.array([lm_cost(c, None, ctx0 if ctx0 != "prev" else None) for c in cands0]) * w_lm
        for k in range(1, K):
            cands, ctx = nodes[k]
            prev = nodes[k - 1][0]
            if ctx in ("<s>", None):
                row = np.array([lm_cost(c, None, ctx) for c in cands])
                trans[k] = np.tile(row, (len(prev), 1)) * w_lm
            else:
                trans[k] = np.array([[lm_cost(c, p[2], "prev") for c in cands] for p in prev]) * w_lm

        def lse(x, axis):
            mx = np.max(x, axis=axis, keepdims=True)
            return np.squeeze(mx, axis) + np.log(np.sum(np.exp(x - mx), axis=axis))

        alpha = [None] * K
        alpha[0] = -(init + emits[0])
        for k in range(1, K):
            alpha[k] = lse(alpha[k - 1][:, None] - trans[k], 0) - emits[k]
        beta = [None] * K
        beta[K - 1] = np.zeros(len(emits[K - 1]))
        for k in range(K - 2, -1, -1):
            beta[k] = lse(-trans[k + 1] - emits[k + 1][None, :] + beta[k + 1][None, :], 1)
        post = []
        for k in range(K):
            s = alpha[k] + beta[k]
            s = np.exp(s - s.max())
            post.append(s / s.sum())
        return post

    # --------------------------------------------------------------- output
    def correct(self, text, mode="smash", prefix_last=None, start_context="<s>", names=False):
        if prefix_last is None:
            prefix_last = bool(text) and text[-1].isalpha()
        infos = self.analyze(text, mode, prefix_last, start_context, names)
        out, pos = [], 0
        for info in infos:
            if info.changed:
                out.append(text[pos:info.start])
                out.append(info.replacement)
                pos = info.end
        out.append(text[pos:])
        return "".join(out), [i for i in infos if i.changed], infos


if __name__ == "__main__":
    import os
    import sys
    import time

    here = os.path.dirname(os.path.abspath(__file__))
    t0 = time.perf_counter()
    c = Corrector(os.path.join(here, "data"))
    print(f"loaded in {time.perf_counter() - t0:.2f}s")
    mode = "smash"
    args = sys.argv[1:]
    if args and args[0] in ("--auto", "--smash"):
        mode = args.pop(0)[2:]
    for text in args or ["gir ecsdnole", "gir ecani"]:
        t0 = time.perf_counter()
        new, changes, infos = c.correct(text, mode)
        dt = (time.perf_counter() - t0) * 1000
        print(f"\n[{mode}] {text!r} -> {new!r}  ({dt:.0f} ms)")
        for i in infos:
            alts = ", ".join(f"{w}:{p:.2f}" for w, p in i.alternatives)
            flag = "FIX" if i.changed else ("prot" if i.protected else "   ")
            print(f"  {flag} {i.text!r:>14}  {alts}")
