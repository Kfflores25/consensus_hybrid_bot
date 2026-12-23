"""Ejecución local con datos del proveedor y libro contable por login."""

import json
import math
import sqlite3
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

from src.core.models import AccountState, Bar, OrderPlan, Position, Quote, Spec
from .rollover import swap_units, weekly_break
from .base import BrokerError, MarketDataProvider, close_qty, tag, tightened, validate_plan


class RealisticPaperBroker:
    mode = "SIMULATION"

    def __init__(
        self,
        db: sqlite3.Connection,
        provider: MarketDataProvider,
        initial_balance: float,
        slippage_bps: float,
        reset_hour: int,
        server_timezone: str,
        max_trades: int = 10,
        triple_swap: bool = False,
    ):
        if not (
            0 < initial_balance < math.inf and 0 <= slippage_bps < 10000 and 0 <= reset_hour <= 23
        ):
            raise ValueError("Configuración de simulación inválida")
        if type(max_trades) is not int or not 1 <= max_trades <= 10:
            raise ValueError("Límite de operaciones inválido")
        self.max_trades = max_trades
        self.triple_swap = triple_swap
        self.frozen: dict[str, float] = {}
        self.db = db
        self.provider = provider
        self.login = provider.account().login
        self.initial_balance = initial_balance
        self.slippage_bps = slippage_bps
        self.reset_hour = reset_hour
        self.zone = ZoneInfo(server_timezone)

    def _now(self) -> int:
        clock = getattr(self.provider, "now", None)
        return clock if isinstance(clock, int) else int(time.time())

    def _day(self, ts: int) -> date:
        local = datetime.fromtimestamp(ts, self.zone)
        return date.fromordinal(local.toordinal() - int(local.hour < self.reset_hour))

    def symbols(self) -> list[str]:
        return self.provider.symbols()

    def bind(self, mapping: dict[str, str]) -> None:
        self.provider.bind(mapping)

    def quote(self, symbol: str) -> Quote:
        return self.provider.quote(symbol)

    def spec(self, symbol: str, direction: int) -> Spec:
        return self.provider.spec(symbol, direction)

    def bars(self, symbol: str, timeframe: str, count: int) -> list[Bar]:
        return self.provider.bars(symbol, timeframe, count)

    def shutdown(self) -> None:
        self.provider.shutdown()

    def account(self) -> AccountState:
        source = self.provider.account()
        if source.login != self.login:
            raise BrokerError("Cambio de cuenta durante la simulación")
        cash, net, margin = self.db.execute(
            """
            SELECT coalesce(sum(realized+swaps-commission),0),coalesce(sum(pnl),0),
                   coalesce(sum(margin),0) FROM bot_positions WHERE login=? AND mode=?
        """,
            (self.login, self.mode),
        ).fetchone()
        equity = self.initial_balance + net
        return AccountState(
            self.login,
            self.initial_balance + cash,
            equity,
            margin,
            equity - margin,
            source.leverage,
            source.details,
        )

    def _open(self) -> list[sqlite3.Row]:
        return self.db.execute(
            """SELECT * FROM bot_positions
            WHERE login=? AND mode=? AND closed_at IS NULL ORDER BY opened_at,position_id""",
            (self.login, self.mode),
        ).fetchall()

    @staticmethod
    def _position(r: sqlite3.Row) -> Position:
        return Position(
            r["position_id"],
            r["symbol"],
            r["direction"],
            r["qty"],
            r["entry"],
            r["sl"],
            r["tp"],
            r["opened_at"],
            r["pnl"],
        )

    def positions(self) -> list[Position]:
        return [self._position(r) for r in self._open()]

    def _get(self, pid: str) -> sqlite3.Row:
        for row in self._open():
            if row["position_id"] == pid:
                return row
        raise BrokerError("Posición simulada inexistente o cerrada")

    def _fill(self, q: Quote, side: int) -> float:
        return q.price(side) * (1 + side * self.slippage_bps / 10000)

    def place(self, plan: OrderPlan) -> str:
        q = self.quote(plan.symbol)
        s = self.spec(plan.symbol, plan.direction)
        now = self._now()
        entry = self._fill(q, plan.direction)
        if (plan.tp - entry) * plan.direction <= 0:
            raise BrokerError("Deslizamiento fuera del TP")
        pid = "P" + tag(plan.signal_id)
        float_pnl = (
            (q.price(-plan.direction) - entry)
            * plan.direction
            * plan.qty
            * s.tick_value
            / s.tick_size
        )
        self.db.execute("SAVEPOINT paper_place")
        try:
            if len(self._open()) >= self.max_trades:
                name = "diez" if self.max_trades == 10 else str(self.max_trades)
                raise BrokerError(f"Máximo de {name} operaciones simultáneas")
            account = self.account()
            margin = validate_plan(plan, q, s, account)
            if not account.free_margin + float_pnl >= margin + plan.commission:
                raise BrokerError("Margen insuficiente tras deslizamiento")
            self.db.execute(
                """INSERT INTO bot_positions
                (login,mode,position_id,signal_id,symbol,direction,qty,entry,sl,tp,opened_at,
                 commission,rollover_date,margin,pnl) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.login,
                    self.mode,
                    pid,
                    plan.signal_id,
                    plan.symbol,
                    plan.direction,
                    plan.qty,
                    entry,
                    plan.sl,
                    plan.tp,
                    now,
                    plan.commission,
                    self._day(now).isoformat(),
                    margin,
                    float_pnl - plan.commission,
                ),
            )
            self.db.execute(
                "INSERT INTO paper_marks VALUES(?,?,?,?,?,?)",
                (
                    self.login,
                    pid,
                    plan.market,
                    q.price(-plan.direction),
                    s.tick_value / s.tick_size,
                    q.ts,
                ),
            )
        except BaseException:
            self.db.execute("ROLLBACK TO paper_place")
            raise
        finally:
            self.db.execute("RELEASE paper_place")
        return pid

    def _mark_one(self, row: sqlite3.Row, now: int, fraction: float | None = None) -> bool:
        p = self._position(row)
        previous = self.db.execute(
            "SELECT * FROM paper_marks WHERE login=? AND position_id=?", (self.login, p.position_id)
        ).fetchone()
        if previous:
            market = previous["market"]
        else:
            # Una posición abierta antes de la migración no tiene aún una marca.
            order = self.db.execute(
                "SELECT plan FROM orders WHERE login=? AND mode=? AND signal_id=?",
                (self.login, self.mode, row["signal_id"]),
            ).fetchone()
            if not order:
                raise BrokerError("Falta el contrato original de la posición simulada")
            market = json.loads(order[0])["market"]
        try:
            q = self.quote(p.symbol)
        except (BrokerError, OSError, ValueError, KeyError):
            # Solo se conserva el último precio si el mercado está en su descanso semanal.
            if fraction is not None or not previous or not weekly_break(market, now):
                raise
            risk = (previous["price"] - p.sl) * p.direction * previous["usd_per_unit"] * p.qty
            if not (
                p.sl > 0 and 0 < risk < math.inf and 0 <= now - previous["marked_at"] <= 72 * 3600
            ):
                raise BrokerError("Sin valoración de cierre válida") from None
            self.frozen[p.position_id] = risk
            return False
        s = self.spec(p.symbol, p.direction)
        day = self._day(now)
        days = swap_units(date.fromisoformat(row["rollover_date"]), day, market, self.triple_swap)
        if days < 0 or now < p.opened_at:
            raise BrokerError("Reloj anterior a la posición")
        rate = s.swap_long if p.direction == 1 else s.swap_short
        swaps = row["swaps"] + days * rate * p.qty
        price = q.price(-p.direction)
        reason, exit_price, qty = None, None, 0.0
        if (price - p.sl) * p.direction <= 0:
            reason, exit_price, qty = "SL", self._fill(q, -p.direction), p.qty
        elif (price - p.tp) * p.direction >= 0:
            reason, exit_price, qty = "TP", p.tp, p.qty
        elif fraction is not None:
            reason, exit_price = "MARKET", self._fill(q, -p.direction)
            qty = close_qty(p, fraction, s)
        remaining = round(p.qty - qty, 10)
        k = p.direction * s.tick_value / s.tick_size
        realized = row["realized"] + ((exit_price or price) - p.entry) * qty * k
        floating = (price - p.entry) * remaining * k
        net = realized + floating + swaps - row["commission"]
        if not math.isfinite(net):
            raise BrokerError("PnL no finito")
        closed = remaining == 0
        result = self.db.execute(
            """UPDATE bot_positions SET
            qty=?,margin=?,realized=?,pnl=?,swaps=?,rollover_date=?,closed_at=?,
            exit_reason=?,exit_price=?
            WHERE login=? AND mode=? AND position_id=? AND closed_at IS NULL AND qty=? AND sl=?""",
            (
                remaining or p.qty,
                row["margin"] * remaining / p.qty,
                realized,
                net,
                swaps,
                day.isoformat(),
                now if closed else None,
                reason,
                exit_price,
                self.login,
                self.mode,
                p.position_id,
                p.qty,
                p.sl,
            ),
        )
        if result.rowcount != 1:
            raise BrokerError("La posición cambió durante la valoración")
        self.db.execute(
            """INSERT OR REPLACE INTO paper_marks VALUES(?,?,?,?,?,?)""",
            (self.login, p.position_id, market, price, s.tick_value / s.tick_size, q.ts),
        )
        self.frozen.pop(p.position_id, None)
        return closed

    def mark(self, now: int) -> list[str]:
        # Restablecer sesión antes de leer ticks tras un corte de conexión.
        if self.provider.account().login != self.login:
            raise BrokerError("Cambio de cuenta durante la simulación")
        self.frozen.clear()
        closed = []
        failure = False
        for row in self._open():
            try:
                if self._mark_one(row, now):
                    closed.append(row["position_id"])
            except (BrokerError, OSError, ValueError, KeyError, ArithmeticError):
                # Un símbolo sin precio no debe impedir proteger los demás.
                failure = True
        if failure:
            raise BrokerError("Valoración incompleta, bloquear nuevas entradas")
        return closed

    def close(self, position_id: str, fraction: float = 1.0) -> None:
        self._mark_one(self._get(position_id), self._now(), fraction)

    def trail(self, position_id: str, sl: float) -> None:
        p = self._position(self._get(position_id))
        tightened(p, sl, self.quote(p.symbol), self.spec(p.symbol, p.direction))
        self.db.execute(
            """UPDATE bot_positions SET sl=? WHERE login=? AND mode=?
            AND position_id=? AND closed_at IS NULL AND sl=?""",
            (sl, self.login, self.mode, position_id, p.sl),
        )
