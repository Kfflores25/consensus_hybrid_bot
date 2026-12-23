from dataclasses import replace
import pytest
from src.compliance.eightcap_guard import Blocked, ComplianceEngine, news_lock
from src.config import load
from src.core.clock import cutoff
from src.core.models import Position

NOW = 1700568000
P = Position("p1", "EURUSD", 1, 0.1, 1.1, 1.09, 1.11, NOW, -3)


def test_server_day(repo, cfg, acct):
    start = cutoff(NOW, cfg.server_timezone, 1)
    assert repo.snapshot(cfg, acct, start - 10, 0) == 5000
    new = replace(acct, balance=5050)
    assert repo.snapshot(cfg, new, start - 1, 0) == 5000
    assert repo.snapshot(cfg, new, start, 0) == 5050
    assert repo.snapshot(cfg, acct, start + 300, 0) == 5050


def test_missing_real_cutoff(repo, cfg, acct):
    from src.storage.repositories import Repo
    from src.core.clock import display

    r = Repo(repo.db, repo.login, "DEMO_MT5")
    with pytest.raises(Blocked, match="saldo verificado"):
        r.snapshot(cfg, acct, NOW, 0)
    day = display(cutoff(NOW, cfg.server_timezone, 1), cfg.server_timezone)[:10]
    cfg.account.verified_snapshots[r.login] = {day: 5100.0}
    assert r.snapshot(cfg, acct, NOW, 0) == 5100.0


def test_daily_floating_and_static(cfg, acct):
    g = ComplianceEngine(cfg)
    with pytest.raises(Blocked, match="diaria"):
        g.budget(replace(acct, equity=4840), 5000)
    with pytest.raises(Blocked, match="total"):
        g.budget(replace(acct, equity=4625), 4700)
    with pytest.raises(Blocked):
        g.budget(acct, 5000, 161)
    assert g.budget(acct, 5000)["daily_used_pct"] == 0


@pytest.mark.parametrize(
    "kind,stage,hard,profit",
    [
        ("ONE_PHASE", "PAYOUT", 0.3, 63),
        ("TWO_PHASE", "ASSESSMENT", 0.5, 180),
        ("TWO_PHASE", "QUALIFICATION", 0.5, 100),
    ],
)
def test_consistency(acct, kind, stage, hard, profit):
    c = load(True, {"account": {"challenge_type": kind, "stage": stage}})
    assert c.preset.consistency[stage] == hard
    with pytest.raises(Blocked, match="consistencia"):
        ComplianceEngine(c).budget(replace(acct, equity=5000 + profit), 5000)


def test_no_one_assessment_limit(acct):
    c = load(True, {"account": {"challenge_type": "ONE_PHASE"}})
    ComplianceEngine(c).budget(replace(acct, equity=5250), 5000)


def test_news_window_and_close(cfg, repo, candidate):
    repo.db.execute("INSERT INTO news_events(ts,title) VALUES(?,?)", (NOW, "CPI"))
    g = ComplianceEngine(cfg)
    for dt in (-900, 0, 900):
        assert news_lock(repo.db, NOW + dt, 15)
    assert not news_lock(repo.db, NOW + 901, 15)
    with pytest.raises(Blocked):
        g.opening(candidate, [], NOW, True)
    for age, lock in [(64, False), (65, True)]:
        with pytest.raises(Blocked):
            g.close(P, NOW + age, lock)
    g.close(P, NOW + 65, False)


def test_no_grid_hedge_limits(cfg, candidate):
    g = ComplianceEngine(cfg)
    for held in (
        [P],
        [replace(P, direction=-1)],
        [replace(P, symbol="USDJPY")],
        [replace(P, symbol="GBPUSD"), replace(P, symbol="AUDUSD")],
        [P] * 10,
    ):
        with pytest.raises(Blocked):
            g.opening(candidate, held, NOW, False)
    g.opening(candidate, [], NOW, False)
    with pytest.raises(Blocked, match="índices"):
        g.opening(
            replace(candidate, market="indices", symbol="US30"),
            [replace(P, symbol="NAS100")],
            NOW + 4 * 3600,
            False,
        )
    assert [
        cfg.risk.cap(s, m)
        for s, m in (
            ("BTCUSD", "crypto"),
            ("US30", "indices"),
            ("WTI", "commodities"),
            ("XAUUSD", "commodities"),
            ("EURUSD", "forex"),
        )
    ] == [5, 20, 10, 30, 40]


def test_personal_is_explicit():
    with pytest.raises(ValueError):
        load(True, {"account": {"profile": "PERSONAL_PURE_CONSENSUS"}})
    assert (
        load(
            True,
            {
                "account": {
                    "challenge_type": "PERSONAL_UNRESTRICTED",
                    "profile": "PERSONAL_PURE_CONSENSUS",
                }
            },
        ).preset
        is None
    )
