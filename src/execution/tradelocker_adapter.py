"""TradeLocker Public API REST. Columnas obtenidas del servidor por cuenta."""

import math
import os
import sqlite3
import time
from typing import Any

import httpx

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


def _seconds(value: str | int) -> int:
    ts = int(value)
    return ts // 1000 if ts > 10**11 else ts


class TradeLockerAdapter:
    def __init__(self, config: BrokerConfig, mode: str, client: httpx.Client | None = None):
        require_live(mode)
        env = config.tradelocker_environment
        if mode == "DEMO_MT5" or (mode == "LIVE" and env != "live"):
            raise BrokerError("Entorno TradeLocker incompatible")
        self.mode, self.cfg = mode, config
        self.login = os.getenv("TL_ACCOUNT_ID", "")
        if not self.login.isdecimal() or not all(
            os.getenv("TL_" + k) for k in ("EMAIL", "PASSWORD", "SERVER")
        ):
            raise BrokerError("Faltan credenciales o cuenta TradeLocker")
        self.client = client or httpx.Client(
            base_url=f"https://{env}.tradelocker.com/backend-api/",
            timeout=12,
            follow_redirects=False,
            trust_env=False,
        )
        self.account_path = f"trade/accounts/{self.login}/"
        self.access = self.refresh = self.acc_num = ""
        self.next_call = 0.0
        self.route_intervals: dict[str, float] = {}
        self.route_ready: dict[str, float] = {}
        self.mapping: dict[str, str] = {}
        self.references: dict[str, str] = {}
        self.instruments: dict[str, dict] = {}
        try:
            self._auth()
            accounts = self._request("GET", "auth/jwt/all-accounts")["accounts"]
            matches = [a for a in accounts if str(a["id"]) == self.login]
            if len(matches) != 1 or matches[0]["currency"] != "USD":
                raise BrokerError("No se encontró la cuenta USD indicada")
            self.acc_num = str(matches[0]["accNum"])
            self.layout = self._get("trade/config")
            for limit in self.layout.get("rateLimits", []):
                name = limit["rateLimitType"]
                seconds = {"SECONDS": 1, "MINUTES": 60}[limit["measure"]]
                interval = seconds * float(limit["intervalNum"]) / float(limit["limit"])
                if not 0 < interval < math.inf:
                    raise BrokerError("Límite TradeLocker inválido")
                self.route_intervals[name] = max(interval + 0.01, self.route_intervals.get(name, 0))
        except Exception:
            self.shutdown()
            raise

    def shutdown(self) -> None:
        self.access = self.refresh = ""
        self.client.close()

    def _auth(self) -> None:
        if self.refresh:
            try:
                result = self._request(
                    "POST", "auth/jwt/refresh", json={"refreshToken": self.refresh}
                )
            except BrokerError:
                self.refresh = ""
                return self._auth()
        else:
            result = self._request(
                "POST",
                "auth/jwt/token",
                json={k: os.environ["TL_" + k.upper()] for k in ("email", "password", "server")},
            )
        self.access, self.refresh = result["accessToken"], result["refreshToken"]
        if not self.access or not self.refresh:
            raise BrokerError("Sesión TradeLocker incompleta")

    def _request(self, method: str, path: str, **kwargs: Any) -> dict:
        auth = path in ("auth/jwt/refresh", "auth/jwt/token")
        if method != "GET" and not auth:
            require_live(self.mode)
            if self.mode != "LIVE":
                raise BrokerError("TradeLocker de solo lectura")
        endpoint = path.rsplit("/", 1)[-1]
        route = {
            "history": "QUOTES_HISTORY",
            "quotes": "QUOTES",
            "state": "GET_ACCOUNTS_STATE",
            "ordersHistory": "GET_ORDERS_HISTORY",
            "instruments": "GET_INSTRUMENTS",
            "positions": "GET_POSITIONS",
            "orders": "GET_ORDERS",
        }.get(endpoint, endpoint)
        if not auth and method != "GET":
            route = {"POST": "PLACE_ORDER", "DELETE": "PLACE_ORDER", "PATCH": "MODIFY_POSITION"}[
                method
            ]
        for attempt in range(3 if method == "GET" else 1):
            headers = {}
            if not auth:
                headers["Authorization"] = "Bearer " + self.access
                if self.acc_num:
                    headers["accNum"] = self.acc_num
            if os.getenv("TL_API_KEY"):
                headers["developer-api-key"] = os.environ["TL_API_KEY"]
            ready = max(self.next_call, self.route_ready.get(route, 0))
            delay = ready - time.monotonic()
            if delay > 15:
                raise BrokerError("TradeLocker en espera por límite de cuota")
            time.sleep(max(0, delay))
            start = time.monotonic()
            self.next_call = start + 0.51
            self.route_ready[route] = start + self.route_intervals.get(route, 0)
            try:
                response = self.client.request(method, path, headers=headers, **kwargs)
            except httpx.TransportError:
                if method == "GET" and attempt < 2:
                    self.next_call += 2**attempt
                    continue
                raise BrokerError("TradeLocker sin respuesta, conciliar") from None
            status = response.status_code
            if status == 401 and method == "GET" and attempt == 0:
                self._auth()
                continue
            if status == 429 or status >= 500:
                retry = response.headers.get("Retry-After", "")
                delay = int(retry) if retry.isdigit() else 2**attempt
                self.next_call += delay
                if method == "GET" and attempt < 2 and delay <= 15:
                    continue
            if not response.is_success:
                raise BrokerError(f"TradeLocker HTTP {status}, comprobar estado")
            try:
                data = response.json()
            except ValueError:
                raise BrokerError("TradeLocker JSON inválido") from None
            if (
                not isinstance(data, dict)
                or data.get("s", "ok" if auth or path.startswith("auth/") else None) != "ok"
            ):
                raise BrokerError("TradeLocker sin confirmación")
            return data
        raise BrokerError("TradeLocker sin respuesta")

    def _get(self, path: str, **params: Any) -> dict:
        return self._request("GET", path, params=params)["d"]

    def _decode(self, name: str, values: list) -> dict:
        columns = self.layout[name + "Config"]["columns"]
        return dict(zip([c["id"] for c in columns], values, strict=True))

    def _rows(self, name: str) -> list[dict]:
        return [self._decode(name, values) for values in self._get(self.account_path + name)[name]]

    def account(self) -> AccountState:
        raw = self._get(self.account_path + "state")["accountDetailsData"]
        data = self._decode("accountDetails", raw)
        balance = float(data["balance"])
        equity = balance + float(data["openNetPnL"])
        return AccountState(
            self.login,
            balance,
            equity,
            float(data["initialMarginReq"]),
            float(data["availableFunds"]),
            float(self.cfg.tradelocker_leverage),
            {
                "currency": "USD",
                "server": os.environ["TL_SERVER"],
                "trade_mode": self.cfg.tradelocker_environment,
                "company": "TradeLocker",
            },
        )

    def symbols(self) -> list[str]:
        items = self._get(self.account_path + "instruments")["instruments"]
        self.instruments = {i["name"]: i for i in items}
        if not items or len(self.instruments) != len(items):
            raise BrokerError("Catálogo TradeLocker incompleto o ambiguo")
        return list(self.instruments)

    def bind(self, mapping: dict[str, str]) -> None:
        if len(set(mapping.values())) != len(mapping):
            raise BrokerError("Mapeo TradeLocker ambiguo")
        self.mapping = mapping.copy()

    def _route(self, symbol: str, kind: str) -> dict:
        item = self.instruments[self.mapping[symbol]]
        routes = [r["id"] for r in item["routes"] if r["type"] == kind]
        if not routes:
            raise BrokerError("Sin ruta TradeLocker")
        return {"tradableInstrumentId": str(item["tradableInstrumentId"]), "routeId": routes[0]}

    def quote(self, symbol: str) -> Quote:
        item = self._get("trade/quotes", **self._route(symbol, "INFO"))
        ts = _seconds(item["t"]) if "t" in item else int(time.time())
        return check_quote(
            Quote(float(item["bp"]), float(item["ap"]), ts), self.cfg.max_tick_age_seconds
        )

    def spec(self, symbol: str, direction: int) -> Spec:
        s = self.cfg.tradelocker_specs.get(symbol)
        if s is None:
            raise BrokerError("Falta la ficha TradeLocker del símbolo")
        return Spec(**s.model_dump())

    def bars(self, symbol: str, timeframe: str, count: int) -> list[Bar]:
        resolution, step = {"H4": ("4H", 14400), "D1": ("1D", 86400)}[timeframe]
        now = int(time.time())
        params = {
            "from": (now - step * (2 * count + 5)) * 1000,
            "to": now * 1000,
            "resolution": resolution,
            **self._route(symbol, "INFO"),
        }
        data = self._get("trade/history", **params)["barDetails"]
        # "v" puede contar ticks. No acreditamos USD si se desconoce su unidad.
        bars = [
            Bar(_seconds(b["t"]), *(float(b[k]) for k in "ohlc"), 0.0)
            for b in data
            if _seconds(b["t"]) + step <= now
        ]
        return sorted(bars, key=lambda b: b.ts)[-count:]

    def positions(self) -> list[Position]:
        rows = self._rows("positions")
        self.references = {str(r["id"]): str(r["strategyId"]) for r in rows}
        if not rows:
            return []
        orders = {str(o["id"]): o for o in self._rows("orders")}
        names = {str(i["tradableInstrumentId"]): k for k, i in self.instruments.items()}
        rev = {real: symbol for symbol, real in self.mapping.items()}
        result = []
        for r in rows:
            name = names[str(r["tradableInstrumentId"])]
            sl = orders.get(str(r["stopLossId"]), {})
            tp = orders.get(str(r["takeProfitId"]), {})
            result.append(
                Position(
                    str(r["id"]),
                    rev.get(name, name),
                    {"buy": 1, "sell": -1}[r["side"]],
                    float(r["qty"]),
                    float(r["avgPrice"]),
                    float(sl.get("stopPrice") or 0),
                    float(tp.get("price") or 0),
                    _seconds(r["openDate"]),
                    float(r["unrealizedPl"]),
                    name in rev and str(r["strategyId"]).startswith(self._prefix()),
                )
            )
        return result

    def _prefix(self) -> str:
        return f"CH{self.cfg.magic_number}-"

    def signal_tag(self, signal_id: str) -> str:
        return (self._prefix() + tag(signal_id))[:32]

    def _owned(self, position_id: str) -> Position:
        for p in self.positions():
            if p.position_id == position_id and p.owned and position_id.isdecimal():
                return p
        raise BrokerError("Posición TradeLocker desconocida o ajena")

    def place(self, plan: OrderPlan) -> str:
        if any(p.symbol == plan.symbol for p in self.positions()):
            raise BrokerError("Ya hay exposición al instrumento")
        state = self.account()
        q, s = self.quote(plan.symbol), self.spec(plan.symbol, plan.direction)
        validate_plan(plan, q, s, state)
        if (
            abs(q.price(plan.direction) - plan.entry)
            > self.cfg.deviation_points * s.tick_size + 1e-10
        ):
            raise BrokerError("Precio fuera de tolerancia")
        strategy = self.signal_tag(plan.signal_id)
        body = dict(
            self._route(plan.symbol, "TRADE"),
            qty=str(plan.qty),
            type="market",
            side="buy" if plan.direction == 1 else "sell",
            validity="IOC",
            stopLoss=plan.sl,
            stopLossType="absolute",
            takeProfit=plan.tp,
            takeProfitType="absolute",
            strategyId=strategy,
        )
        result = self._request("POST", self.account_path + "orders", json=body)
        order_id = str(result["d"]["orderId"])
        for _ in range(3):
            for row in self._rows("ordersHistory"):
                if (
                    str(row["id"]) == order_id
                    and row["status"] == "Filled"
                    and int(row["positionId"])
                ):
                    return str(row["positionId"])
        raise BrokerError("Orden TradeLocker sin posición confirmada, conciliar")

    def close(self, position_id: str, fraction: float = 1.0) -> None:
        p = self._owned(position_id)
        qty = p.qty if fraction == 1 else close_qty(p, fraction, self.spec(p.symbol, p.direction))
        self._request("DELETE", "trade/positions/" + position_id, json={"qty": str(qty)})

    def trail(self, position_id: str, sl: float) -> None:
        p = self._owned(position_id)
        if not p.sl or not p.tp:
            raise BrokerError("No se han podido verificar los stops")
        s = self.spec(p.symbol, p.direction)
        new_sl = round(round(sl / s.tick_size) * s.tick_size, 10)
        tightened(p, new_sl, self.quote(p.symbol), s)
        self._request(
            "PATCH",
            "trade/positions/" + position_id,
            json={
                "stopLoss": new_sl,
                "stopLossType": "absolute",
                "takeProfit": p.tp,
                "takeProfitType": "absolute",
            },
        )

    def settlement(self, row: sqlite3.Row) -> tuple[int, float, str]:
        history = [
            r
            for r in self._rows("ordersHistory")
            if str(r["positionId"]) == row["position_id"] and r["status"] == "Filled"
        ]
        if len(history) < 2:
            raise BrokerError("Historial TradeLocker incompleto")
        units = [float(r["filledQty"]) * {"buy": 1, "sell": -1}[r["side"]] for r in history]
        if abs(sum(units)) > 1e-8:
            raise BrokerError("Queda volumen sin conciliar")
        s = self.spec(row["symbol"], row["direction"])
        gross = -sum(float(r["avgPrice"]) * qty for r, qty in zip(history, units))
        net = gross * s.tick_value / s.tick_size - row["commission"]
        return max(_seconds(r["lastModified"]) for r in history), net, "TL_ESTIMATED"
