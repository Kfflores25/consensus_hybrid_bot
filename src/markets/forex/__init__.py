from datetime import datetime
from zoneinfo import ZoneInfo

from ..base import Context, MarketSpecialist


def session(now: int, cutoff: int) -> bool:
    ny = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
    london = datetime.fromtimestamp(now, ZoneInfo("Europe/London"))
    if ny.weekday() >= 5 or (ny.weekday() == 4 and ny.hour >= 17 - cutoff):
        return False
    return 8 <= london.hour < 17 or 8 <= ny.hour < 17


class Forex(MarketSpecialist):
    def score(self, ctx: Context) -> float:
        t = ctx.technical
        if not session(ctx.now, ctx.config.friday_cutoff_hours) or not (t.breakout or t.pullback):
            return 0.0
        usd = int(ctx.symbol[:3] == "USD") - int(ctx.symbol[3:] == "USD")
        return 70 + t.direction * (10 * ctx.cot + usd * (8 * ctx.dollar + 4 * ctx.yields))
