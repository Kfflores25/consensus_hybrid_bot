import re

from ..base import Context, MarketSpecialist


class Commodities(MarketSpecialist):
    def score(self, ctx: Context) -> float:
        t = ctx.technical
        metal = ctx.symbol.startswith(("XAU", "XAG", "XPT"))
        macro = -10 * ctx.dollar - 8 * ctx.yields if metal else -4 * ctx.dollar
        hazard = any(
            re.search(r"war|strike|OPEC|sanctions|invasion|pipeline", h, re.I)
            for h in ctx.headlines
        )
        return (
            66
            + 9 * (t.breakout or t.pullback)
            + t.direction * (macro + 12 * ctx.cot)
            - 15 * ctx.event
            - 12 * hazard
        )
