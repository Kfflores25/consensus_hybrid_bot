import sqlite3
from math import isfinite
from datetime import datetime
from zoneinfo import ZoneInfo
from src.config import Settings
from src.core.models import Position, AccountState
from src.markets.base import SignalCandidate


class Blocked(ValueError):
    """Rechazo determinista con una razón segura para el registro."""


def news_lock(db: sqlite3.Connection, now: int, minutes: int) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM news_events WHERE ts BETWEEN ? AND ? LIMIT 1",
            (now - minutes * 60, now + minutes * 60),
        ).fetchone()
    )


def legs(symbol: str, direction: int, market: str | None = None) -> dict[str, int]:
    """Las divisas reales comparten matriz FX. Cotizar un CFD en USD no lo convierte en FX."""
    if not market:
        if symbol in {"WTI", "BRENT", "NATGAS", "XAUUSD", "XAGUSD", "XPTUSD"}:
            market = "commodities"
        elif symbol.endswith("USD") and symbol[:3] not in {
            "EUR",
            "GBP",
            "NZD",
            "AUD",
            "CHF",
            "JPY",
            "CAD",
        }:
            market = "crypto"
        else:
            market = "forex"
    if market == "forex" and len(symbol) == 6 and symbol.isalpha():
        return {symbol[:3]: direction, symbol[3:]: -direction}
    if market in {"crypto", "commodities"}:
        asset = symbol.removesuffix("USD")
        return {f"{market}:{asset}": direction, f"{market}:USD": -direction}
    return {}


def exposures(positions: list[Position], markets: dict[str, str] | None = None) -> dict[str, int]:
    result = {}
    for p in positions:
        for key, value in legs(p.symbol, p.direction, (markets or {}).get(p.symbol)).items():
            result[key] = result.get(key, 0) + value
    return result


class ComplianceEngine:
    def __init__(self, c: Settings):
        self.c = c
        self.markets = {
            symbol: name for name, config in c.markets.items() for symbol in config.symbols_b
        }

    def tp_warning(self, equity: float, ref: float, gains: dict[str, float]) -> str | None:
        """Valora el máximo adicional hasta los TP sin contar dos veces la plusvalía flotante."""
        p = self.c.preset
        stage = self.c.account.stage
        if not p or stage not in p.consistency or not gains:
            return None
        target = self.c.account.initial_balance * p.targets[stage]
        projected = (equity - ref + sum(max(0, g) for g in gains.values())) / target
        if projected < p.soft:
            return None
        level = "límite contractual" if projected >= p.consistency[stage] else "pausa interna"
        return (
            f"Revisar TP de {', '.join(sorted(gains))} · proyección {projected:.1%} del objetivo "
            f"({level}, umbrales {p.soft:.0%} / {p.consistency[stage]:.0%}). TP sin modificar."
        )

    def close(self, p: Position, now: int, locked: bool) -> None:
        if locked or now - p.opened_at < self.c.risk.min_hold_seconds or not p.owned:
            raise Blocked("Cierre bloqueado por noticia, titularidad o duración")

    def budget(self, a: AccountState, ref: float, reserved: float = 0) -> dict[str, float]:
        c = self.c
        p = c.preset
        if not isfinite(reserved) or reserved < 0:
            raise Blocked("Riesgo reservado inválido")
        if not all(isfinite(x) and x > 0 for x in (ref, a.balance, a.equity, a.leverage)):
            raise Blocked("Cuenta inválida")
        stats = dict(daily_used_pct=0.0, total_used_pct=0.0, consistency=0.0)
        if p:
            initial = c.account.initial_balance
            if a.equity - reserved <= ref * (1 - p.daily_buffer):
                raise Blocked("Límite interno de pérdida diaria")
            if a.equity - reserved <= initial * (1 - p.total_buffer):
                raise Blocked("Límite interno de pérdida total")
            stage = c.account.stage
            target = initial * p.targets[stage]
            ratio = (a.equity - ref) / target
            if stage in p.consistency and ratio >= p.soft:
                raise Blocked("Pausa de consistencia diaria")
            if a.equity >= initial + target:
                raise Blocked("Objetivo o tope de ciclo alcanzado")
            stats.update(
                daily_used_pct=max(0, 100 * (ref - a.equity) / (ref * p.daily)),
                total_used_pct=max(0, 100 * (initial - a.equity) / (initial * p.total)),
                consistency=ratio,
            )
        return stats

    def opening(
        self, s: SignalCandidate, positions: list[Position], now: int, locked: bool
    ) -> None:
        c = self.c
        if locked:
            raise Blocked("Bloqueo por noticia")
        if len(positions) >= c.risk.max_trades:
            raise Blocked("Máximo de posiciones")
        if any(p.symbol == s.symbol for p in positions):
            raise Blocked("Posición existente, grid o cobertura")
        if s.market != "crypto":
            t = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
            hours = c.markets["forex"].friday_cutoff_hours
            if (
                t.weekday() >= 5
                or (t.weekday() == 4 and t.hour >= 17 - hours)
                or (t.weekday() == 0 and t.hour < 1)
            ):
                raise Blocked("Fin de semana o riesgo de gap")
        if s.market == "forex":
            from src.markets.forex import session

            if not session(now, c.markets["forex"].friday_cutoff_hours):
                raise Blocked("Fuera de sesión Forex")
        if s.market == "indices":
            from src.markets.indices import cash_open

            if not cash_open(s.symbol, now):
                raise Blocked("Fuera de sesión de contado")
        usa = {"US30", "NAS100", "SPX500"}
        correlated = [p for p in positions if p.symbol in usa]
        if s.symbol in usa and (
            len(correlated) >= c.markets["indices"].max_correlated_indices
            or any(p.direction != s.direction for p in correlated)
        ):
            raise Blocked("Correlación de índices")
        if s.market in ("forex", "commodities", "crypto"):
            for currency, side in legs(s.symbol, s.direction, s.market).items():
                held = [
                    legs(p.symbol, p.direction, self.markets.get(p.symbol)).get(currency, 0)
                    for p in positions
                ]
                if -side in held or held.count(side) >= c.markets["forex"].max_currency_exposure:
                    raise Blocked("Cobertura o sobreexposición en " + currency)
