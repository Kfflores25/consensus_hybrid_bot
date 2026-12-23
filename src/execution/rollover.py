"""Calendario de financiación de la simulación y las pistas A/B."""

from datetime import date, datetime
from zoneinfo import ZoneInfo


def swap_units(start: date, end: date, market: str, triple: bool) -> int:
    """Cada corte financia la jornada que acaba de terminar, intervalo [start, end)."""
    days = (end - start).days
    if days < 0:
        raise ValueError("Corte anterior a la última valoración")
    if not triple or market == "crypto":
        return days
    weights = (1, 1, 3, 1, 1, 0, 0)
    weeks, rest = divmod(days, 7)
    return weeks * 7 + sum(weights[(start.weekday() + n) % 7] for n in range(rest))


def weekly_break(market: str, now: int) -> bool:
    if market not in {"forex", "indices", "commodities"}:
        return False
    ny = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
    return (
        (ny.weekday() == 4 and ny.hour >= 17)
        or ny.weekday() == 5
        or (ny.weekday() == 6 and ny.hour < 17)
    )
