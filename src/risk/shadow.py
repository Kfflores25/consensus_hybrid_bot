"""Pistas contrafactuales por señal. Una veto produce retorno nulo en la pista IA."""

import json
from dataclasses import asdict
from datetime import datetime
from zoneinfo import ZoneInfo
from src.storage.repositories import Repo, encode, transaction
from src.config import Settings
from src.core.clock import cutoff
from src.core.models import OrderPlan, Spec
from src.execution.base import ExecutionAdapter, BrokerError
from src.execution.rollover import swap_units, weekly_break
from src.markets.base import SignalCandidate

BASE = "CONSENSUS_SPECIALIST_ONLY"
AI = "WITH_DEEPSEEK_AI"


def pair(
    r: Repo,
    s: SignalCandidate,
    now: int,
    base: OrderPlan | None,
    final: OrderPlan | None,
    spec: Spec | None,
    reason: str,
    c: Settings,
) -> None:
    with transaction(r.db):
        r.db.execute(
            "DELETE FROM ab_shadow_trades WHERE signal_id=? AND reason='Interrumpida'",
            (s.signal_id,),
        )
        for track, plan in ((BASE, base), (AI, final)):
            data = None
            rate = 0.0
            if plan and spec:
                data = asdict(plan)
                data["entry"] *= 1 + plan.direction * c.risk.slippage_bps / 10000
                rate = spec.swap_long if plan.direction == 1 else spec.swap_short
            r.db.execute(
                "INSERT OR IGNORE INTO ab_shadow_trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    s.signal_id,
                    track,
                    *r.key,
                    s.symbol,
                    now,
                    None if plan else now,
                    encode(data) if data else None,
                    spec.tick_value if spec else 0,
                    spec.tick_size if spec else 0,
                    rate,
                    cutoff(now, c.server_timezone, c.account.reset_hour_server),
                    -plan.commission if plan else 0,
                    "Simulada" if plan else reason,
                ),
            )


def mark(r: Repo, b: ExecutionAdapter, c: Settings, now: int) -> None:
    rows = r.db.execute(
        "SELECT * FROM ab_shadow_trades WHERE login=? AND mode=? AND closed_at IS NULL", r.key
    ).fetchall()
    prices = {}
    zone = ZoneInfo(c.server_timezone)
    for row in rows:
        p = OrderPlan(**json.loads(row["plan"]))
        if p.symbol not in prices:
            try:
                prices[p.symbol] = b.quote(p.symbol)
            except (BrokerError, OSError, ValueError, KeyError):
                if weekly_break(p.market, now):
                    continue
                raise
        d = p.direction
        price = prices[p.symbol].price(-d)
        stop = (price - p.sl) * d <= 0
        take = (price - p.tp) * d >= 0
        if stop:
            price *= 1 - d * c.risk.slippage_bps / 10000
        elif take:
            price = p.tp
        today = cutoff(now, c.server_timezone, c.account.reset_hour_server)
        days = swap_units(
            datetime.fromtimestamp(row["rollover"], zone).date(),
            datetime.fromtimestamp(today, zone).date(),
            p.market,
            c.risk.paper_triple_swap,
        )
        net = (
            (price - p.entry) * d * row["tick_value"] / row["tick_size"] + days * row["swap"]
        ) * p.qty - p.commission
        r.db.execute(
            "UPDATE ab_shadow_trades SET pnl=?,closed_at=? WHERE signal_id=? AND track=?",
            (net, now if stop or take else None, p.signal_id, row["track"]),
        )
    r.db.execute(
        """INSERT OR REPLACE INTO shadow_curve SELECT login,mode,?,track,sum(pnl)
        FROM ab_shadow_trades WHERE login=? AND mode=? GROUP BY track""",
        (now, *r.key),
    )


def report(r: Repo) -> dict:
    result = {}
    for track in (BASE, AI):
        key = (*r.key, track)
        n, net, hits, avg = r.db.execute(
            """SELECT count(*),sum(pnl),avg(pnl>0),avg(pnl)
            FROM ab_shadow_trades a WHERE login=? AND mode=? AND track=? AND closed_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ab_shadow_trades b WHERE b.signal_id=a.signal_id AND b.closed_at IS NULL)
            AND EXISTS (SELECT 1 FROM ab_shadow_trades b WHERE b.signal_id=a.signal_id AND b.plan IS NOT NULL)""",
            key,
        ).fetchone()
        high = dd = 0.0
        for (pnl,) in r.db.execute(
            "SELECT pnl FROM shadow_curve WHERE login=? AND mode=? AND track=? ORDER BY ts", key
        ):
            high = max(high, pnl)
            dd = max(dd, high - pnl)
        result[track] = {
            "n": n,
            "neto": round(net or 0, 2),
            "acierto_pct": round((hits or 0) * 100, 2),
            "expectativa": round(avg or 0, 2),
            "dd_usd": round(dd, 2),
        }
    return result
