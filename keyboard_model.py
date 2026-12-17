"""US-QWERTY geometry + keyboard-aware typo cost model.

All costs are roughly "nats" (-ln probability) so they can be added to
language-model costs. Lower = more plausible typo.
"""
import math

import numpy as np

LETTERS = "abcdefghijklmnopqrstuvwxyz"

_ROWS = [  # (keys, x-offset of first key's left edge), row index = y
    ("`1234567890-=", 0.0),
    ("qwertyuiop[]\\", 1.5),
    ("asdfghjkl;'", 1.75),
    ("zxcvbnm,./", 2.25),
]
_SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))

POS = {}
for _r, (_keys, _off) in enumerate(_ROWS):
    for _i, _k in enumerate(_keys):
        POS[_k] = (_off + _i + 0.5, float(_r))
SPACE_SPAN = (4.25, 9.5)  # x-range of the space bar's centre line, row 4

# Index space for *typed* characters: a-z first (so letter code == index),
# then every other key, then space.
TYPED_ALPHABET = LETTERS + "".join(k for k in POS if k not in LETTERS) + " "
TYPED_INDEX = {c: i for i, c in enumerate(TYPED_ALPHABET)}
PAD = 26  # padding code in the intended-word matrix
BIG = 1e4


def base_key(ch: str) -> str:
    ch = ch.lower()
    return _SHIFTED.get(ch, ch)


def _xy(a: str, toward: str):
    if a == " ":
        tx = POS.get(toward, (7.0, 4.0))[0]
        return (min(max(tx, SPACE_SPAN[0]), SPACE_SPAN[1]), 4.0)
    return POS.get(a)


def key_distance(a: str, b: str) -> float:
    """Centre-to-centre distance in key widths (space bar = nearest point)."""
    a, b = base_key(a), base_key(b)
    if a == b:
        return 0.0
    pa, pb = _xy(a, b), _xy(b, a)
    if pa is None or pb is None:
        return 9.0
    return math.hypot(pa[0] - pb[0], pa[1] - pb[1])


def neighbours(ch: str, radius: float = 1.3):
    ch = base_key(ch)
    return [k for k in POS if k != ch and key_distance(ch, k) <= radius]


class CostModel:
    """Noisy-channel error costs. Tunable via the dict passed in."""

    DEFAULTS = dict(
        sub_a=1.0,          # substitution cost = sub_a + sub_b * distance^2
        sub_b=1.6,
        sub_max=14.0,
        ins_same=1.8,       # extra char identical to a neighbour (double press)
        ins_b=1.4,          # extra char cost = ins_same + ins_b * dist_to_neighbour^2
        ins_max=5.0,
        del_base=4.0,       # intended char missing
        del_double=2.2,     # missing one of a doubled letter ("ocur" -> "occur")
        trans=2.8,          # swapped adjacent chars
    )

    def __init__(self, params=None):
        self.p = dict(self.DEFAULTS)
        if params:
            self.p.update(params)
        p = self.p
        n = len(TYPED_ALPHABET)
        sub = np.full((n, 27), BIG, dtype=np.float32)
        for ti, tc in enumerate(TYPED_ALPHABET):
            for wi, wc in enumerate(LETTERS):
                if tc == wc:
                    sub[ti, wi] = 0.0
                else:
                    d = key_distance(tc, wc)
                    sub[ti, wi] = min(p["sub_max"], p["sub_a"] + p["sub_b"] * d * d)
        self.sub = sub  # [typed index, intended code] ; col PAD = BIG

    def ins_costs(self, typed: str):
        """Cost of each typed char being an *extra* keystroke."""
        p = self.p
        out = []
        for i, c in enumerate(typed):
            d = 9.0
            if i > 0:
                d = min(d, key_distance(c, typed[i - 1]))
            if i + 1 < len(typed):
                d = min(d, key_distance(c, typed[i + 1]))
            out.append(min(p["ins_max"], p["ins_same"] + p["ins_b"] * d * d))
        return np.asarray(out, dtype=np.float32)
