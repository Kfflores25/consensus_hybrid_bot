"""Regresiones sin red para cuotas, transacciones y Search."""

import asyncio
import sqlite3

import httpx
import pytest
from test_deepseek_auditor import NOW, Harness, completion

from src.auditor.budget import AIConfig, Blocked, Budget
from src.storage.db import connect


@pytest.fixture
def h(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-auditor")
    db = connect(":memory:")
    yield Harness(db)
    db.close()


def test_distinct_signals_allow_search_retries_and_second_pass(h):
    h.build(per_minute=1, per_hour=1)
    h.responses = [502, completion(needs_web_check=True), {"results": []}, completion()]
    assert h.audit().decision == "APPROVE"
    assert len(h.requests) == 4
    assert h.audit("BLOCK").decision == "VETO"
    assert h.audit("BLOCK", NOW + 61).decision == "VETO"
    assert h.audit("NEXT", NOW + 3600).decision == "APPROVE"
    assert len(h.requests) == 5


def test_burst_counts_eight_signals_with_search(h):
    h.build(per_minute=10, http_per_minute=30)
    h.responses = [completion(), {"results": []}, completion()] * 8
    for i in range(8):
        assert h.audit(f"FX{i}", upcoming_event=True).decision == "APPROVE"
    assert len(h.requests) == 24
    assert "ráfaga" in h.audit("FX9").reason
    assert h.client.paused(NOW)


@pytest.mark.parametrize("quota", ["http_per_minute", "http_per_hour"])
def test_total_http_includes_recheck_and_weekly(h, quota):
    h.build(**{quota: 3})
    h.responses = [completion(raw="# Informe"), completion(), {"results": []}]
    assert asyncio.run(h.client.weekly(NOW, {}))
    assert "HTTP" in h.audit(upcoming_event=True).reason
    assert len(h.requests) == 3


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("timeout"), 503])
@pytest.mark.parametrize("stage", ["first", "search", "second"])
def test_transient_failure_allows_next_signal_same_symbol(h, failure, stage):
    h.build(retries=0)
    prefix = {"first": [], "search": [completion()], "second": [completion(), {"results": []}]}
    h.responses = [*prefix[stage], failure]
    assert h.audit(upcoming_event=True).decision == "VETO"
    h.build()
    assert h.audit(ts=NOW + 2).decision == "APPROVE"
    assert "Espera" in h.audit(ts=NOW + 3, price_zone=25).reason


def test_empty_is_successful_without_charge_and_final_pass_is_explicit(h):
    h.responses = [completion(needs_web_check=True), {"results": []}, completion()]
    assert h.audit().decision == "APPROVE"
    assert len(h.requests) == 3
    system, user = h.requests[-1][1]["messages"]
    assert "needs_web_check=false" in system["content"]
    assert "needs_web_check=true" not in system["content"]
    assert '"web":[]' in user["content"]
    row = h.db.execute("SELECT status,cost_nano FROM ai_requests WHERE service='search'").fetchone()
    assert tuple(row) == ("ok", 0)
    assert h.client.spent(NOW) == pytest.approx(2 * 0.00001965)
    assert h.db.execute("SELECT estimated_cost_usd FROM ai_audits").fetchone()[0] == h.client.spent(
        NOW
    )


@pytest.mark.parametrize("bad", [403, 502, httpx.ReadTimeout("timeout"), {"results": None}, {}])
def test_failed_search_releases_reservation_and_keeps_attempt(h, bad):
    h.responses = [completion(), bad]
    assert h.audit(upcoming_event=True).decision == "VETO"
    assert len(h.requests) == 2
    assert (
        h.db.execute("SELECT cost_nano FROM ai_requests WHERE service='search'").fetchone()[0] == 0
    )
    assert h.client.spent(NOW) == pytest.approx(0.00001965)
    assert h.db.execute("SELECT estimated_cost_usd FROM ai_audits").fetchone()[0] == h.client.spent(
        NOW
    )


def test_summary_metadata_private_headers_and_official_endpoint(h, monkeypatch):
    monkeypatch.setenv("OPENAI_ORG_ID", "private-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "private-project")
    monkeypatch.setenv("OPENAI_API_KEY", "private-key")
    sent = []

    def handle(request):
        sent.append(request)
        return h.handle(request)

    h.client.transport = httpx.MockTransport(handle)
    row = dict(
        title="Riesgo",
        date="2026-06-01T00:00:00Z",
        authority=3,
        snippet="Corto",
        summary="Largo" + "x" * 10000,
        content="Privado",
    )
    h.responses = [completion(), {"results": [row]}, completion()]
    assert h.audit(upcoming_event=True).decision == "APPROVE"
    assert str(sent[1].url) == "https://api.deepseek.com/v1/tools/search"
    for request in sent:
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer offline-auditor"
        assert "OpenAI-Organization" not in request.headers
        assert "OpenAI-Project" not in request.headers
    content = h.requests[-1][1]["messages"][1]["content"]
    for text in ("Riesgo", "Largo", row["date"], '"authority":3'):
        assert text in content
    for text in ("Corto", "Privado", "x" * 321):
        assert text not in content


@pytest.mark.parametrize("config, limit", [({}, 3000), ({"weekly_max_tokens": 1600}, 1600)])
def test_weekly_output_limit(h, config, limit):
    h.build(**config)
    h.responses = [completion(raw="# Semana")]
    assert asyncio.run(h.client.weekly(NOW, {})) == "# Semana"
    assert h.requests[0][1]["max_tokens"] == limit


def test_callbacks_can_open_transaction_even_on_denied_reservation(h):
    states = []

    def notify(message):
        states.append(h.db.in_transaction)
        h.db.execute("BEGIN IMMEDIATE")
        h.db.commit()

    assert h.db.isolation_level is None
    budget = Budget(h.db, AIConfig(), notify)
    req = budget.reserve(NOW, "s", "BTCUSD", "audit", 500_000_000, True)
    budget.settle(NOW, req, 500_000_000, True)
    with pytest.raises(Blocked):
        budget.reserve(NOW, "s2", "ETHUSD", "audit", 600_000_000, True)
    assert budget.paused(NOW)
    assert states == [False, False]


def test_outer_transaction_preserves_ownership_and_rolls_back_notices(h):
    for commit in (False, True):
        h.db.execute("BEGIN IMMEDIATE")
        req = h.client.reserve(NOW, "s", "BTCUSD", "audit", 500_000_000, True)
        h.client.settle(NOW, req, 500_000_000, True)
        assert h.db.in_transaction and not h.notices
        if commit:
            h.db.commit()
        else:
            h.db.rollback()
        assert not h.client.paused(NOW)
        assert len(h.notices) == int(commit)


def test_existing_requests_survive_reopen_and_do_not_extend_window(tmp_path):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE ai_requests (
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, signal_id TEXT NOT NULL,
            symbol TEXT NOT NULL, service TEXT NOT NULL, cost_nano INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        );
        PRAGMA user_version=1;
    """)
    old.executemany(
        "INSERT INTO ai_requests VALUES(NULL,?,'old','XX','audit',100,'ok')", [(NOW,), (NOW + 45,)]
    )
    old.commit()
    old.close()
    db = connect(path)
    try:
        budget = Budget(db, AIConfig(per_minute=1), lambda msg: None)
        assert budget.spent(NOW) == pytest.approx(200 / 1e9)
        with pytest.raises(Blocked):
            budget.reserve(NOW + 59, "new", "YY", "audit", 10, True)
        assert budget.reserve(NOW + 60, "new", "YY", "audit", 10, True) == 3
    finally:
        db.close()
