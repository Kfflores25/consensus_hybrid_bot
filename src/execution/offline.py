"""Serie artificial para pruebas locales. No comparte datos ni identidad con un broker."""

from src.config import Settings
from src.core.clock import utc
from src.core.models import Quote, AccountState, Spec, Bar


class OfflineProvider:
    def __init__(self, c: Settings):
        self.c = c
        self.mapping = {s: m for m, v in c.markets.items() for s in v.symbols_b}

    def bind(self, mapping: dict[str, str]) -> None:
        if set(mapping) - self.mapping.keys():
            raise ValueError("Símbolo sintético desconocido")

    def symbols(self) -> list[str]:
        return list(self.mapping)

    def quote(self, symbol: str) -> Quote:
        v = {"BTCUSD": 60000.0, "ETHUSD": 3000.0, "SOLUSD": 150.0}.get(
            symbol,
            {"forex": 1.1, "indices": 15000.0, "commodities": 100.0, "crypto": 10.0}[
                self.mapping[symbol]
            ],
        )
        return Quote(v, v * 1.0001, utc())

    def spec(self, symbol: str, direction: int) -> Spec:
        price = self.quote(symbol).bid
        market = self.mapping[symbol]
        notional = {"crypto": price, "forex": 100000, "indices": price, "commodities": 100 * price}[
            market
        ]
        return Spec(
            0.01,
            0.01,
            50,
            price / 100000,
            notional / 100000,
            notional / self.c.risk.reference_leverage[market],
            notional,
            -1,
            -1,
        )

    def bars(self, symbol: str, timeframe: str, count: int) -> list[Bar]:
        interval = {"H4": 14400, "D1": 86400}[timeframe]
        end = utc() // interval * interval
        value = self.quote(symbol).bid
        bars = []
        for i in range(count, 0, -1):
            close = value * (0.999 ** (i - 1)) * (1 - 0.003 * (i % 3 == 2))
            bars.append(
                Bar(end - interval * i, close * 0.999, close * 1.002, close * 0.998, close, 1e9)
            )
        return bars

    def account(self) -> AccountState:
        return AccountState(
            "OFFLINE", 5000, 5000, 0, 5000, 100, {"currency": "USD", "server": "Sintético"}
        )

    def shutdown(self) -> None:
        self.mapping.clear()
