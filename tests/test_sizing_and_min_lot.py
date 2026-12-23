from dataclasses import replace
import pytest
from src.compliance.eightcap_guard import Blocked
from src.risk.sizing import size
from src.core.models import Quote, Spec

Q = Quote(1.0999, 1.1, 1700000000)
S = Spec(0.01, 0.01, 100, 0.00001, 1, 1100, 110000)


def test_risk_step_and_reduction(cfg, candidate, acct):
    plan = size(cfg, candidate, acct, Q, S)
    assert plan.qty == 0.15
    assert 23 < plan.risk <= 25
    smaller = size(cfg, candidate, acct, Q, S, 0.5, plan)
    assert smaller.qty == 0.07 and smaller.risk <= plan.risk / 2
    assert size(cfg, candidate, acct, Q, replace(S, volume_max=0.05)).qty == 0.05


def test_reject_min_and_margin(cfg, candidate, acct):
    assert size(cfg, candidate, acct, Q, replace(S, volume_min=0.18)).risk < 31.25
    with pytest.raises(Blocked, match="mínimo"):
        size(cfg, candidate, acct, Q, replace(S, volume_min=0.2))
    with pytest.raises(Blocked, match="Margen"):
        size(cfg, candidate, replace(acct, free_margin=5), Q, S)
    with pytest.raises(Blocked):
        size(cfg, candidate, acct, Q, S, 1.01)


def test_post_guard_price_jump(repo, cfg, candidate, monkeypatch):
    from src.execution.offline import OfflineProvider
    from src.execution.dry_run import RealisticPaperBroker
    from src.risk.guardrails import guard

    now = 1700568000
    b = RealisticPaperBroker(repo.db, OfflineProvider(cfg), 5000, 0.5, 1, "UTC")
    monkeypatch.setattr(b, "quote", lambda symbol: replace(Q, ts=now))
    with pytest.raises(Blocked, match="Calendario"):
        guard(cfg, repo, b, candidate, now, 0)
    repo.db.execute("INSERT INTO feed_cache VALUES('calendar',?,'test')", (now,))
    plan, _, _ = guard(cfg, repo, b, candidate, now, 0)
    monkeypatch.setattr(b, "quote", lambda symbol: Quote(1.101, 1.1011, now))
    with pytest.raises(Blocked, match="Salto"):
        guard(cfg, repo, b, candidate, now, 0, 0.5, plan)
