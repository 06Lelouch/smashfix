"""Personal word memory: player ids, names, and how you react to fixes.

Every word you give feedback on gets a keep bias (in nats, added to the cost
of changing it). Feedback:
  * rewind (strong): select a fixed word + the rewind hotkey, Backspace right
    after an auto fix, Ctrl+Z right after a smash that changed one word, a
    word selected + rewind that was never fixed, or a word you typed in
    `repeats` separate messages (a password typed alone never qualifies);
  * accept (weak): a fix you left standing for a while.

Step size per word shrinks as 1 / (1 + n/2) with n = feedback seen for that
word (a rewind counts 1, an accept 1/4): the first rewind flips even a
99%-sure fix, later flip-flopping moves it less and less.

Words you have not given feedback on are only counted as keyed hashes, so
nothing you type is written to disk in readable form until it is learned.
"""
import hashlib
import json
import os
import secrets
import threading

from corrector import WORD_RE


class WordBias:
    REWIND = 8.0       # nats; a 99%-sure fix is ~4.6 nats from the threshold
    ACCEPT = 1.0       # a fix left standing pulls the other way, 1/8 as hard
    ACCEPT_COUNT = 0.25  # ...and uses up a quarter as much of the step size
    RATE_K = 0.5       # step = base / (1 + RATE_K * n)
    LO, HI = -2.0, 16.0  # accepts can only make a word slightly easier to fix

    def __init__(self, path):
        self.path = path
        self.state = {}   # word -> [bias, n]
        self.values = {}  # word -> bias, read by the Corrector
        try:
            with open(path, encoding="utf-8") as f:
                for w, (b, n) in json.load(f).items():
                    self.state[w] = [float(b), float(n)]
        except (OSError, ValueError, TypeError):
            pass
        self.values.update({w: s[0] for w, s in self.state.items()})

    def update(self, word, kind):
        """kind: 'rewind' or 'accept'. Returns the step applied."""
        b, n = self.state.get(word, (0.0, 0.0))
        rate = 1.0 / (1.0 + self.RATE_K * n)
        if kind == "rewind":
            step, n = self.REWIND * rate, n + 1.0
        else:
            step, n = -self.ACCEPT * rate, n + self.ACCEPT_COUNT
        nb = min(self.HI, max(self.LO, b + step))
        self.state[word] = [nb, n]
        self.values[word] = nb
        self._save()
        return nb - b

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({w: [round(b, 3), round(n, 3)] for w, (b, n) in sorted(self.state.items())}, f, indent=0)
            os.replace(tmp, self.path)
        except OSError:
            pass


class WordMemory:
    MAX_PENDING = 5000

    def __init__(self, path, repeats=3):
        self.path, self.repeats = path, max(1, int(repeats))
        self.lock = threading.Lock()
        self.salt, self.pending = secrets.token_bytes(16), {}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            self.salt = bytes.fromhex(d["salt"])
            self.pending = {k: int(v) for k, v in d["pending"].items()}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _key(self, word):
        return hashlib.blake2b(word.encode("utf-8"), key=self.salt, digest_size=12).hexdigest()

    def observe(self, words):
        """Count each word once. Returns the words that just reached `repeats`."""
        done = []
        with self.lock:
            for w in dict.fromkeys(words):
                k = self._key(w)
                n = self.pending.get(k, 0) + 1
                if n >= self.repeats:
                    self.pending.pop(k, None)
                    done.append(w)
                else:
                    self.pending[k] = n
            if len(self.pending) > self.MAX_PENDING:  # forget the rarest half
                top = sorted(self.pending.items(), key=lambda kv: -kv[1])[: self.MAX_PENDING // 2]
                self.pending = dict(top)
            self._save()
        return done

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"salt": self.salt.hex(), "pending": self.pending}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass


def unknown_words_in_message(text, is_known, user_words, min_context=2):
    """Unknown words of a sent message worth counting: plain letters, 3-20
    long, in a message with at least `min_context` ordinary words."""
    lows = [m.group().lower() for m in WORD_RE.finditer(text)]
    known = [lw.isalpha() and is_known(lw) for lw in lows]
    if sum(known) < min_context:
        return []
    return list(dict.fromkeys(lw for lw, kn in zip(lows, known)
                              if not kn and lw.isalpha() and 3 <= len(lw) <= 20 and lw not in user_words))


def plan_rewind(sel, entries, is_known):
    """What the rewind hotkey does with a selection.

    entries: recent fixes in this window, newest first, each a dict with
    'old' (as typed) and 'new' (what we put there). Each selected word that
    one of them produced is put back as typed (each fix at most once) and
    learned. With no such word: a single selected word is learned as is; in
    a longer selection only the unknown words are.

    Returns (new_selection_text, reverted_entries, words_to_learn)."""
    toks = list(WORD_RE.finditer(sel))
    avail = list(entries)
    out, pos, reverted, learn = [], 0, [], []
    for m in toks:
        e = next((e for e in avail if e["new"].lower() == m.group().lower()), None)
        if e is None:
            continue
        avail.remove(e)
        reverted.append(e)
        out += [sel[pos:m.start()], e["old"]]
        pos = m.end()
        learn.append(e["old"].lower())
    out.append(sel[pos:])
    if not reverted:
        if len(toks) == 1:
            learn = [toks[0].group().lower()]
        else:
            learn = [m.group().lower() for m in toks if not is_known(m.group().lower())]
    return "".join(out), reverted, list(dict.fromkeys(learn))
