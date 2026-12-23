"""REST asíncrono con reserva conservadora antes de cada intento."""

import asyncio
import json
import time
from collections import deque
from sqlite3 import Connection

import httpx

from src.consensus.clustering import Fill
from src.consensus.feeds import persist
from src.consensus.ranker import Trader, adjusted, number, rank
from ..base import MarketsConfig

INFO = "https://api.hyperliquid.xyz/info"
BOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"


def opening(wallet: str, data: dict) -> Fill | None:
    side = {"Open Long": 1, "Open Short": -1}.get(data["dir"])
    if not side or number(data["startPosition"]) != 0:
        return None
    price, size = number(data["px"]), number(data["sz"])
    if min(price, size) <= 0:
        raise ValueError("Ejecución inválida")
    return Fill(
        f"{wallet}:{data['tid']}",
        wallet,
        data["coin"] + "USD",
        side,
        price,
        price * size,
        int(data["time"]) // 1000,
    )


class Radar:
    def __init__(self, db: Connection, config: MarketsConfig):
        self.db = db
        self.config = config
        self.semaphore = asyncio.Semaphore(4)
        self.charges: deque[tuple[float, int]] = deque()

    async def reserve(self, weight: int) -> None:
        while True:
            now = time.monotonic()
            while self.charges and now - self.charges[0][0] >= 61:
                self.charges.popleft()
            if sum(w for _, w in self.charges) + weight <= 1080:
                self.charges.append((now, weight))
                return
            await asyncio.sleep(61 - now + self.charges[0][0])

    async def request(self, client: httpx.AsyncClient, kind: str, **args):
        weight = {"userFills": 120, "clearinghouseState": 2}.get(kind, 20)
        async with self.semaphore:
            for attempt in range(3):
                await self.reserve(weight)
                try:
                    if kind == "board":
                        r = await client.get(BOARD)
                    else:
                        r = await client.post(INFO, json={"type": kind, **args})
                    if r.status_code != 429 and r.status_code < 500 or attempt == 2:
                        return r.raise_for_status().json()
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                await asyncio.sleep(2**attempt)
        raise RuntimeError("Sin respuesta de Hyperliquid")

    async def poll(self) -> tuple[int, dict[str, tuple[float, float, float]]]:
        async with httpx.AsyncClient(timeout=15) as client:
            now = int(time.time())
            row = self.db.execute(
                "SELECT ts,payload FROM feed_cache WHERE source='board'"
            ).fetchone()
            if row and 0 <= now - row[0] < 86400:
                watch = [Trader(**t) for t in json.loads(row[1])]
            else:
                watch = await asyncio.to_thread(
                    rank,
                    await self.request(client, "board"),
                    self.config.min_capital,
                    self.config.watchlist_size * 5,
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO feed_cache VALUES('board',?,?)",
                    (now, json.dumps([vars(t) for t in watch])),
                )
            peaks = dict(self.db.execute("SELECT wallet,high_water FROM traders"))

            async def inspect(t: Trader):
                state = await self.request(client, "clearinghouseState", user=t.wallet)
                summary = state["marginSummary"]
                cap = number(summary["accountValue"])
                if cap < self.config.min_capital:
                    return None
                leverage = number(summary["totalNtlPos"]) / cap
                quality = adjusted(t.quality, cap, peaks.get(t.wallet, cap), leverage)
                positions = [
                    (t.wallet, p["position"]["coin"] + "USD", number(p["position"]["szi"]))
                    for p in state["assetPositions"]
                ]
                rows = await self.request(client, "userFills", user=t.wallet)
                if not isinstance(rows, list):
                    raise ValueError("Formato userFills incompatible")
                fills = [
                    f
                    for row in rows
                    if (f := opening(t.wallet, row)) is not None
                    and now - 14 * 86400 <= f.ts <= time.time()
                ]
                return Trader(t.wallet, cap, quality), positions, fills

            traders, positions, fills = [], [], []
            # El saldo del leaderboard puede superar al capital del perpetuo.
            # Reponer bajas en orden de ranking sin rebajar el mínimo ni la cuota.
            cursor = 0
            while cursor < len(watch) and len(traders) < self.config.watchlist_size:
                batch = watch[cursor : cursor + self.config.watchlist_size - len(traders)]
                cursor += len(batch)
                tasks = [asyncio.create_task(inspect(t)) for t in batch]
                try:
                    results = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                for result in results:
                    if result:
                        traders.append(result[0])
                        positions.extend(result[1])
                        fills.extend(result[2])
            if len(traders) < 25:
                raise ValueError("Menos de 25 traders aptos")
            meta, contexts = await self.request(client, "metaAndAssetCtxs")
            assets = {
                m["name"] + "USD": (
                    number(c["funding"]),
                    number(c["openInterest"]),
                    number(c["dayNtlVlm"]),
                )
                for m, c in zip(meta["universe"], contexts, strict=True)
                if not m.get("isDelisted", False)
            }
            stamp = int(time.time())
            persist(self.db, "crypto", traders, fills, positions, self.config, stamp)
            self.db.execute(
                "INSERT OR REPLACE INTO feed_cache VALUES('radar_assets',?,?)",
                (stamp, json.dumps(assets, allow_nan=False)),
            )
            return stamp, assets

    def recent(self, now: int) -> tuple[int, dict[str, tuple[float, float, float]]]:
        row = self.db.execute(
            "SELECT ts,payload FROM feed_cache WHERE source='radar_assets'"
        ).fetchone()
        if not row or not 0 <= now - row[0] < 300:
            return 0, {}
        count = self.db.execute(
            "SELECT count(*) FROM traders WHERE source='crypto' AND active=1 "
            "AND updated_at=? AND capital>=?",
            (row[0], self.config.min_capital),
        ).fetchone()[0]
        if not 25 <= count <= self.config.watchlist_size:
            return 0, {}
        return row[0], {k: tuple(v) for k, v in json.loads(row[1]).items()}
