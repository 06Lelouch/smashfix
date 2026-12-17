"""Keyboard-smash detection from raw key-down timing (pure logic, testable).

A smash = many *different* keys going down almost at once, several held
simultaneously, all from one area of the keyboard. Normal typing, even very
fast rollover typing, rarely has 5 distinct keys inside 200 ms with 3+ held.
"""
from dataclasses import dataclass
from itertools import combinations

from keyboard_model import key_distance


@dataclass
class SmashConfig:
    window_ms: float = 150.0   # key-downs counted inside this sliding window
    min_keys: int = 5          # distinct keys needed inside the window
    min_held: int = 3          # peak number of non-modifier keys held at once
    chain_gap_ms: float = 50.0  # downs closer than this belong to one burst
    max_spread: float = 8.0    # max key distance between any two smash keys
    quiet_ms: float = 120.0    # burst is over when all keys are up this long

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__})


@dataclass
class _Down:
    t: float
    vk: int
    ch: str
    held: int
    produced: bool  # did this key-down put a character into the text box?


class SmashDetector:
    def __init__(self, cfg: SmashConfig):
        self.cfg = cfg
        self.chain = []

    def on_down(self, t, vk, ch, held, produced):
        """Feed one physical key-down. Returns True if this completes a smash."""
        c = self.cfg
        if self.chain and t - self.chain[-1].t > c.chain_gap_ms:
            self.chain = []
        self.chain.append(_Down(t, vk, ch, held, produced))
        recent = [d for d in self.chain if t - d.t <= c.window_ms]
        if len({d.vk for d in recent}) < c.min_keys:
            return False
        if max(d.held for d in recent) < c.min_held:
            return False
        chars = {d.ch for d in recent if d.ch}
        spread = max((key_distance(a, b) for a, b in combinations(chars, 2)), default=0.0)
        return spread <= c.max_spread

    def produced_before_last(self):
        """Characters the burst already typed, excluding the triggering key
        (which the caller blocks)."""
        return sum(1 for d in self.chain[:-1] if d.produced)

    def stats(self):
        if not self.chain:
            return None
        return dict(keys=len(self.chain), distinct=len({d.vk for d in self.chain}),
                    span_ms=round(self.chain[-1].t - self.chain[0].t),
                    peak_held=max(d.held for d in self.chain),
                    chars="".join(d.ch or "?" for d in self.chain))

    def reset(self):
        self.chain = []
