"""Selección histórica multi-ventana y penalizaciones con datos observables."""

import math
import re
from dataclasses import dataclass


def number(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError("Importe inválido")
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("Importe no finito")
    return n


@dataclass(frozen=True)
class Trader:
    wallet: str
    capital: float
    quality: float


def rank(payload: dict, minimum: float, limit: int) -> list[Trader]:
    ranked = {}
    for entry in payload["leaderboardRows"]:
        try:
            wallet = entry["ethAddress"].lower()
            if not re.fullmatch("0x[0-9a-f]{40}", wallet):
                continue
            capital = number(entry["accountValue"])
            if capital < minimum:
                continue
            windows = dict(entry["windowPerformances"])
            pnl = [number(windows[k]["pnl"]) for k in ("week", "month", "allTime")]
            if min(pnl) <= 0 or pnl[1] <= pnl[0] or pnl[2] <= pnl[1]:
                continue
            gains = [pnl[0], pnl[1] - pnl[0], pnl[2] - pnl[1]]
            quality = 0.55 + 0.15 * sum(min(1, p / (0.03 * capital)) for p in gains)
            ranked[wallet] = Trader(wallet, capital, min(1.0, quality))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    if len(ranked) < 25:
        raise ValueError("Watchlist insuficiente o formato del leaderboard incompatible")
    return sorted(ranked.values(), key=lambda t: (-t.quality, t.wallet))[:limit]


def adjusted(quality: float, capital: float, peak: float, leverage: float) -> float:
    drawdown = 1 - capital / max(capital, peak)
    return max(0.2, min(1.0, quality * (1 - drawdown) ** 2 * min(1, 3 / max(1, leverage))))
