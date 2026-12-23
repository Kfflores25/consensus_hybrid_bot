from math import isfinite
from src.config import Settings
from src.storage.repositories import Repo
from src.compliance.eightcap_guard import ComplianceEngine, Blocked, news_lock, exposures
from src.execution.dry_run import RealisticPaperBroker
from src.execution.base import ExecutionAdapter
from src.markets.base import SignalCandidate
from src.news_macro.calendar_feed import energy_block, fresh
from src.core.models import OrderPlan, Spec
from src.risk.sizing import size


def guard(
    c: Settings,
    repo: Repo,
    b: ExecutionAdapter,
    s: SignalCandidate,
    now: int,
    spent: float,
    multiplier: float = 1.0,
    original: OrderPlan | None = None,
) -> tuple[OrderPlan, Spec, dict]:
    if any(repo.get(k) for k in ("PAUSED", "KILL_SWITCH", "AI_BUDGET_PAUSED")):
        raise Blocked("Control de pausa activo")
    current = repo.db.execute(
        "SELECT updated_at FROM accounts WHERE login=?", (repo.login,)
    ).fetchone()
    if current and repo.get("LOADED_REVISION") != current[0]:
        raise Blocked("Configuración pendiente de reinicio")
    if not fresh(repo.db, now):
        raise Blocked("Calendario caducado")
    if not c.offline_dev_mode:
        reason = energy_block(repo.db, now, s.symbol, c.markets_config, c.risk.news_minutes)
        if reason:
            raise Blocked(reason)
    if not repo.reconcile():
        raise Blocked("Orden pendiente de conciliación")
    if repo.recent(s.symbol, now - 60 * c.risk.cooldown_minutes):
        raise Blocked("Espera por activo")
    a = b.account()
    if a.login != repo.login or a.details.get("currency", "USD") != "USD":
        raise Blocked("Login o moneda inesperados")
    ref = repo.snapshot(c, a, now, spent)
    positions = b.positions()
    engine = ComplianceEngine(c)
    engine.opening(s, positions, now, news_lock(repo.db, now, c.risk.news_minutes))
    reserved = 0.0
    for pos in positions:
        if (
            pos.symbol not in c.aliases
            or pos.direction not in (-1, 1)
            or not all(isfinite(x) and x > 0 for x in (pos.sl, pos.tp, pos.qty))
        ):
            raise Blocked("Exposición sin protección o desconocida")
        if isinstance(b, RealisticPaperBroker) and pos.position_id in b.frozen:
            if s.market != "crypto":
                raise Blocked("Mercado en descanso semanal")
            reserved += b.frozen[pos.position_id]
            continue
        contract = b.spec(pos.symbol, pos.direction)
        mark = b.quote(pos.symbol).price(-pos.direction)
        if (
            not all(isfinite(x) and x > 0 for x in (contract.tick_size, contract.tick_value))
            or (mark - pos.sl) * pos.direction <= 0
        ):
            raise Blocked("Riesgo abierto sin confirmar")
        reserved += (
            max(0, (mark - pos.sl) * pos.direction)
            * pos.qty
            * contract.tick_value
            / contract.tick_size
        )
    spec = b.spec(s.symbol, s.direction)
    q = b.quote(s.symbol)
    if (
        not -5 <= now - q.ts <= c.broker.max_tick_age_seconds
        or q.spread_bps > c.markets[s.market].max_spread_bps
    ):
        raise Blocked("Spread o antigüedad del tick")
    entry = q.price(s.direction)
    distance = abs(entry / s.leader_price - 1) * 10000 if s.leader_price else 0.0
    if distance > c.risk.max_leader_bps:
        raise Blocked("Precio distante de líderes")
    if original and abs(entry / original.entry - 1) * 10000 > c.risk.max_move_bps:
        raise Blocked("Salto durante auditoría")
    plan = size(c, s, a, q, spec, multiplier, original)
    stats = engine.budget(a, ref, reserved + plan.risk)
    stats.update(
        spread_bps=q.spread_bps,
        leader_distance_bps=distance,
        currency_exposure=exposures(positions, engine.markets),
        swap=spec.swap_long if s.direction == 1 else spec.swap_short,
        leverage=spec.notional_per_lot * plan.qty / a.equity,
        risk_usd=plan.risk,
        margin=plan.margin,
        price_zone=round(entry / s.atr * 4),
        upcoming_event=bool(
            repo.db.execute(
                "SELECT 1 FROM news_events WHERE ts BETWEEN ? AND ? LIMIT 1", (now, now + 86400)
            ).fetchone()
        ),
    )
    return plan, spec, stats
