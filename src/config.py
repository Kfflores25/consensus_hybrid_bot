import os
import re
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo
import yaml
from dotenv import load_dotenv
from pydantic import Field, model_validator
from src.auditor.client import AIConfig
from src.execution.base import BrokerConfig, require_live
from src.compliance.presets import Account, MARKETS, Preset, Risk
from src.markets.base import MarketConfig, MarketsConfig, Strict

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "config"
load_dotenv(os.getenv("BOT_ENV_FILE") or CONF / ".env", interpolate=False)


def state_home() -> Path:
    override = os.getenv("BOT_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        parent = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        parent = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return (parent / "consensus_hybrid_bot").resolve()


HOME = state_home()


class Settings(Strict):
    execution_mode: Literal["SIMULATION", "DEMO_MT5", "LIVE"]
    offline_dev_mode: bool
    weekly_enabled: bool = True
    display_timezone: str
    server_timezone: str
    scan_seconds: int = Field(ge=10)
    poll_seconds: int = Field(ge=1, le=60)
    account: Account
    risk: Risk
    presets: dict[str, Preset | None]
    broker: BrokerConfig
    ai: AIConfig
    markets_config: MarketsConfig
    markets: dict[str, MarketConfig]
    aliases: dict[str, list[str]]

    @property
    def preset(self) -> Preset | None:
        return self.presets[self.account.challenge_type]

    @property
    def path(self) -> Path:
        return HOME / "data" / ("offline.sqlite" if self.offline_dev_mode else "bot.sqlite")

    @model_validator(mode="after")
    def validate_settings(self) -> "Settings":
        ZoneInfo(self.display_timezone)
        ZoneInfo(self.server_timezone)
        self.broker = self.broker.model_copy(
            update={"server_timezone": self.server_timezone, "max_move_bps": self.risk.max_move_bps}
        )
        require_live(self.execution_mode)
        if os.getenv("BOT_SIMULATION_ONLY") == "1" and self.execution_mode != "SIMULATION":
            raise ValueError("Este proceso solo admite SIMULATION")
        if self.offline_dev_mode and self.execution_mode != "SIMULATION":
            raise ValueError("Offline solo permite simulación")
        if (
            set(self.presets) != {"ONE_PHASE", "TWO_PHASE", "PERSONAL_UNRESTRICTED"}
            or self.presets["PERSONAL_UNRESTRICTED"] is not None
        ):
            raise ValueError("Presets incorrectos")
        for name in ("ONE_PHASE", "TWO_PHASE"):
            p = self.presets[name]
            stages = (
                {"ASSESSMENT", "PAYOUT"}
                if name == "ONE_PHASE"
                else {"ASSESSMENT", "PAYOUT", "QUALIFICATION"}
            )
            if (
                not p
                or set(p.targets) != stages
                or set(p.consistency) != ({"PAYOUT"} if name == "ONE_PHASE" else stages)
            ):
                raise ValueError("Etapas faltantes")
        if self.preset and self.account.stage not in self.preset.targets:
            raise ValueError("Etapa no válida")
        for mapping in (
            self.markets,
            self.risk.lot_caps,
            self.risk.commission,
            self.risk.reference_leverage,
        ):
            if set(MARKETS) - mapping.keys():
                raise ValueError("Falta mercado")
        symbols = [s for m in self.markets.values() for s in m.symbols_b]
        if (
            len(set(symbols)) != len(symbols)
            or set(symbols) - self.aliases.keys()
            or set(self.markets) != set(MARKETS)
        ):
            raise ValueError("Mapeo incompleto o mercado ambiguo")
        for aliases in self.aliases.values():
            if not aliases or any(not re.fullmatch(r"[A-Za-z0-9.#_+ -]{1,64}", a) for a in aliases):
                raise ValueError("Alias inválido")
        return self


def resolve(aliases: dict[str, list[str]], available: list[str]) -> dict[str, str]:
    result = {}
    for key, choices in aliases.items():
        exact = next((s for s in choices if s in available), None)
        matches = [
            s
            for s in available
            if any(re.fullmatch(re.escape(a) + r"(?:[._#-][a-z0-9]+)?", s, re.I) for a in choices)
        ]
        if exact or len(matches) == 1:
            result[key] = exact or matches[0]
    if len(result) != len(set(result.values())):
        raise ValueError("Alias duplicado en broker")
    return result


def merge(base: dict, patch: dict) -> dict:
    result = base.copy()
    for k, v in patch.items():
        result[k] = (
            merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
        )
    return result


def load(offline: bool = False, overrides: dict | None = None) -> Settings:
    raw = yaml.safe_load((CONF / "settings.yaml").read_text("utf8"))
    raw["markets"] = {
        m: yaml.safe_load((CONF / "markets" / (m + ".yaml")).read_text("utf8")) for m in MARKETS
    }
    raw["aliases"] = yaml.safe_load((CONF / "symbols_map.yaml").read_text("utf8"))
    raw = merge(raw, overrides or {})
    if offline:
        if raw["execution_mode"] != "SIMULATION":
            raise ValueError("--offline solo se permite con SIMULATION")
        raw["offline_dev_mode"] = True
    return Settings.model_validate(raw)
