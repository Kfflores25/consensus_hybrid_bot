import pytest

from src.consensus.clustering import Fill, clusters
from src.consensus.feeds import persist
from src.consensus.ranker import Trader, adjusted, rank
from src.consensus.scorer import Consensus, hysteresis, score
from src.markets.base import MarketsConfig
from src.markets.crypto.hyperliquid import opening
from src.storage.db import connect


def entry(w, ts, d=1):
    return Fill(f"{w}-{ts}", w, "BTCUSD", d, 100, 100, ts)


def test_repeated_clones_get_one_vote():
    events = [entry(w, ts + i) for i, w in enumerate("abc") for ts in (20, 500, 1000)]
    events.append(entry("d", 1001))
    groups = clusters(events)
    assert groups["a"] == groups["b"] == groups["c"] != groups["d"]
    traders = {w: (g, 1, 100) for w, g in groups.items()}
    c = score(events, traders, "BTCUSD", 1, 1005, 900, 3)
    assert c.clusters == 2 and c.score < 67
    assert len(set(clusters([entry(w, i) for i in range(8) for w in "ab"]).values())) == 2


def test_freshness_conflict_and_hysteresis():
    traders = {w: (w, 1, 100) for w in "abcde"}
    events = [entry(w, 100) for w in "abc"]

    def at(now):
        return score(events, traders, "BTCUSD", 1, now, 1800, 3)

    assert at(100).score == 100 and at(1000).score == 50 and at(1900).score == 0
    events.append(entry("d", 100, -1))
    assert at(100).ratio == 0.75
    events.append(entry("e", 100, -1))
    assert at(100).ratio < 0.75
    db = connect(":memory:")

    def state(n):
        return hysteresis(db, "BTCUSD", 1, Consensus(n, 3, 1), 55, 3, 0.75, 100)

    assert not state(54) and state(55) and state(47) and not state(42)
    db.close()


def test_positions_and_old_or_duplicate_fills():
    db = connect(":memory:")
    for _ in range(2):
        persist(
            db,
            "crypto",
            [Trader("a", 100, 1)],
            [entry("a", 10)],
            [("a", "BTCUSD", 5)],
            MarketsConfig(),
            5000,
        )
    events = [Fill(*r) for r in db.execute("SELECT * FROM observed_fills")]
    assert events == [entry("a", 10)]
    assert score(events, {"a": ("a", 1, 100)}, "BTCUSD", 1, 5000, 1800, 3).clusters == 0
    assert opening("a", {"dir": "Open Long", "startPosition": "1.0"}) is None
    assert opening("a", {"dir": "Close Short"}) is None
    assert (
        opening(
            "a",
            dict(
                dir="Open Short",
                startPosition="0",
                tid=33,
                px="10",
                sz="5",
                coin="BTC",
                time=100000,
            ),
        ).direction
        == -1
    )
    db.close()


def test_multiple_windows_and_penalty():
    rows = [
        dict(
            ethAddress=f"0x{i:040x}",
            accountValue="100000",
            windowPerformances=[
                [k, {"pnl": str(v)}] for k, v in zip(("week", "month", "allTime"), (100, 200, 400))
            ],
        )
        for i in range(25)
    ]
    assert len(rank({"leaderboardRows": rows + [{}]}, 50000, 30)) == 25
    rows[0]["windowPerformances"][1][1]["pnl"] = "-1"
    with pytest.raises(ValueError):
        rank({"leaderboardRows": rows}, 50000, 30)
    assert adjusted(1, 50000, 100000, 6) < adjusted(1, 100000, 100000, 1)


def test_hyperliquid_recovery_and_cache(monkeypatch):
    import asyncio
    import time
    from src.markets.crypto.hyperliquid import Radar

    db = connect(":memory:")
    radar = Radar(db, MarketsConfig(watchlist_size=25))
    calls = []

    async def fake_request(client, kind, **args):
        calls.append(kind)
        if kind == "board":
            return {
                "leaderboardRows": [
                    {
                        "ethAddress": f"0x{i:040x}",
                        "accountValue": "100000",
                        "windowPerformances": [
                            [k, {"pnl": str(v)}]
                            for k, v in zip(("week", "month", "allTime"), (1000, 3000, 6000))
                        ],
                    }
                    for i in range(25)
                ]
            }
        if kind == "clearinghouseState":
            return {
                "marginSummary": {"accountValue": "100000", "totalNtlPos": "80000"},
                "assetPositions": [{"position": {"coin": "BTC", "szi": "1"}}],
            }
        if kind == "userFills":
            return [
                dict(
                    dir="Open Long",
                    startPosition="0",
                    px="60000",
                    sz="1",
                    time=int(time.time()) * 1000,
                    coin="BTC",
                    tid=1,
                )
            ]
        assert kind == "metaAndAssetCtxs"
        return [
            {"universe": [{"name": "BTC"}]},
            [{"funding": "0.0001", "openInterest": "900", "dayNtlVlm": "1000000"}],
        ]

    monkeypatch.setattr(radar, "request", fake_request)
    for _ in range(2):
        _, assets = asyncio.run(radar.poll())
        assert assets["BTCUSD"] == (0.0001, 900, 1000000)
    assert calls.count("board") == 1
    assert radar.recent(int(time.time()))[1] == assets
    assert radar.recent(int(time.time()) + 301) == (0, {})
    assert db.execute("SELECT count(*) FROM observed_fills").fetchone()[0] == 25
    assert db.execute("SELECT count(*) FROM trader_positions").fetchone()[0] == 25
    db.close()
