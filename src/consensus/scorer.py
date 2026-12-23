"""Cada cluster aporta como máximo un voto por dirección."""

from dataclasses import dataclass
from sqlite3 import Connection
from statistics import fmean, pstdev

from .clustering import Fill


@dataclass(frozen=True)
class Consensus:
    score: float = 0
    clusters: int = 0
    ratio: float = 0
    price: float | None = None
    dispersion: float = 0


def score(
    fills: list[Fill],
    traders: dict[str, tuple[str, float, float]],
    symbol: str,
    direction: int,
    now: int,
    seconds: int,
    minimum: int,
) -> Consensus:
    votes = {}
    for f in fills:
        age = now - f.ts
        if f.symbol != symbol or not 0 <= age < seconds or f.wallet not in traders:
            continue
        cluster, quality, capital = traders[f.wallet]
        weight = max(0.2, min(1.0, quality))
        conviction = min(1.0, f.notional / capital)
        value = weight * conviction * (1 - age / seconds)
        key = (cluster, f.direction)
        votes[key] = max((value, f.price), votes.get(key, (0.0, 0.0)))
    aligned = [v for (_, d), v in votes.items() if direction == d]
    if not aligned:
        return Consensus()
    raw = sum(v[0] for v in aligned)
    prices = [v[1] for v in aligned]
    ratio = raw / sum(v[0] for v in votes.values()) if raw else 0
    ratio = min(ratio, len(aligned) / len(votes))
    return Consensus(
        min(100.0, 100 * raw / minimum),
        len(aligned),
        ratio,
        fmean(prices),
        pstdev(prices) / fmean(prices) * 10000,
    )


def hysteresis(
    db: Connection,
    symbol: str,
    direction: int,
    c: Consensus,
    threshold: float,
    minimum: int,
    ratio: float,
    now: int,
) -> bool:
    previous = db.execute(
        "SELECT active FROM consensus_state WHERE symbol=? AND direction=?", (symbol, direction)
    ).fetchone()
    active = c.score >= threshold and c.ratio >= ratio and c.clusters >= minimum
    if previous and previous[0]:
        active |= (
            c.score >= threshold - 12 and c.ratio >= ratio - 0.12 and c.clusters >= minimum - 1
        )
    db.execute(
        "INSERT OR REPLACE INTO consensus_state VALUES(?,?,?,?)",
        (symbol, direction, int(active), now),
    )
    return active
