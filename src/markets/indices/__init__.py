from datetime import datetime
from zoneinfo import ZoneInfo

from ..base import Context, MarketSpecialist

US = {"US30", "NAS100", "SPX500"}
HOURS = {
    **{s: ("America/New_York", 570, 960) for s in US},
    "GER40": ("Europe/Berlin", 540, 1050),
    "UK100": ("Europe/London", 480, 990),
    "JPN225": ("Asia/Tokyo", 540, 930),
}


def cash_open(symbol: str, now: int) -> bool:
    tz, start, end = HOURS[symbol]
    local = datetime.fromtimestamp(now, ZoneInfo(tz))
    minute = 60 * local.hour + local.minute
    return (
        local.weekday() < 5
        and start <= minute < end
        and not (symbol == "JPN225" and 690 <= minute < 750)
    )


class Indices(MarketSpecialist):
    def score(self, ctx: Context) -> float:
        if not cash_open(ctx.symbol, ctx.now):
            return 0.0
        if (
            ctx.symbol in US
            and sum(s in US for s in ctx.positions) >= ctx.config.max_correlated_indices
        ):
            return 0.0
        t = ctx.technical
        if not 0.25 <= t.volatility_ratio <= 3 or t.momentum <= 0:
            return 0.0
        return 67 + min(15.0, t.momentum * 5) - 12 * ctx.event - 5 * t.direction * ctx.yields
