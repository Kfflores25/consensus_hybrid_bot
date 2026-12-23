"""Contratos síncronos. Las mutaciones de red nunca se reintentan a ciegas."""

import hashlib
import json
import math
import os
import sqlite3
import time
from typing import Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.core.models import AccountState, Bar, OrderPlan, Position, Quote, Spec


class BrokerError(RuntimeError):
    """Sin permiso, respuesta incompleta o estado del broker no confirmado."""


class TLSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    volume_min: float = Field(gt=0)
    volume_step: float = Field(gt=0)
    volume_max: float = Field(gt=0)
    tick_size: float = Field(gt=0)
    tick_value: float = Field(gt=0)
    margin_per_lot: float = Field(gt=0)
    notional_per_lot: float = Field(gt=0)
    swap_long: float
    swap_short: float
    stop_distance: float = Field(ge=0)

    @model_validator(mode="after")
    def bounds(self) -> "TLSpec":
        if self.volume_min > self.volume_max:
            raise ValueError("Rango de lote inválido")
        return self


class BrokerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    adapter: Literal["MT5", "TRADELOCKER"] = "MT5"
    magic_number: int = Field(748365, ge=1, le=2147483647)
    mt5_path: str | None = None
    server_timezone: str = "UTC"
    mt5_time_mode: Literal["UTC", "SERVER_WALL"] = "UTC"
    max_move_bps: float = Field(5.0, gt=0)
    max_deviation_points: int = Field(500, ge=0, le=500)
    allow_sltp_fallback: bool = False
    deviation_points: int = Field(10, ge=0, le=500)
    max_tick_age_seconds: int = Field(180, ge=1, le=1800)
    tradelocker_environment: Literal["demo", "live"] = "demo"
    tradelocker_leverage: float | None = Field(None, ge=1)
    tradelocker_specs: dict[str, TLSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def configured(self) -> "BrokerConfig":
        try:
            ZoneInfo(self.server_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Zona IANA del servidor desconocida") from exc
        if self.adapter == "TRADELOCKER" and (
            not self.tradelocker_specs or self.tradelocker_leverage is None
        ):
            raise ValueError("TradeLocker requiere especificaciones y apalancamiento verificados")
        return self


class MarketDataProvider(Protocol):
    def account(self) -> AccountState: ...
    def symbols(self) -> list[str]: ...
    def bind(self, mapping: dict[str, str]) -> None: ...
    def quote(self, symbol: str) -> Quote: ...
    def spec(self, symbol: str, direction: int) -> Spec: ...
    def bars(self, symbol: str, timeframe: str, count: int) -> list[Bar]: ...
    def shutdown(self) -> None: ...


class ExecutionAdapter(MarketDataProvider, Protocol):
    def positions(self) -> list[Position]: ...
    def place(self, plan: OrderPlan) -> str: ...
    def close(self, position_id: str, fraction: float = 1.0) -> None: ...
    def trail(self, position_id: str, sl: float) -> None: ...


class RealBroker(ExecutionAdapter, Protocol):
    mode: str
    references: dict[str, str]

    def settlement(self, row: sqlite3.Row) -> tuple[int, float, str]: ...
    def signal_tag(self, signal_id: str) -> str: ...


def require_live(mode: str) -> None:
    if mode not in ("SIMULATION", "DEMO_MT5", "LIVE"):
        raise BrokerError("Modo desconocido")
    if mode == "LIVE" and os.getenv("ALLOW_LIVE_TRADING") != "I_UNDERSTAND_THE_RISK":
        raise BrokerError("LIVE bloqueado")


def build_provider(config: BrokerConfig, execution_mode: str) -> ExecutionAdapter:
    require_live(execution_mode)
    if config.adapter == "MT5":
        from .mt5_adapter import MT5Adapter

        return MT5Adapter(config, execution_mode)
    from .tradelocker_adapter import TradeLockerAdapter

    return TradeLockerAdapter(config, execution_mode)


def tag(signal_id: str) -> str:
    return "CHB" + hashlib.sha256(signal_id.encode()).hexdigest()[:20]


def check_quote(q: Quote, max_age: int) -> Quote:
    if not (0 < q.bid <= q.ask < math.inf and -5 <= time.time() - q.ts <= max_age):
        raise BrokerError("Tick inválido o caducado")
    return q


def check_qty(qty: float, s: Spec) -> None:
    values = (
        qty,
        s.volume_min,
        s.volume_max,
        s.volume_step,
        s.tick_size,
        s.tick_value,
        s.margin_per_lot,
        s.notional_per_lot,
    )
    if not all(0 < v < math.inf for v in values):
        raise BrokerError("Especificación o volumen inválido")
    steps = (qty - s.volume_min) / s.volume_step
    if not s.volume_min <= qty <= s.volume_max or abs(steps - round(steps)) > 1e-7:
        raise BrokerError("Volumen fuera del rango o paso permitido")


def close_qty(p: Position, fraction: float, s: Spec) -> float:
    if not p.owned or not 0 < fraction <= 1:
        raise BrokerError("Cierre no autorizado o fracción inválida")
    if fraction == 1:
        return p.qty
    steps = math.floor((p.qty * fraction - s.volume_min) / s.volume_step + 1e-8)
    qty = round(s.volume_min + steps * s.volume_step, 10)
    check_qty(qty, s)
    check_qty(round(p.qty - qty, 10), s)
    return qty


def validate_plan(plan: OrderPlan, q: Quote, s: Spec, account: AccountState) -> float:
    check_qty(plan.qty, s)
    if (
        plan.direction not in (-1, 1)
        or not plan.signal_id
        or not 0 < q.bid <= q.ask < math.inf
        or not all(0 < v < math.inf for v in (plan.entry, plan.sl, plan.tp, account.leverage))
        or not 0 <= plan.commission < math.inf
        or not 0 <= s.stop_distance < math.inf
        or not 0 <= plan.margin < math.inf
        or not 0 <= plan.risk < math.inf
    ):
        raise BrokerError("Plan o cuenta inválidos")
    low, high = (plan.sl, plan.tp) if plan.direction == 1 else (plan.tp, plan.sl)
    if not (
        low < q.bid
        and q.ask < high
        and low < plan.entry < high
        and min(q.bid - low, high - q.ask) + 1e-10 >= s.stop_distance
    ):
        raise BrokerError("SL/TP fuera de la zona válida")
    margin = max(
        plan.margin, max(s.margin_per_lot, s.notional_per_lot / account.leverage) * plan.qty
    )
    spread = (q.ask - q.bid) * s.tick_value / s.tick_size * plan.qty
    if not margin + plan.commission + spread <= account.free_margin < math.inf:
        raise BrokerError("Margen libre insuficiente")
    return margin


def tightened(p: Position, sl: float, q: Quote, s: Spec) -> float:
    px = q.bid if p.direction == 1 else q.ask
    if not (
        p.owned
        and p.direction in (-1, 1)
        and 0 < sl < math.inf
        and (p.sl == 0 or (0 < p.sl < math.inf and (sl - p.sl) * p.direction > 0))
        and (px - sl) * p.direction >= max(s.tick_size, s.stop_distance)
    ):
        raise BrokerError("Trailing inválido o ampliaría el riesgo")
    return sl


def record_real(
    db: sqlite3.Connection, provider: RealBroker, plan: OrderPlan, position_id: str, now: int
) -> None:
    """Recibe epoch UTC del reloj local o de una posición ya normalizada."""
    db.execute(
        """INSERT INTO bot_positions
        (login,mode,position_id,signal_id,symbol,direction,qty,entry,sl,tp,opened_at,commission)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(login,mode,position_id)
        DO UPDATE SET signal_id=excluded.signal_id,commission=excluded.commission
        WHERE bot_positions.signal_id IS NULL""",
        (
            provider.account().login,
            provider.mode,
            position_id,
            plan.signal_id,
            plan.symbol,
            plan.direction,
            plan.qty,
            plan.entry,
            plan.sl,
            plan.tp,
            now,
            plan.commission,
        ),
    )


def sync_real(db: sqlite3.Connection, provider: RealBroker, now: int) -> list[str]:
    """Importa huérfanas propias y confirma los cierres con el historial del broker."""
    key = (provider.account().login, provider.mode)
    active = {p.position_id: p for p in provider.positions() if p.owned}
    pending = db.execute(
        """SELECT signal_id,plan FROM orders
        WHERE login=? AND mode=? AND status='PENDING'""",
        key,
    ).fetchall()
    for pid, p in active.items():
        db.execute(
            """INSERT INTO bot_positions
            (login,mode,position_id,symbol,direction,qty,entry,sl,tp,opened_at,pnl)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(login,mode,position_id)
            DO UPDATE SET qty=excluded.qty,entry=excluded.entry,sl=excluded.sl,tp=excluded.tp,
            opened_at=excluded.opened_at,pnl=excluded.pnl WHERE closed_at IS NULL""",
            (*key, pid, p.symbol, p.direction, p.qty, p.entry, p.sl, p.tp, p.opened_at, p.pnl),
        )
    # Caída después de ejecutar y antes de registrar la confirmación local.
    for sid, raw in pending:
        ref = provider.signal_tag(sid)
        matches = [p for pid, p in active.items() if provider.references.get(pid) == ref]
        if not matches:
            continue
        plan = OrderPlan(**json.loads(raw))
        p = matches[0]
        if (
            len(matches) != 1
            or (p.symbol, p.direction, sid) != (plan.symbol, plan.direction, plan.signal_id)
            or not math.isclose(p.qty, plan.qty, rel_tol=1e-9)
        ):
            raise BrokerError("La etiqueta de la posición no identifica una ejecución completa")
        if not (
            0 < p.sl < math.inf
            and 0 < p.tp < math.inf
            and (p.sl - plan.sl) * p.direction >= -1e-10
            and math.isclose(p.tp, plan.tp, rel_tol=1e-10)
        ):
            raise BrokerError("URGENTE · Posición pendiente sin SL/TP confirmado")
        record_real(db, provider, plan, p.position_id, p.opened_at)
        updated = db.execute(
            """UPDATE orders SET status='FILLED',position_id=?
            WHERE login=? AND mode=? AND signal_id=? AND status='PENDING'
            AND EXISTS (SELECT 1 FROM bot_positions WHERE login=? AND mode=?
                        AND signal_id=? AND position_id=? AND closed_at IS NULL)""",
            (p.position_id, *key, sid, *key, sid, p.position_id),
        )
        if not updated.rowcount:
            raise BrokerError("Conflicto al conciliar la posición con la reserva")
    missing = db.execute(
        """SELECT * FROM bot_positions
        WHERE login=? AND mode=? AND closed_at IS NULL""",
        key,
    ).fetchall()
    closed = []
    for row in missing:
        pid = row["position_id"]
        if pid in active:
            continue
        ts, pnl, reason = provider.settlement(row)
        if not math.isfinite(pnl) or not row["opened_at"] - 60 <= ts <= now + 300:
            raise BrokerError("Liquidación inválida")
        db.execute(
            """UPDATE bot_positions SET closed_at=?,pnl=?,exit_reason=?
            WHERE login=? AND mode=? AND position_id=?""",
            (ts, pnl, reason, *key, pid),
        )
        closed.append(pid)
    return closed
