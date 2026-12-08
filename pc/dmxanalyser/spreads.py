"""Spreads: set a run of DMX channels to values that go in a straight line from a
start value to an end value. Several spreads can be active at once, as long as their
address ranges don't overlap. Channels not in any spread are 0."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spread:
    start_addr: int          # 1..512, inclusive
    end_addr: int            # 1..512, inclusive (may be below start_addr: runs backwards)
    start_value: int         # 0..255, value at start_addr
    end_value: int           # 0..255, value at end_addr

    @property
    def lo(self) -> int:
        return min(self.start_addr, self.end_addr)

    @property
    def hi(self) -> int:
        return max(self.start_addr, self.end_addr)

    def values(self) -> dict[int, int]:
        """Channel -> value. Linear from start_value at start_addr to end_value at
        end_addr, rounded half up; both ends hit their value exactly."""
        n = abs(self.end_addr - self.start_addr)
        step = 1 if self.end_addr >= self.start_addr else -1
        out = {}
        for i in range(n + 1):
            v = self.start_value if n == 0 else \
                self.start_value + (self.end_value - self.start_value) * i / n
            out[self.start_addr + i * step] = max(0, min(255, int(v + 0.5)))
        return out


def problems(spreads: list[Spread]) -> dict[int, str]:
    """Index of each bad spread -> why. Covers out-of-range numbers and overlaps
    (both spreads of an overlapping pair are reported)."""
    bad: dict[int, str] = {}
    for i, s in enumerate(spreads):
        if not (1 <= s.start_addr <= 512 and 1 <= s.end_addr <= 512):
            bad[i] = "address must be 1-512"
        elif not (0 <= s.start_value <= 255 and 0 <= s.end_value <= 255):
            bad[i] = "value must be 0-255"
    for i, a in enumerate(spreads):
        for j in range(i + 1, len(spreads)):
            b = spreads[j]
            if a.lo <= b.hi and b.lo <= a.hi:
                lo, hi = max(a.lo, b.lo), min(a.hi, b.hi)
                rng = str(lo) if lo == hi else f"{lo}-{hi}"
                bad.setdefault(i, f"overlaps spread {j + 1} at {rng}")
                bad.setdefault(j, f"overlaps spread {i + 1} at {rng}")
    return bad


def render(spreads: list[Spread], n: int = 512) -> bytes:
    """Levels for channels 1..n (index 0 = channel 1). Raises ValueError if any
    spread is invalid or two spreads overlap."""
    bad = problems(spreads)
    if bad:
        i = min(bad)
        raise ValueError(f"Spread {i + 1}: {bad[i]}")
    out = bytearray(n)
    for s in spreads:
        for ch, v in s.values().items():
            if ch <= n:
                out[ch - 1] = v
    return bytes(out)
