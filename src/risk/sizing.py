from math import floor, ceil, isfinite
from src.config import Settings
from src.compliance.eightcap_guard import Blocked
from src.core.models import OrderPlan, AccountState, Quote, Spec
from src.execution.base import validate_plan
from src.markets.base import SignalCandidate


def size(
    c: Settings,
    s: SignalCandidate,
    a: AccountState,
    q: Quote,
    spec: Spec,
    multiplier: float = 1.0,
    original: OrderPlan | None = None,
) -> OrderPlan:
    r = c.risk
    if (
        not 0 < multiplier <= 1
        or s.direction not in (-1, 1)
        or not all(
            isfinite(v) and v > 0
            for v in (
                s.atr,
                spec.tick_value,
                spec.tick_size,
                spec.volume_min,
                spec.volume_step,
                spec.volume_max,
                a.equity,
                a.leverage,
            )
        )
    ):
        raise Blocked("Riesgo o contrato inválido")
    d = s.direction
    px = q.price(d)
    tick = spec.tick_size
    snap = floor if d == 1 else ceil
    sl = round(snap((px - d * r.sl_atr * s.atr) / tick) * tick, 12)
    tp = round(snap((px + d * r.tp_atr * s.atr) / tick) * tick, 12)
    fee = r.commission[s.market]
    per_lot = (abs(px - sl) + 2 * px * r.slippage_bps / 10000) / tick * spec.tick_value + fee
    target = (
        min(a.balance, a.equity, c.account.initial_balance if c.preset else a.balance)
        * r.risk_per_trade_pct
        / 100
    )
    limit = target * multiplier
    cap = min(spec.volume_max, r.cap(s.symbol, s.market))
    if original:
        cap = min(cap, original.qty * multiplier)
        limit = min(limit, original.risk * multiplier) if multiplier < 1 else limit
    minimum = spec.volume_min
    if cap + 1e-10 < minimum or minimum * per_lot > limit * (1.25 if multiplier == 1 else 1) + 1e-9:
        raise Blocked("Lote mínimo excede el riesgo o tope permitido")
    steps = max(0, floor((min(cap, limit / per_lot) - minimum) / spec.volume_step + 1e-9))
    qty = round(minimum + steps * spec.volume_step, 10)
    lev = min(a.leverage, c.preset.leverage) if c.preset else a.leverage
    margin = max(spec.margin_per_lot, spec.notional_per_lot / lev) * qty
    plan = OrderPlan(
        s.signal_id, s.symbol, s.market, d, qty, px, sl, tp, fee * qty, margin, qty * per_lot
    )
    if margin + plan.commission + (q.ask - q.bid) * qty * spec.tick_value / tick > a.free_margin:
        raise Blocked("Margen insuficiente")
    validate_plan(plan, q, spec, a)
    return plan
