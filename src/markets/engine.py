"""Fusión determinista. Un feed vacío o con errores nunca activa la vía autónoma."""

import asyncio
import hashlib
import math
import re
import time
from contextlib import suppress
from sqlite3 import Connection

import httpx

from src.consensus.clustering import Fill
from src.consensus.feeds import LocalJSON, persist
from src.consensus.ranker import Trader
from src.config import HOME
from src.consensus.scorer import Consensus, hysteresis, score
from src.execution.base import ExecutionAdapter
from src.news_macro import calendar_feed, headlines_rss, macro
from .base import HYBRID, Context, MarketsConfig, MarketConfig, SignalCandidate, check_alpha
from .commodities import Commodities
from .crypto import Crypto
from .crypto.hyperliquid import Radar
from .forex import Forex
from .indices import Indices
from .technical import analyze

SPECIALISTS = {
    "crypto": Crypto(),
    "forex": Forex(),
    "indices": Indices(),
    "commodities": Commodities(),
}


def gate(
    config: MarketsConfig,
    profile: str,
    alpha: float,
    market: str,
    specialist: float,
    consensus: Consensus | None,
) -> tuple[float, bool]:
    check_alpha(profile, alpha)
    p = config.profiles[profile]
    if consensus is None:
        return specialist, (
            market != "crypto"
            and profile == HYBRID
            and specialist >= max(p.standalone_min, p.score_final_min)
        )
    final = alpha * consensus.score + (1 - alpha) * specialist
    return final, (
        consensus.clusters >= config.min_clusters
        and consensus.ratio >= config.min_ratio
        and consensus.score >= p.consensus_min
        and specialist >= p.specialist_min
        and final >= p.score_final_min
    )


class Engine:
    def __init__(
        self,
        db: Connection,
        provider: ExecutionAdapter,
        config: MarketsConfig,
        markets: dict[str, MarketConfig],
        profile: str,
        alpha: dict[str, float],
        offline: bool,
    ):
        self.db, self.provider, self.config, self.markets = db, provider, config, markets
        self.profile, self.alpha, self.offline = profile, alpha, offline
        self.radar = Radar(db, config)
        self.one_shot = False
        self.pending: asyncio.Task | None = None
        self.assets: dict[str, tuple[float, float, float]] = {}
        self.macros: dict[str, float] = {}
        self.rss_at = self.assets_at = self.ready_at = 0
        self.sources: dict[str, str] = {}

    async def shutdown(self) -> None:
        if self.pending:
            self.pending.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self.pending
            self.pending = None

    async def refresh_calendar(self, now: int) -> None:
        cfg = self.config
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            await calendar_feed.refresh(
                self.db,
                client,
                cfg.calendar_file,
                now,
                self.offline,
                max_age_seconds=cfg.calendar_max_age_seconds,
                all_countries=cfg.calendar_all_countries,
                currencies=cfg.calendar_currencies,
                provider=cfg.calendar_provider,
                opec_file=HOME / cfg.opec_file,
            )

    async def refresh(self, now: int) -> None:
        self.ready_at = 0
        cfg = self.config
        await self.refresh_calendar(now)
        async with httpx.AsyncClient(timeout=10) as client:
            if self.offline:
                self.macros = dict.fromkeys([*macro.CODES, "USD", "DTWEXBGS", "DGS10"], 0.0)
                self.assets = dict.fromkeys(self.markets["crypto"].symbols, (0.0, 100.0, 1e10))
                self.assets_at = now
                self._fixtures(now)
            else:
                if not self.assets_at and self.pending is None:
                    self.assets_at, self.assets = self.radar.recent(now)
                if self.pending and self.pending.done():
                    job, self.pending = self.pending, None
                    self.assets_at = 0
                    self.assets_at, self.assets = job.result()
                if self.one_shot and not self.assets_at:
                    self.assets_at, self.assets = await self.radar.poll()
                    now = int(time.time())
                    await self.refresh_calendar(now)
                if not self.one_shot and self.pending is None and now - self.assets_at >= 65:
                    self.pending = asyncio.create_task(self.radar.poll())
                if not 0 <= now - self.rss_at < cfg.rss_minutes * 60:
                    await headlines_rss.collect(self.db, client, cfg.rss_urls, now)
                    self.rss_at = now
                self.macros = await macro.refresh(self.db, client, now)
        self.sources = {"crypto": "crypto"}
        for market, spec in self.markets.items():
            if market == "crypto":
                if spec.external_feed:
                    raise ValueError("Crypto utiliza exclusivamente el radar público")
                continue
            if spec.external_feed:
                rows = await LocalJSON(spec.external_feed).snapshot(now)
                source = market + ":" + hashlib.sha256(spec.external_feed.encode()).hexdigest()[:12]
                if any(r.symbol not in spec.symbols_b for r in rows):
                    raise ValueError("Símbolo externo no configurado")
                traders = {
                    r.trader: Trader(source + ":" + r.trader, r.capital, r.quality) for r in rows
                }
                fills = [
                    Fill(
                        source + ":" + r.id,
                        traders[r.trader].wallet,
                        r.symbol,
                        r.direction,
                        r.price,
                        r.notional,
                        r.ts,
                    )
                    for r in rows
                ]
                persist(self.db, source, list(traders.values()), fills, [], cfg, now)
                self.sources[market] = source
        self.ready_at = now
        for market in self.sources:
            if market == "crypto" and not 0 <= now - self.assets_at <= 480:
                continue
            for symbol in self.markets[market].symbols:
                for d in (-1, 1):
                    self._consensus(market, symbol, d, now)

    def _fixtures(self, now: int) -> None:
        if "BTCUSD" not in self.markets["crypto"].symbols:
            return
        price = self.provider.quote("BTCUSD").ask
        bucket = now // 600 * 600
        # Independientes por lote para no simular clones recurrentes.
        traders = [Trader(f"{bucket}:demo{i}", 50000.0, 1.0) for i in range(5)]
        fills = [
            Fill(f"{bucket}:{i}", t.wallet, "BTCUSD", 1, price, 50000.0, max(bucket, now - 5))
            for i, t in enumerate(traders)
        ]
        persist(self.db, "crypto", traders, fills, [], self.config, now)

    def _consensus(self, market: str, symbol: str, direction: int, now: int) -> Consensus:
        cfg = self.config
        seconds = cfg.consensus_minutes * 60
        source = self.sources[market]
        traders = {
            w: (group, quality, capital)
            for w, group, quality, capital in self.db.execute(
                "SELECT wallet,cluster_id,quality,capital FROM traders WHERE active=1 AND source=?",
                (source,),
            )
        }
        fills = [
            Fill(*r)
            for r in self.db.execute(
                "SELECT * FROM observed_fills WHERE symbol=? AND ts BETWEEN ? AND ?",
                (symbol, now - seconds, now),
            )
        ]
        c = score(fills, traders, symbol, direction, now, seconds, cfg.min_clusters)
        hysteresis(
            self.db,
            symbol,
            direction,
            c,
            cfg.profiles[self.profile].consensus_min,
            cfg.min_clusters,
            cfg.min_ratio,
            now,
        )
        return c

    def decay(self, symbol: str, direction: int) -> bool:
        if (
            symbol in self.markets["crypto"].symbols_b
            and not 0 <= self.ready_at - self.assets_at <= 480
        ):
            return False
        row = self.db.execute(
            "SELECT active FROM consensus_state WHERE symbol=? AND direction=? AND ts=?",
            (symbol, direction, self.ready_at),
        ).fetchone()
        return bool(row and not row[0])

    async def evaluate(self, market: str, symbol: str, now: int) -> SignalCandidate | None:
        spec = self.markets[market]
        direction, specialist, final, c = 0, 0.0, 0.0, Consensus()
        reason = "Error del proveedor"
        try:
            if (
                not self.ready_at
                or not 0 <= now - self.ready_at < 300
                or not calendar_feed.fresh(self.db, now)
            ):
                reason = "Datos no vigentes"
                return None
            if symbol not in spec.symbols:
                reason = "Fuera del universo"
                return None
            if not self.offline:
                block = calendar_feed.energy_block(self.db, now, symbol, self.config)
                if block:
                    reason = block
                    return None
            if market == "crypto" and (
                not 0 <= now - self.assets_at <= 480 or symbol not in self.assets
            ):
                reason = "Radar en espera o símbolo sin perpetuo"
                return None
            quote = self.provider.quote(symbol)
            if quote.spread_bps > spec.max_spread_bps:
                reason = "Spread"
                return None
            bars = self.provider.bars(symbol, "H4", 80)
            daily = self.provider.bars(symbol, "D1", 80)
            try:
                tech = analyze(bars, daily, now)
            except ValueError as exc:
                reason = str(exc)
                return None
            direction = tech.direction
            funding, oi, volume = self.assets.get(symbol, (0.0, 0.0, daily[-1].volume))
            if spec.universe_mode == "B" and (
                not math.isfinite(volume) or volume < spec.min_volume_usd
            ):
                reason = "Volumen USD insuficiente o desconocido"
                return None
            if tech.atr / quote.bid * 10000 < spec.min_atr_bps:
                reason = "ATR insuficiente"
                return None
            cot = 0.0
            if market in ("forex", "commodities"):
                try:
                    cot = (
                        self.macros[symbol[:3]] - self.macros[symbol[3:]]
                        if market == "forex"
                        else self.macros[symbol]
                    )
                except KeyError:
                    reason = "COT ausente"
                    return None
            events = [
                r[0]
                for r in self.db.execute(
                    "SELECT title FROM news_events WHERE ts BETWEEN ? AND ?", (now, now + 6 * 3600)
                )
            ]
            pattern = (
                r"EIA|crude oil|OPEC|inventor"
                if symbol in {"WTI", "BRENT", "NATGAS"}
                else r"CPI|inflation|payroll|FOMC|rate decision|NFP"
            )
            ctx = Context(
                symbol,
                now,
                spec,
                tech,
                cot,
                self.macros["DTWEXBGS"],
                self.macros["DGS10"],
                any(re.search(pattern, e, re.I) for e in events),
                tuple(headlines_rss.relevant(self.db, symbol, now)),
                funding,
                oi,
                tuple(p.symbol for p in self.provider.positions()) if market == "indices" else (),
            )
            specialist = min(100.0, max(0.0, SPECIALISTS[market].score(ctx)))
            feed = market in self.sources
            if feed:
                c = self._consensus(market, symbol, direction, now)
            alpha = self.alpha.get(market, self.config.profiles[self.profile].alpha)
            final, accepted = gate(
                self.config, self.profile, alpha, market, specialist, c if feed else None
            )
            if not specialist or not accepted:
                reason = (
                    "Veto especialista o sesión"
                    if not specialist
                    else "Doble puerta"
                    if feed
                    else "Vía autónoma no habilitada o insuficiente"
                )
                return None
            reason = "Candidata"
            signature = f"{market}:{symbol}:{direction}:{bars[-1].ts}"
            return SignalCandidate(
                hashlib.sha256(signature.encode()).hexdigest(),
                symbol,
                market,
                direction,
                tech.atr,
                bars[-1].ts,
                c.score,
                specialist,
                final,
                c.clusters,
                c.price,
                c.dispersion,
                funding,
                tech.volatility_ratio,
            )
        finally:
            self.db.execute(
                "INSERT INTO market_signals VALUES(?,?,?,?,?,?,?,?,?)",
                (now, market, symbol, direction, c.score, specialist, final, c.clusters, reason),
            )
