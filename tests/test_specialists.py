import asyncio
from datetime import datetime

import httpx
import pytest

from src.config import load
from src.consensus.scorer import Consensus
from src.core.clock import utc
from src.execution.offline import OfflineProvider
from src.markets.base import Context, HYBRID, PERSONAL, MarketsConfig, Technical
from src.markets.crypto import Crypto
from src.markets.engine import Engine, gate
from src.markets.forex import session
from src.markets.indices import Indices
from src.news_macro.calendar_feed import fresh, refresh
from src.news_macro.headlines_rss import parse, relevant
from src.storage.db import connect


@pytest.mark.parametrize(
    "profile,a,cs,ss,expected",
    [
        (HYBRID, 0.4, 55, 60, False),
        (HYBRID, 0.4, 54, 100, False),
        (HYBRID, 0.4, 100, 59, False),
        (HYBRID, 0.4, 70, 70, True),
        (PERSONAL, 0.8, 100, 34, False),
        (PERSONAL, 0.8, 64, 100, False),
        (PERSONAL, 0.8, 65, 35, False),
        (PERSONAL, 0.8, 80, 35, True),
    ],
)
def test_gate(profile, a, cs, ss, expected):
    final, ok = gate(MarketsConfig(), profile, a, "crypto", ss, Consensus(cs, 3, 0.75))
    assert ok == expected and final == pytest.approx(a * cs + (1 - a) * ss)


def test_via2():
    cfg = MarketsConfig()
    assert gate(cfg, HYBRID, 0.4, "forex", 68, None) == (68, True)
    assert not gate(cfg, HYBRID, 0.4, "forex", 67, None)[1]
    assert not gate(cfg, HYBRID, 0.4, "crypto", 100, None)[1]
    assert not gate(cfg, HYBRID, 0.4, "forex", 100, Consensus())[1]
    assert not gate(cfg, PERSONAL, 0.8, "indices", 100, None)[1]


def test_sessions_and_correlation():
    def stamp(day, hour):
        return int(datetime.fromisoformat(f"2026-07-{day:02}T{hour:02}:00:00+00:00").timestamp())

    assert session(stamp(10, 16), 4) and not session(stamp(10, 17), 4)
    assert not session(stamp(11, 14), 4) and not session(stamp(9, 2), 4)
    cfg = load(True).markets
    t = Technical(1, 10.0, 1.0, 60.0, 2.0, True, False)
    ctx = ("NAS100", stamp(9, 15), cfg["indices"], t)
    assert Indices().score(Context(*ctx)) > 68
    assert Indices().score(Context(*ctx, positions=("US30",))) == 0
    args = ("BTCUSD", stamp(11, 15), cfg["crypto"], t)
    assert Crypto().score(Context(*args, oi=50)) > Crypto().score(
        Context(*args, oi=50, funding=0.01)
    )


def test_engine_offline_universe_and_stale():
    async def run():
        cfg = load(True)
        db = connect(":memory:")
        provider = OfflineProvider(cfg)
        engine = Engine(db, provider, cfg.markets_config, cfg.markets, HYBRID, {}, True)
        now = utc()
        await engine.refresh(now)
        assert (await engine.evaluate("crypto", "BTCUSD", now)).clusters >= 3
        assert await engine.evaluate("crypto", "BTCUSD", now + 901) is None
        assert "XRPUSD" not in cfg.markets["crypto"].symbols
        cfg.markets["crypto"].universe_mode = "B"
        assert "XRPUSD" in cfg.markets["crypto"].symbols
        cfg.markets["crypto"].min_volume_usd = 1e12
        assert await engine.evaluate("crypto", "BTCUSD", now) is None
        await engine.shutdown()
        db.close()

    asyncio.run(run())


def test_calendar_error_invalidates_cache_and_rss_relevance(monkeypatch):
    monkeypatch.delenv("TRADINGECONOMICS_KEY", raising=False)

    async def run():
        db = connect(":memory:")
        now = utc()
        async with httpx.AsyncClient() as client:
            await refresh(db, client, None, now, True)
            assert fresh(db, now) and not fresh(db, now + 900)
            with pytest.raises(ValueError):
                await refresh(db, client, None, now, False)
            assert not fresh(db, now)
        row = parse(
            b"<rss><item><title>Gold</title><pubDate>Fri, 01 Jan 2021 00:00:00 GMT</pubDate></item></rss>",
            now,
        )[0]
        db.execute("INSERT INTO headlines VALUES(?,?,'rss')", row)
        assert relevant(db, "XAUUSD", row[0]) == ["Gold"]
        assert relevant(db, "BTCUSD", row[0]) == []
        db.close()

    asyncio.run(run())


def test_local_feeds_reject_expired_or_invalid_input(tmp_path):
    import json
    from src.consensus.feeds import LocalJSON
    from src.news_macro.calendar_feed import parse_te
    from src.news_macro.macro import refresh as load_macro
    from datetime import timedelta, timezone

    assert [
        e.title
        for e in parse_te(
            [
                dict(Event=title, Importance=weight, Date="2026-12-12T16:00:00", Country="US")
                for title, weight in [("EIA Crude Oil", 2), ("Payrolls", 3), ("Low", 1)]
            ]
        )
    ] == ["EIA Crude Oil", "Payrolls"]
    now = utc()
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"generated_at": now, "entries": []}), encoding="utf8")
    assert asyncio.run(LocalJSON(str(path)).snapshot(now)) == []
    with pytest.raises(ValueError):
        asyncio.run(LocalJSON(str(path)).snapshot(now + 301))

    calls = []

    def handler(request):
        calls.append(request.url.host)
        day = datetime.now(timezone.utc).date()
        if request.url.host == "publicreporting.cftc.gov":
            return httpx.Response(
                200,
                json=[
                    {
                        "cftc_contract_market_code": "099741",
                        "report_date_as_yyyy_mm_dd": str(day),
                        "noncomm_positions_long_all": "30",
                        "noncomm_positions_short_all": "10",
                    }
                ],
            )
        values = [f"{day - timedelta(days=6 - i)},{10 + i}" for i in range(6)]
        return httpx.Response(200, text="date,value\n" + "\n".join(values))

    async def run():
        db = connect(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for _ in range(2):
                data = await load_macro(db, client, now)
                assert data["EUR"] == 0.5 and data["DGS10"] == 1
        db.close()

    asyncio.run(run())
    assert len(calls) == 3
