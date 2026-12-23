import asyncio
import json
import sqlite3
from datetime import datetime, timezone

import httpx
import pytest

from src.compliance.eightcap_guard import Blocked
from src.markets.base import MarketsConfig
from src.news_macro.calendar_feed import fresh, parse_te, refresh

NOW = 1800000000


def event(country, title="GDP", impact=3):
    date = datetime.fromtimestamp(NOW + 7200, timezone.utc).isoformat()
    return dict(Event=title, Country=country, Importance=impact, Date=date)


def test_calendar_missing_key_invalidates_warm_cache(repo, monkeypatch):
    async def run():
        monkeypatch.setenv("TRADINGECONOMICS_KEY", "fixture")
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[event("US")]))
        async with httpx.AsyncClient(transport=transport) as client:
            await refresh(repo.db, client, None, NOW, False)
            assert fresh(repo.db, NOW)
            monkeypatch.delenv("TRADINGECONOMICS_KEY")
            with pytest.raises(Blocked, match="calendario.*calendar_file"):
                await refresh(repo.db, client, None, NOW + 1, False)
            assert not fresh(repo.db, NOW + 1)
            assert repo.db.execute("SELECT count(*) FROM news_events").fetchone()[0] == 1

    asyncio.run(run())


def test_te_country_selection():
    countries = [
        "US",
        "United States",
        "Euro Area",
        "Germany",
        "UK",
        "Japan",
        "Canada",
        "Australia",
        "Switzerland",
        "China",
        "Global",
        "World",
    ]
    rows = [event(country) for country in countries] + [event("Brazil", "CPI")]
    assert [e.country for e in parse_te(rows, all_countries=False)] == countries
    assert parse_te(rows, all_countries=True)[-1].country == "Brazil"
    rows.extend([event("Mexico", "EIA Crude Oil", 2), event("Canada", "Low", 1)])
    assert [e.country for e in parse_te(rows, all_countries=False, currencies=["cad"])] == [
        "Canada",
        "Mexico",
    ]
    with pytest.raises(ValueError, match="sin eventos"):
        parse_te([event("Brazil")], all_countries=False)


def test_te_auth_failed_refresh_and_recovery(repo, monkeypatch):
    monkeypatch.setenv("TRADINGECONOMICS_KEY", "mock-key")
    db = repo.db
    calls = []

    def handler(request):
        assert request.headers["Authorization"] == "mock-key"
        assert dict(request.url.params) == {"f": "json"}
        calls.append(request)
        if len(calls) == 2:
            assert fresh(db, NOW + 600)
            return httpx.Response(503)
        return httpx.Response(200, json=[event("US"), event("Canada")])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await refresh(db, client, None, NOW, False)
            with pytest.raises(httpx.HTTPStatusError):
                await refresh(db, client, None, NOW + 600, False)
            assert not fresh(db, NOW + 600)
            assert (
                db.execute("SELECT ts FROM feed_cache WHERE source='calendar'").fetchone()[0] == NOW
            )
            status = db.execute(
                "SELECT payload FROM feed_cache WHERE source='calendar_status'"
            ).fetchone()
            assert json.loads(status[0])["stale"] is True
            assert db.execute("SELECT count(*) FROM news_events").fetchone()[0] == 2
            await refresh(db, client, None, NOW + 601, False)
            assert fresh(db, NOW + 601)
            await refresh(
                db, client, None, NOW + 602, False, all_countries=False, currencies=["CAD"]
            )
            assert [r[0] for r in db.execute("SELECT country FROM news_events")] == ["Canada"]
            assert len(calls) == 4

    asyncio.run(run())


def write_calendar(path, **changes):
    data = dict(
        generated_at=NOW - 1800,
        starts=NOW - 86400,
        ends=NOW + 172800,
        events=[dict(ts=NOW + 7200, title="CPI")],
    )
    path.write_text(json.dumps({**data, **changes}), encoding="utf8")


def read_calendar(db, path, now=NOW, **options):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: pytest.fail("red"))
        ) as client:
            await refresh(db, client, str(path), now, False, **options)

    asyncio.run(run())


def test_calendar_atomic_rollback(repo, tmp_path):
    db = repo.db
    path = tmp_path / "calendar.json"
    write_calendar(path)
    read_calendar(db, path)
    assert fresh(db, NOW)
    db.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON news_events
                  BEGIN SELECT RAISE(ABORT, 'fallo'); END""")
    write_calendar(path, generated_at=NOW, events=[dict(ts=NOW + 3600, title="GDP")])
    with pytest.raises(sqlite3.IntegrityError, match="fallo"):
        read_calendar(db, path, NOW + 600)
    assert not fresh(db, NOW + 600)
    assert db.execute("SELECT title FROM news_events").fetchone()[0] == "CPI"
    assert (
        db.execute("SELECT ts FROM feed_cache WHERE source='calendar'").fetchone()[0] == NOW - 1800
    )


@pytest.mark.parametrize("limit", [3599, 86401])
def test_calendar_age_config(limit):
    assert MarketsConfig().calendar_max_age_seconds == 3600
    with pytest.raises(ValueError):
        MarketsConfig(calendar_max_age_seconds=limit)


def test_calendar_max_age_change(repo, tmp_path):
    path = tmp_path / "calendar.json"
    write_calendar(path, generated_at=NOW - 86400)
    read_calendar(repo.db, path, max_age_seconds=86400)
    assert fresh(repo.db, NOW) and not fresh(repo.db, NOW + 1)
    with pytest.raises(ValueError):
        read_calendar(repo.db, path)
    assert not fresh(repo.db, NOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"generated_at": NOW - 3599},
        {"ends": NOW + 86401},
        {"events": [dict(ts=NOW + 2, title="GDP")]},
    ],
)
def test_local_deadlines_between_refreshes(repo, tmp_path, changes):
    path = tmp_path / "calendar.json"
    write_calendar(path, **changes)
    read_calendar(repo.db, path)
    assert fresh(repo.db, NOW + 1)
    assert not fresh(repo.db, NOW + 2)
    with pytest.raises(ValueError):
        read_calendar(repo.db, path, NOW + 2)


@pytest.mark.parametrize(
    "changes",
    [
        {"generated_at": NOW + 1},
        {"starts": NOW - 899},
        {"events": [dict(ts=NOW + 172801, title="GDP")]},
    ],
)
def test_reject_invalid_calendar_coverage(repo, tmp_path, changes):
    path = tmp_path / "calendar.json"
    write_calendar(path, **changes)
    with pytest.raises(ValueError):
        read_calendar(repo.db, path)
    assert not fresh(repo.db, NOW)
