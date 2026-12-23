from ..base import Context, MarketSpecialist


class Crypto(MarketSpecialist):
    def score(self, ctx: Context) -> float:
        t = ctx.technical
        if ctx.oi <= 0 or not 15 <= t.rsi <= 85 or t.momentum <= 0:
            return 0.0
        crowded = t.direction * ctx.funding >= ctx.config.funding_extreme
        return 70 + 10 * (t.breakout or t.pullback) - 30 * crowded - 10 * (t.volatility_ratio > 2)
