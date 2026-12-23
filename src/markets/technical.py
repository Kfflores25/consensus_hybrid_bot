import math
from statistics import fmean

from src.core.models import Bar
from .base import Technical


def trend(bars: list[Bar], now: int, max_age: int) -> int:
    if (
        len(bars) < 50
        or not 0 <= now - bars[-1].ts <= max_age
        or any(b.ts <= a.ts for a, b in zip(bars, bars[1:]))
        or any(
            not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
            or not math.isfinite(b.high)
            for b in bars
        )
    ):
        raise ValueError("Histórico incompleto o caducado")
    fast = slow = bars[0].close
    for b in bars[1:]:
        fast += 2 / 13 * (b.close - fast)
        slow += 2 / 35 * (b.close - slow)
    last = bars[-1].close
    return 1 if last > fast > slow else -1 if last < fast < slow else 0


def analyze(h4: list[Bar], daily: list[Bar], now: int) -> Technical:
    d = trend(h4, now, 9 * 3600)
    if not d or d != trend(daily, now, 4 * 86400):
        raise ValueError("Sin alineación H4/D1")
    ranges = [max(b.high, a.close) - min(b.low, a.close) for a, b in zip(h4, h4[1:])]
    atr = fmean(ranges[-14:])
    if min(atr, sum(ranges[:-1])) <= 0:
        raise ValueError("ATR inválido")
    changes = [b.close - a.close for a, b in zip(h4[-15:], h4[-14:])]
    rsi = 100 * sum(max(0, x) for x in changes) / (sum(map(abs, changes)) or 1.0)
    close = h4[-1].close
    extreme = max(b.high for b in h4[-9:-1]) if d > 0 else min(b.low for b in h4[-9:-1])
    breakout = d * (close - extreme) > 0
    pullback = d * changes[-1] > 0 and min(d * x for x in changes[-4:-1]) < 0
    return Technical(
        d,
        atr,
        ranges[-1] / fmean(ranges[-35:-1]),
        rsi,
        d * (close - h4[-7].close) / atr,
        breakout,
        pullback,
    )
