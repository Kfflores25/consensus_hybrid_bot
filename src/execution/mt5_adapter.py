"""MetaTrader 5 para la cuenta USD ya abierta en terminal64.exe."""

import importlib
import logging
import math
import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from src.core.models import AccountState, Bar, OrderPlan, Position, Quote, Spec
from .base import (
    BrokerConfig,
    BrokerError,
    check_quote,
    close_qty,
    require_live,
    tag,
    tightened,
    validate_plan,
)


class _InvalidStops(BrokerError):
    """Rechazo explícito, sin indicios de que se haya ejecutado la orden."""


class MT5Adapter:
    def __init__(self, config: BrokerConfig, mode: str, api: Any = None):
        require_live(mode)
        self.cfg = config
        self.server_zone = ZoneInfo(config.server_timezone)
        self.missing_real_volume: set[tuple[str, str]] = set()
        self.mode = mode
        self.mt = api if api is not None else importlib.import_module("MetaTrader5")
        self.mapping: dict[str, str] = {}
        self.references: dict[str, str] = {}
        self.login = os.getenv("MT5_LOGIN") or ""
        self.server = ""
        self._connect()
        try:
            self.account()
        except Exception:
            self.shutdown()
            raise

    def _connect(self) -> None:
        path = (self.cfg.mt5_path,) if self.cfg.mt5_path else ()
        if not self.mt.initialize(*path, timeout=15000):
            raise BrokerError("No se pudo conectar con MT5")

    def shutdown(self) -> None:
        self.mt.shutdown()

    def account(self) -> AccountState:
        a = self.mt.account_info()
        t = self.mt.terminal_info()
        if a is None or t is None or not t.connected:
            self.shutdown()
            self._connect()
            a, t = self.mt.account_info(), self.mt.terminal_info()
        if not a or not t or not t.connected:
            raise BrokerError("MT5 desconectado")
        if (self.login and self.login != str(a.login)) or (self.server and self.server != a.server):
            raise BrokerError("Cambio de cuenta o servidor MT5")
        if a.currency != "USD" or a.leverage <= 0:
            raise BrokerError("Se requiere una cuenta USD con apalancamiento válido")
        if self.mode == "DEMO_MT5" and a.trade_mode != self.mt.ACCOUNT_TRADE_MODE_DEMO:
            raise BrokerError("DEMO_MT5 requiere una cuenta demo")
        if self.mode == "LIVE" and a.trade_mode != self.mt.ACCOUNT_TRADE_MODE_REAL:
            raise BrokerError("LIVE requiere una cuenta real")
        self.login, self.server = str(a.login), a.server
        details = {
            key: getattr(a, key)
            for key in (
                "login",
                "balance",
                "equity",
                "margin",
                "leverage",
                "currency",
                "server",
                "company",
                "trade_mode",
                "trade_allowed",
                "trade_expert",
                "limit_orders",
            )
        }
        details.update(
            free_margin=a.margin_free,
            terminal_allowed=bool(t.trade_allowed and not t.tradeapi_disabled),
            suggested_tier=min(
                (5000, 10000, 25000, 50000, 100000, 200000), key=lambda x: abs(a.balance - x)
            ),
        )
        return AccountState(
            self.login, a.balance, a.equity, a.margin, a.margin_free, a.leverage, details
        )

    def symbols(self) -> list[str]:
        items = self.mt.symbols_get()
        if not items:
            raise BrokerError("Catálogo MT5 no disponible")
        return [item.name for item in items]

    def bind(self, mapping: dict[str, str]) -> None:
        if len(set(mapping.values())) != len(mapping):
            raise BrokerError("Mapeo MT5 ambiguo")
        self.mapping = mapping.copy()

    def _info(self, symbol: str) -> Any:
        name = self.mapping[symbol]
        if not self.mt.symbol_select(name, True):
            raise BrokerError("Símbolo MT5 no seleccionable")
        info = self.mt.symbol_info(name)
        if not info:
            raise BrokerError("Faltan especificaciones MT5")
        return info

    def _utc(self, raw: int) -> int:
        # La API Python estándar ya entrega UTC. Algunos puentes codifican hora mural.
        ts = int(raw)
        if self.cfg.mt5_time_mode == "UTC":
            return ts
        local = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=self.server_zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise BrokerError("Hora del servidor MT5 ambigua o inexistente por cambio horario")
        return int(local.timestamp())

    def _tick(self, name: str) -> Quote:
        tick = self.mt.symbol_info_tick(name)
        if not tick:
            raise BrokerError(f"{name}: sin tick MT5")
        return check_quote(
            Quote(tick.bid, tick.ask, self._utc(tick.time)), self.cfg.max_tick_age_seconds
        )

    def quote(self, symbol: str) -> Quote:
        return self._tick(self._info(symbol).name)

    def _side(self, d: int) -> int:
        return self.mt.ORDER_TYPE_BUY if d == 1 else self.mt.ORDER_TYPE_SELL

    def _usd_rates(self, symbol: str, currency: str) -> tuple[float, float]:
        """USD por unidad de divisa, para abonos (venta) y cargos (compra)."""
        if currency == "USD":
            return 1.0, 1.0
        for pair, inverse in ((currency + "USD", False), ("USD" + currency, True)):
            name = self.mapping.get(pair, pair)
            if not self.mt.symbol_select(name, True):
                continue
            try:
                q = self._tick(name)
            except (BrokerError, ValueError):
                continue
            return (1 / q.ask, 1 / q.bid) if inverse else (q.bid, q.ask)
        raise BrokerError(
            f"{symbol}: falta cotización vigente para convertir swap {currency} a USD"
        )

    def spec(self, symbol: str, direction: int) -> Spec:
        info = self._info(symbol)
        entry = self.quote(symbol).price(direction)
        lot = info.volume_min
        margin = self.mt.order_calc_margin(self._side(direction), info.name, lot, entry)
        # Un mínimo fraccionario puede redondear a 0,00 USD. Solo en papel,
        # consultar un volumen mayor válido y normalizar como con el mínimo.
        margin_lots = lot
        if margin == 0 and self.mode == "SIMULATION" and 0 < lot < 1 and info.volume_step > 0:
            steps = math.floor((min(1.0, info.volume_max) - lot) / info.volume_step + 1e-9)
            if steps > 0:
                margin_lots = round(lot + steps * info.volume_step, 10)
                margin = self.mt.order_calc_margin(
                    self._side(direction), info.name, margin_lots, entry
                )
        tick = info.trade_tick_size
        value = info.trade_tick_value_loss or info.trade_tick_value
        if not margin or not all(0 < x < math.inf for x in (margin, lot, tick, value)):
            raise BrokerError("Margen o valor de tick MT5 desconocido")
        # ENUM_SYMBOL_SWAP_MODE: puntos, moneda base/margen/depósito, interés anual.
        notional = value * entry / tick
        conversion = {
            0: 0.0,
            1: info.point * value / tick,
            4: 1.0,
            5: notional / 36000,
            6: notional / 36000,
        }
        if info.swap_mode in (2, 3):
            currency = info.currency_base if info.swap_mode == 2 else info.currency_margin
            credit, debit = self._usd_rates(symbol, currency)
        elif info.swap_mode in conversion:
            credit = debit = conversion[info.swap_mode]
        else:
            raise BrokerError(f"{symbol}: modo de swap MT5 {info.swap_mode} sin conversión USD")
        return Spec(
            lot,
            info.volume_step,
            info.volume_max,
            tick,
            value,
            margin / margin_lots,
            notional,
            info.swap_long * (debit if info.swap_long < 0 else credit),
            info.swap_short * (debit if info.swap_short < 0 else credit),
            info.trade_stops_level * info.point,
        )

    def bars(self, symbol: str, timeframe: str, count: int) -> list[Bar]:
        info = self._info(symbol)
        tf = {"H4": self.mt.TIMEFRAME_H4, "D1": self.mt.TIMEFRAME_D1}[timeframe]
        rates = self.mt.copy_rates_from_pos(info.name, tf, 1, count)
        if rates is None or len(rates) == 0:
            raise BrokerError("Historial MT5 no disponible")
        factor = info.trade_tick_value / info.trade_tick_size
        key = (symbol, timeframe)
        if any(r["real_volume"] == 0 for r in rates):
            if key not in self.missing_real_volume:
                logging.getLogger(__name__).warning(
                    "%s %s: real_volume=0, volumen USD desconocido en esas barras", *key
                )
            self.missing_real_volume.add(key)
        else:
            self.missing_real_volume.discard(key)
        return [
            Bar(
                self._utc(r["time"]),
                float(r["open"]),
                float(r["high"]),
                float(r["low"]),
                float(r["close"]),
                float(r["real_volume"]) * r["close"] * factor,
            )
            for r in sorted(rates, key=lambda x: x["time"])
        ]

    def _positions(self) -> dict[str, tuple[Position, int]]:
        items = self.mt.positions_get()
        if items is None:
            raise BrokerError("No se pueden consultar posiciones MT5")
        rev = {v: k for k, v in self.mapping.items()}
        result = {}
        self.references.clear()
        for p in items:
            pid = str(p.identifier)
            self.references[pid] = getattr(p, "comment", "")
            position = Position(
                pid,
                rev.get(p.symbol, p.symbol),
                1 if p.type == self.mt.POSITION_TYPE_BUY else -1,
                p.volume,
                p.price_open,
                p.sl,
                p.tp,
                self._utc(p.time),
                p.profit + p.swap,
                p.magic == self.cfg.magic_number and p.symbol in rev,
            )
            result[pid] = (position, p.ticket)
        return result

    def positions(self) -> list[Position]:
        return [p for p, _ in self._positions().values()]

    @staticmethod
    def signal_tag(signal_id: str) -> str:
        return tag(signal_id)

    def _owned(self, pid: str) -> tuple[Position, int]:
        p, ticket = self._positions()[pid]
        if not p.owned:
            raise BrokerError("Posición MT5 ajena")
        return p, ticket

    def _send(self, request: dict) -> Any:
        require_live(self.mode)
        if self.mode == "SIMULATION":
            raise BrokerError("Proveedor MT5 de solo lectura")
        details = self.account().details
        if not all(details[k] for k in ("trade_allowed", "trade_expert", "terminal_allowed")):
            raise BrokerError("Trading algorítmico MT5 deshabilitado")
        request["magic"] = self.cfg.magic_number
        check = self.mt.order_check(request)
        if check is not None and check.retcode == 10016:  # TRADE_RETCODE_INVALID_STOPS
            raise _InvalidStops("MT5 order_check rechazó los stops (10016)")
        if check is None or check.retcode != 0:
            raise BrokerError(f"MT5 order_check rechazado ({getattr(check, 'retcode', None)})")
        self.account()
        result = self.mt.order_send(request)
        if (
            result is not None
            and result.retcode == 10016
            and not getattr(result, "order", 0)
            and not getattr(result, "deal", 0)
        ):
            raise _InvalidStops("MT5 rechazó los stops (10016)")
        if result is None or result.retcode != self.mt.TRADE_RETCODE_DONE:
            raise BrokerError(f"MT5 no confirmado ({getattr(result, 'retcode', None)}), conciliar")
        return result

    def _filling(self, info: Any) -> int:
        # ENUM_SYMBOL_TRADE_EXECUTION: Request e Instant siempre admiten FOK.
        if info.trade_exemode in (0, 1):
            return self.mt.ORDER_FILLING_FOK
        if info.trade_exemode not in (self.mt.SYMBOL_TRADE_EXECUTION_MARKET, 3):
            raise BrokerError("Modalidad de ejecución MT5 desconocida")
        if info.filling_mode & 1:
            return self.mt.ORDER_FILLING_FOK
        if info.filling_mode & 2:
            return self.mt.ORDER_FILLING_IOC
        if info.trade_exemode == 3:  # Exchange. RETURN está prohibido en Market.
            return self.mt.ORDER_FILLING_RETURN
        raise BrokerError("Sin política válida de ejecución MT5")

    def _deal(self, info: Any, qty: float, side: int, q: Quote, entry: float | None = None) -> dict:
        if not 0 < info.point < math.inf:
            raise BrokerError("Punto MT5 inválido")
        price = Decimal(str(q.price(side)))
        reference = Decimal(str(entry)) if entry is not None else price
        remaining = reference * Decimal(str(self.cfg.max_move_bps)) / 10000 - abs(price - reference)
        if remaining < 0:
            raise BrokerError("Precio fuera de tolerancia en puntos básicos")
        deviation = min(self.cfg.max_deviation_points, int(remaining / Decimal(str(info.point))))
        return dict(
            action=self.mt.TRADE_ACTION_DEAL,
            symbol=info.name,
            volume=float(qty),
            type=self._side(side),
            price=q.price(side),
            deviation=deviation,
            type_filling=self._filling(info),
            type_time=self.mt.ORDER_TIME_GTC,
        )

    def _opening(self, plan: OrderPlan, info: Any, *, separate_stops: bool = False) -> dict:
        if any(p.symbol == plan.symbol for p in self.positions()):
            raise BrokerError("Ya hay exposición al instrumento")
        s = self.spec(plan.symbol, plan.direction)
        q = self.quote(plan.symbol)
        validate_plan(plan, q, s, self.account())
        request = self._deal(info, plan.qty, plan.direction, q, plan.entry)
        request.update(
            sl=round(plan.sl, info.digits),
            tp=round(plan.tp, info.digits),
            comment=self.signal_tag(plan.signal_id),
        )
        if separate_stops:
            required = 16 | 32  # SYMBOL_ORDER_SL y SYMBOL_ORDER_TP
            if getattr(info, "order_mode", 0) & required != required:
                raise BrokerError("MT5 no confirma soporte de SL y TP")
            freeze = getattr(info, "trade_freeze_level", math.inf) * info.point
            low, high = sorted((request["sl"], request["tp"]))
            if not (low > 0 and min(q.bid - low, high - q.ask) > freeze):
                raise BrokerError("SL/TP dentro de la zona de congelación MT5")
            for value in (low, high):
                ticks = value / info.trade_tick_size
                if abs(ticks - round(ticks)) > 1e-7:
                    raise BrokerError("SL/TP fuera del paso del instrumento")
        return request

    def place(self, plan: OrderPlan) -> str:
        info = self._info(plan.symbol)
        request = self._opening(plan, info)
        try:
            result = self._send(request)
        except _InvalidStops:
            if not (
                self.cfg.allow_sltp_fallback
                and info.trade_exemode == self.mt.SYMBOL_TRADE_EXECUTION_MARKET
            ):
                raise
            return self._open_then_protect(plan, info)
        if not result.order:
            raise BrokerError("MT5 sin identificador, conciliar")
        return str(result.order)

    def _open_then_protect(self, plan: OrderPlan, info: Any) -> str:
        # Volver a validar exposición, precio y distancias antes de asumir el intervalo sin SL.
        request = self._opening(plan, info, separate_stops=True)
        sl, tp = request.pop("sl"), request.pop("tp")
        try:
            try:
                self._send(request)
            except Exception:
                # Un timeout o una ejecución parcial también pueden dejar exposición.
                # Solo se permite consultar y proteger una posición identificada.
                logging.getLogger(__name__).warning("DEAL MT5 sin confirmar, verificando posición")
            matches = [
                (p, ticket)
                for p, ticket in self._positions().values()
                if p.owned
                and p.symbol == plan.symbol
                and p.direction == plan.direction
                and self.references[p.position_id] == request["comment"]
            ]
            if len(matches) != 1:
                raise BrokerError("Posición MT5 ausente o ambigua")
            p, ticket = matches[0]
            if not 0 < p.qty <= plan.qty or p.sl not in (0, sl) or p.tp not in (0, tp):
                raise BrokerError("Posición MT5 distinta del plan")
            if not p.sl or not p.tp:
                self._send(
                    dict(
                        action=self.mt.TRADE_ACTION_SLTP,
                        symbol=info.name,
                        position=ticket,
                        sl=sl,
                        tp=tp,
                    )
                )
            confirmed, _ = self._owned(p.position_id)
            if (confirmed.sl, confirmed.tp, confirmed.qty) != (sl, tp, plan.qty):
                raise BrokerError("Ejecución parcial o protección sin confirmar")
            return p.position_id
        except Exception as exc:
            msg = f"URGENTE · {plan.symbol}: verificar ejecución y SL/TP en MT5 antes de continuar"
            logging.getLogger(__name__).critical(msg)
            raise BrokerError(msg) from exc

    def close(self, position_id: str, fraction: float = 1.0) -> None:
        p, ticket = self._owned(position_id)
        qty = p.qty if fraction == 1 else close_qty(p, fraction, self.spec(p.symbol, p.direction))
        request = self._deal(self._info(p.symbol), qty, -p.direction, self.quote(p.symbol))
        request.update(position=ticket, comment="CHB-close")
        self._send(request)

    def trail(self, position_id: str, sl: float) -> None:
        p, ticket = self._owned(position_id)
        info = self._info(p.symbol)
        new_sl = round(round(sl / info.trade_tick_size) * info.trade_tick_size, info.digits)
        tightened(p, new_sl, self.quote(p.symbol), self.spec(p.symbol, p.direction))
        self._send(
            dict(
                action=self.mt.TRADE_ACTION_SLTP,
                symbol=info.name,
                position=ticket,
                sl=new_sl,
                tp=p.tp,
            )
        )

    def settlement(self, row: sqlite3.Row) -> tuple[int, float, str]:
        deals = self.mt.history_deals_get(position=int(row["position_id"]))
        if not deals or not any(d.entry in (1, 3) for d in deals):
            raise BrokerError("Falta confirmación de cierre MT5")
        last = max(deals, key=lambda d: d.time_msc)
        reason = {4: "SL", 5: "TP"}.get(last.reason, "BROKER")
        return (
            self._utc(last.time),
            sum(d.profit + d.commission + d.swap + d.fee for d in deals),
            reason,
        )
