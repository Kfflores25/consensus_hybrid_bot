from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    ts: int

    def __post_init__(self) -> None:
        if not 0 < self.bid <= self.ask or not isfinite(self.ask):
            raise ValueError("Cotización inválida")

    @property
    def spread_bps(self) -> float:
        return (self.ask - self.bid) * 10000 / self.bid

    def price(self, direction: int) -> float:
        return self.ask if direction == 1 else self.bid


@dataclass(frozen=True)
class Spec:
    volume_min: float
    volume_step: float
    volume_max: float
    tick_size: float
    tick_value: float
    margin_per_lot: float
    notional_per_lot: float
    swap_long: float = 0
    swap_short: float = 0
    stop_distance: float = 0


@dataclass(frozen=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class AccountState:
    login: str
    balance: float
    equity: float
    margin: float
    free_margin: float
    leverage: float
    details: dict


@dataclass(frozen=True)
class OrderPlan:
    signal_id: str
    symbol: str
    market: str
    direction: int
    qty: float
    entry: float
    sl: float
    tp: float
    commission: float
    margin: float
    risk: float


@dataclass(frozen=True)
class Position:
    position_id: str
    symbol: str
    direction: int
    qty: float
    entry: float
    sl: float
    tp: float
    opened_at: int
    pnl: float
    owned: bool = True


# El candidato pertenece al puerto de mercados y el veredicto al contrato JSON.
from src.markets.base import SignalCandidate as SignalCandidate  # noqa: E402
from src.auditor.validator import AuditVerdict as AuditVerdict  # noqa: E402
