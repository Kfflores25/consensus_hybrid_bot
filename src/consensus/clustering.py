"""Componentes conexas por aperturas coincidentes en episodios separados."""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Fill:
    fill_id: str
    wallet: str
    symbol: str
    direction: int
    price: float
    notional: float
    ts: int


def clusters(fills: list[Fill], seconds: int = 60, hits: int = 3) -> dict[str, str]:
    parent = {f.wallet: f.wallet for f in fills}
    last = defaultdict(dict)
    matches = defaultdict(list)

    def root(w: str) -> str:
        while parent[w] != w:
            parent[w] = parent[parent[w]]
            w = parent[w]
        return w

    for f in sorted(fills, key=lambda f: f.ts):
        previous = last[f.symbol, f.direction]
        for other, ts in previous.items():
            if other == f.wallet or f.ts - ts > seconds:
                continue
            pair = tuple(sorted((f.wallet, other)))
            times = matches[pair]
            if not times or f.ts - times[-1] > 2 * seconds:
                times.append(f.ts)
            if len(times) == hits:
                a, b = sorted(map(root, pair))
                parent[b] = a
        previous[f.wallet] = f.ts
    return {w: root(w) for w in parent}
