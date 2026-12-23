"""Una instantánea completa por origen. Las posiciones vivas jamás crean fills."""

import asyncio
from pathlib import Path
from sqlite3 import Connection
from typing import Literal

from pydantic import Field, PositiveFloat

from src.markets.base import ExternalSignalFeed, MarketsConfig, Strict, Symbol
from .clustering import Fill, clusters
from .ranker import Trader


class Event(Strict):
    id: str = Field(pattern=r"^[\w.-]{1,128}$")
    trader: str = Field(pattern=r"^[\w.-]{1,100}$")
    symbol: Symbol
    direction: Literal[-1, 1]
    price: PositiveFloat
    notional: PositiveFloat
    ts: int
    capital: PositiveFloat
    quality: float = Field(ge=0.2, le=1)


class Batch(Strict):
    generated_at: int
    entries: list[Event] = Field(max_length=10000)


class LocalJSON(ExternalSignalFeed):
    def __init__(self, path: str):
        self.path = Path(path)

    async def snapshot(self, now: int) -> list[Event]:
        data = Batch.model_validate_json(await asyncio.to_thread(self.path.read_bytes))
        if (
            not 0 <= now - data.generated_at <= 300
            or any(e.ts > data.generated_at for e in data.entries)
            or len({e.id for e in data.entries}) != len(data.entries)
        ):
            raise ValueError("Instantánea externa inválida o caducada")
        return data.entries


def persist(
    db: Connection,
    source: str,
    traders: list[Trader],
    fills: list[Fill],
    positions: list[tuple[str, str, float]],
    config: MarketsConfig,
    now: int,
) -> None:
    db.execute("SAVEPOINT snapshot")
    try:
        db.execute("UPDATE traders SET active=0 WHERE source=?", (source,))
        db.execute(
            "DELETE FROM trader_positions WHERE wallet IN "
            "(SELECT wallet FROM traders WHERE source=?)",
            (source,),
        )
        db.executemany(
            """
            INSERT INTO traders VALUES(?,?,?,?,?,1,?,?)
            ON CONFLICT(wallet) DO UPDATE SET quality=excluded.quality,
            capital=excluded.capital, high_water=max(high_water,excluded.capital),
            updated_at=excluded.updated_at, active=1, cluster_id=excluded.wallet
        """,
            [(t.wallet, source, t.wallet, t.quality, t.capital, t.capital, now) for t in traders],
        )
        db.executemany(
            "INSERT INTO trader_positions VALUES(?,?,?,?)",
            [(w, s, q, now) for w, s, q in positions],
        )
        db.executemany(
            "INSERT INTO observed_fills VALUES(?,?,?,?,?,?,?) ON CONFLICT(fill_id) DO NOTHING",
            [
                (f.fill_id, f.wallet, f.symbol, f.direction, f.price, f.notional, f.ts)
                for f in fills
            ],
        )
        history = [
            Fill(*r)
            for r in db.execute(
                """
            SELECT f.* FROM observed_fills f JOIN traders t USING(wallet)
            WHERE t.active=1 AND t.source=? AND f.ts BETWEEN ? AND ?
        """,
                (source, now - 14 * 86400, now),
            )
        ]
        ids = clusters(history, config.clone_seconds, config.clone_hits)
        db.executemany(
            "UPDATE traders SET cluster_id=? WHERE wallet=?",
            [(group, w) for w, group in ids.items()],
        )
    except BaseException:
        db.execute("ROLLBACK TO snapshot")
        raise
    finally:
        db.execute("RELEASE snapshot")
