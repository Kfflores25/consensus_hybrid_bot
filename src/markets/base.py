"""Puertos de análisis. Las estrategias no envían órdenes ni consultan al auditor."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator

HYBRID = "EIGHTCAP_HYBRID"
PERSONAL = "PERSONAL_PURE_CONSENSUS"
CALENDAR_CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF", "CNY", "Global")
Symbol = Annotated[str, Field(pattern="^[A-Z0-9]{2,20}$")]
Points = Annotated[float, Field(ge=0, le=100)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Profile(Strict):
    alpha: float
    consensus_min: Points
    specialist_min: Points
    score_final_min: Points
    standalone_min: Points = 68


def defaults() -> dict[str, Profile]:
    return {
        HYBRID: Profile(alpha=0.4, consensus_min=55, specialist_min=60, score_final_min=62),
        PERSONAL: Profile(alpha=0.8, consensus_min=65, specialist_min=35, score_final_min=65),
    }


class MarketsConfig(Strict):
    profiles: dict[str, Profile] = Field(default_factory=defaults)
    consensus_minutes: int = Field(30, ge=15, le=45)
    min_clusters: int = Field(3, ge=3, le=4)
    min_ratio: float = Field(0.75, ge=0.75, le=1)
    watchlist_size: int = Field(30, ge=25, le=40)
    min_capital: PositiveFloat = 50000
    clone_seconds: int = Field(60, ge=1, le=300)
    clone_hits: int = Field(3, ge=2, le=50)
    calendar_file: str | None = None
    calendar_provider: Literal["hybrid", "tradingeconomics"] = "tradingeconomics"
    opec_file: str = Field("opec.json", min_length=1)
    energy_symbols: list[Symbol] = Field(default_factory=lambda: ["WTI", "BRENT", "NATGAS"])
    calendar_max_age_seconds: int = Field(3600, ge=3600, le=86400)
    calendar_all_countries: bool = True
    calendar_currencies: list[Annotated[str, Field(pattern=r"\S")]] = Field(
        default_factory=lambda: list(CALENDAR_CURRENCIES), min_length=1
    )
    rss_urls: list[str] = Field(
        default_factory=lambda: [
            "https://www.federalreserve.gov/feeds/press_all.xml",
            "https://www.ecb.europa.eu/rss/press.html",
        ],
        min_length=1,
        max_length=10,
    )
    rss_minutes: int = Field(20, ge=15, le=30)

    @model_validator(mode="after")
    def validate_profiles(self) -> "MarketsConfig":
        if set(self.profiles) != {HYBRID, PERSONAL}:
            raise ValueError("Faltan perfiles obligatorios")
        for name, profile in self.profiles.items():
            check_alpha(name, profile.alpha)
        if any(not url.startswith("https://") for url in self.rss_urls):
            raise ValueError("Fuentes RSS requieren HTTPS")
        return self


def check_alpha(profile: str, alpha: float) -> None:
    lo, hi = {HYBRID: (0.3, 0.5), PERSONAL: (0.7, 0.9)}[profile]
    if not lo <= alpha <= hi:
        raise ValueError("Peso del consenso fuera del intervalo del perfil")


class MarketConfig(Strict):
    universe_mode: Literal["A", "B"] = "A"
    symbols_a: list[Symbol] = Field(min_length=1)
    symbols_b: list[Symbol] = Field(min_length=1)
    max_spread_bps: PositiveFloat
    min_volume_usd: PositiveFloat
    min_atr_bps: PositiveFloat = 3
    friday_cutoff_hours: int = Field(4, ge=0, le=17)
    max_currency_exposure: int = Field(2, ge=1, le=10)
    max_correlated_indices: int = Field(1, ge=1, le=3)
    funding_extreme: PositiveFloat = 0.0003
    external_feed: str | None = Field(None, min_length=1)

    @property
    def symbols(self) -> list[str]:
        return self.symbols_a if self.universe_mode == "A" else self.symbols_b

    @model_validator(mode="after")
    def validate_universe(self) -> "MarketConfig":
        if not set(self.symbols_a).issubset(self.symbols_b):
            raise ValueError("El universo ampliado B debe contener A")
        if any(len(set(x)) != len(x) for x in (self.symbols_a, self.symbols_b)):
            raise ValueError("Símbolos duplicados")
        return self


@dataclass(frozen=True)
class SignalCandidate:
    signal_id: str
    symbol: str
    market: str
    direction: int
    atr: float
    h4_candle_ts: int
    consensus_score: float
    specialist_score: float
    score_final: float
    clusters: int
    leader_price: float | None
    dispersion: float
    funding: float
    volatility_ratio: float


@dataclass(frozen=True)
class Technical:
    direction: int
    atr: float
    volatility_ratio: float
    rsi: float
    momentum: float
    breakout: bool
    pullback: bool


@dataclass(frozen=True)
class Context:
    symbol: str
    now: int
    config: MarketConfig
    technical: Technical
    cot: float = 0
    dollar: float = 0
    yields: float = 0
    event: bool = False
    headlines: tuple[str, ...] = ()
    funding: float = 0
    oi: float = 0
    positions: tuple[str, ...] = ()


class MarketSpecialist(ABC):
    @abstractmethod
    def score(self, ctx: Context) -> float:
        """Devuelve 0 si hay veto técnico o de sesión."""


class ExternalSignalFeed(ABC):
    @abstractmethod
    async def snapshot(self, now: int) -> list:
        """Entradas nuevas con propietario, origen e identificador estables."""
