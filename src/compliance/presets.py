from typing import Literal, Annotated
from pydantic import Field, PositiveFloat, PositiveInt, model_validator
from src.markets.base import Strict, check_alpha, PERSONAL

TIERS = (5000, 10000, 25000, 50000, 100000, 200000)
MARKETS = ("crypto", "forex", "indices", "commodities")
Ratio = Annotated[float, Field(gt=0, lt=1)]
Stage = Literal["ASSESSMENT", "QUALIFICATION", "PAYOUT"]


class Preset(Strict):
    fees: dict[int, PositiveFloat]
    minimum_days: dict[Stage, PositiveInt]
    daily: Ratio
    daily_buffer: Ratio
    total: Ratio
    total_buffer: Ratio
    targets: dict[Stage, Ratio]
    consistency: dict[Stage, Ratio]
    soft: Ratio
    leverage: int = Field(ge=1, le=100)

    @model_validator(mode="after")
    def limits(self) -> "Preset":
        if set(self.fees) != set(TIERS) or not (
            self.daily_buffer < self.daily and self.total_buffer < self.total
        ):
            raise ValueError("Preset o buffers incorrectos")
        if self.minimum_days.keys() != self.targets.keys() or any(
            x <= self.soft for x in self.consistency.values()
        ):
            raise ValueError("Etapas o consistencia incorrectas")
        return self


class Account(Strict):
    challenge_type: Literal["ONE_PHASE", "TWO_PHASE", "PERSONAL_UNRESTRICTED"]
    stage: Stage
    initial_balance: PositiveFloat
    split_pct: Literal[80, 90]
    reset_hour_server: int = Field(ge=0, le=23)
    profile: Literal["EIGHTCAP_HYBRID", "PERSONAL_PURE_CONSENSUS"]
    alpha: dict[str, float]
    gradual_exit: bool
    verified_snapshots: dict[str, dict[str, PositiveFloat]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_account(self) -> "Account":
        if self.challenge_type != "PERSONAL_UNRESTRICTED" and (
            self.initial_balance not in TIERS or self.profile == PERSONAL
        ):
            raise ValueError("Reto requiere tier válido y perfil híbrido")
        if self.profile != PERSONAL and self.gradual_exit:
            raise ValueError("Solo el perfil personal admite salida gradual")
        if set(self.alpha) - set(MARKETS):
            raise ValueError("Mercado desconocido")
        for a in self.alpha.values():
            check_alpha(self.profile, a)
        return self


class Risk(Strict):
    risk_per_trade_pct: float = Field(ge=0.25, le=1)
    sl_atr: PositiveFloat
    tp_atr: PositiveFloat
    paper_triple_swap: bool = False
    slippage_bps: float = Field(ge=0, le=100)
    max_move_bps: PositiveFloat
    max_leader_bps: PositiveFloat
    cooldown_minutes: PositiveInt
    max_trades: int = Field(ge=1, le=10)
    min_hold_seconds: int = Field(ge=65)
    news_minutes: int = Field(ge=15)
    lot_caps: dict[str, PositiveFloat]
    commission: dict[str, Annotated[float, Field(ge=0)]]
    reference_leverage: dict[str, PositiveFloat]

    def cap(self, symbol: str, market: str) -> float:
        return self.lot_caps.get(symbol, self.lot_caps[market])
