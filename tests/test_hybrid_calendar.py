import asyncio
import json
from datetime import date, datetime, timezone
from email.utils import formatdate

import httpx
import pytest

from src.compliance.eightcap_guard import Blocked, news_lock
from src.news_macro import hybrid as h
from src.news_macro.calendar_feed import fresh, refresh, energy_block
from src.markets.base import MarketsConfig

CFG = MarketsConfig(calendar_provider="hybrid")

NOW = int(datetime(2026, 12, 23, 5, tzinfo=timezone.utc).timestamp())
START = date(2026, 12, 23)
END = date(2027, 1, 16)


def row(name="GDP", country="US", **kw):
    return (
        dict(
            name=name,
            countryCode=country,
            timeMode="exact",
            time="2026-12-24T15:30:00Z",
            importance="high",
        )
        | kw
    )


def table(*rows):
    return (
        "<table>"
        + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
        + "</table>"
    )


GAS = "10:30 a.m. eastern time on Thursdays" + table(
    ("Alternate release date", "Day", "Time", "Holiday"),
    ("December 23, 2026 - (Updated)", "Wednesday", "12:00 p.m.", "Christmas"),
    ("November 10, 2027", "Wednesday", "12:00 p.m.", "Veterans Day"),
)
OIL = "10:30 a.m. eastern time on Wednesday" + table(
    ("Week", "Alternate release date", "Day", "Time", "Holiday"),
    ("November 6, 2026", "November 12, 2026", "Thursday", "12:00 p.m.", "Veterans Day"),
    ("January 15, 2027", "January 21, 2027", "Thursday", "12:00 p.m.", "MLK"),
)


def bls(nfp, ipc):
    return "All times on calendar are Eastern Time" + table(
        (nfp, "08:30 AM", "Employment Situation for previous month"),
        (ipc, "08:30 AM", "Consumer Price Index for previous month"),
    )


DEC = bls("Friday, December 04, 2026", "Thursday, December 10, 2026")
JAN = bls("Friday, January 08, 2027", "Wednesday, January 13, 2027")


def test_exact_utc_and_country_filter():
    data = [row(country=c) for c in h.COUNTRIES] + [
        row(country="BR"),
        row("Other", importance="low"),
    ]
    result = h.parse_biquote(data)
    assert {x.country for x in result} == set(h.COUNTRIES) - {"EA"}
    assert {x.ts for x in result} == {1798126200}
    assert h.parse_biquote([row(time="2026-12-24T15:30:00+00:00")])[0].ts == 1798126200


@pytest.mark.parametrize("mode", ["date", "tentative", "unknown", None])
def test_ignore_placeholder(mode):
    assert not h.parse_biquote([row(timeMode=mode, time="2026-12-23T00:00:00Z")])


@pytest.mark.parametrize(
    "stamp", ["2026-12-23", "2026-12-23T17:00:00", "2026-12-23T12:00:00-05:00"]
)
def test_no_implicit_timezone(stamp):
    with pytest.raises(ValueError):
        h.parse_biquote([row(time=stamp)])


def test_eia_holiday_replaces_entire_release():
    base = h.parse_biquote(
        [
            row("EIA Natural Gas Storage Change", importance="low"),
            row("EIA Crude Oil Stocks Change"),
            row("EIA Cushing Crude Oil Stocks Change"),
        ]
    )
    gas = h.parse_eia(GAS, True, START, END)
    oil = h.parse_eia(OIL, False, START, END)
    events = h.reconcile(base, gas + oil)
    assert [x.ts for x in events[:2]] == [1798039800, 1798045200]
    assert 1798126200 not in {x.ts for x in events}
    assert h.parse_eia(OIL, False, date(2027, 1, 18), date(2027, 1, 23))[0].ts == 1800550800


def test_bls_override_and_summer():
    base = h.parse_biquote(
        [
            row("CPI m/m"),
            row("Core CPI y/y"),
            row("Nonfarm Payrolls"),
            row("Unemployment Rate"),
            row("CPI", "GB"),
        ]
    )
    events = h.reconcile(base, h.parse_bls(JAN, date(2027, 1, 1)))
    assert [(e.country, e.ts) for e in events] == [
        ("GB", 1798126200),
        ("US", 1799415000),
        ("US", 1799847000),
    ]
    april = bls("Friday, April 02, 2027", "Tuesday, April 13, 2027")
    assert h.parse_bls(april, date(2027, 4, 1))[0].ts == 1806669000


def opec(path, **changes):
    obj = dict(
        generated_at=NOW,
        starts=NOW - 3600,
        ends=NOW + 172800,
        source_url="https://www.opec.org/test.html",
        ministerial_checked=True,
        jmmc_checked=True,
        events=[dict(kind="JMMC", ts=NOW + 3600, timeMode="exact")],
    )
    path.write_text(json.dumps(obj | changes), encoding="utf8")


def run(db, path, now=NOW, failure=""):
    def handler(req):
        headers = {"Date": formatdate(now, usegmt=True)}
        if req.url.host == "api.biquote.io":
            rows = [row("GDP", c, time="2026-12-25T15:30:00Z") for c in h.COUNTRIES] + [
                row("EIA Natural Gas Storage Change"),
                row("OPEC Meeting"),
            ]
            if failure == "truncated":
                rows = [row()] * 500
            return httpx.Response(200, json=rows, headers=headers)
        if req.url.host == "www.bls.gov":
            html = DEC if "2026/12" in req.url.path else JAN
            if failure == "bls":
                html = html.replace("Employment Situation", "Unknown")
        elif str(req.url) == h.GAS:
            html = GAS
            if failure == "gas":
                return httpx.Response(503)
        else:
            assert str(req.url) == h.OIL
            html = OIL
            if failure == "oil":
                headers["Age"] = "901"
        return httpx.Response(200, text=html, headers=headers)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await refresh(db, client, None, now, False, provider="hybrid", opec_file=path)

    asyncio.run(go())


def test_reconciliation_published_only_once(repo, tmp_path):
    path = tmp_path / "opec.json"
    opec(path)
    run(repo.db, path)
    assert fresh(repo.db, NOW)
    assert news_lock(repo.db, 1798045200 - 900, 15)
    assert not news_lock(repo.db, 1798126200, 15)
    assert news_lock(repo.db, 1799847000, 15)
    assert not repo.db.execute("select ts from news_events where country='Global'").fetchone()
    assert not energy_block(repo.db, NOW, "WTI", CFG)
    assert energy_block(repo.db, NOW + 3600, "WTI", CFG)
    assert not energy_block(repo.db, NOW + 3600, "EURUSD", CFG)
    assert (
        repo.db.execute("select count(*) from news_events where ts=1798045200").fetchone()[0] == 1
    )
    assert not fresh(repo.db, NOW + 900)


@pytest.mark.parametrize("failure", ["gas", "oil", "bls", "truncated"])
def test_failure_keeps_history_but_blocks(repo, tmp_path, failure):
    path = tmp_path / "opec.json"
    opec(path)
    run(repo.db, path)
    with pytest.raises(Blocked):
        run(repo.db, path, NOW + 600, failure)
    assert not fresh(repo.db, NOW + 600)
    assert news_lock(repo.db, 1798045200, 15)


@pytest.mark.parametrize(
    "changes",
    [
        {"ends": NOW + 86399},
        {"generated_at": NOW - 3601},
        {"source_url": "https://opec.org.example/test"},
        {"ministerial_checked": False},
        {"events": [dict(kind="JMMC", ts=NOW + 3600, timeMode="date")]},
    ],
)
def test_opec_rejects_unverified(repo, tmp_path, changes):
    path = tmp_path / "opec.json"
    opec(path, **changes)
    run(repo.db, path)
    assert fresh(repo.db, NOW)
    assert energy_block(repo.db, NOW, "WTI", CFG)


def test_opec_coverage_expires_between_scans(repo, tmp_path):
    path = tmp_path / "opec.json"
    opec(path, ends=NOW + 86401)
    run(repo.db, path)
    assert fresh(repo.db, NOW + 2)
    assert not energy_block(repo.db, NOW + 1, "WTI", CFG)
    assert energy_block(repo.db, NOW + 2, "WTI", CFG)


def test_replaced_opec_file_invalidates_warm_cache(repo, tmp_path):
    import os

    path = tmp_path / "opec.json"
    opec(path)
    run(repo.db, path)
    opec(path, jmmc_checked=False)
    os.utime(path, (NOW, NOW))
    run(repo.db, path, NOW + 1)
    assert fresh(repo.db, NOW + 1)
    assert energy_block(repo.db, NOW + 1, "WTI", CFG)


@pytest.mark.parametrize("missing", [True, False])
def test_opec_missing_or_expired_only_stops_energy(repo, tmp_path, missing):
    path = tmp_path / "opec.json"
    if not missing:
        opec(path, generated_at=NOW - 3601)
    run(repo.db, path)
    assert fresh(repo.db, NOW)
    for sym in ["WTI", "BRENT", "NATGAS"]:
        assert energy_block(repo.db, NOW, sym, CFG)
    for sym in ["XAUUSD", "XAGUSD", "EURUSD", "NAS100", "BTCUSD"]:
        assert not energy_block(repo.db, NOW, sym, CFG)


def test_opec_full_day_utc_half_open(repo, tmp_path):
    path = tmp_path / "opec.json"
    midnight = int(datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp())
    for ts, expected in [
        (midnight - 1, False),
        (midnight, True),
        (midnight + 86399, True),
        (midnight + 86400, False),
    ]:
        opec(
            path,
            generated_at=ts,
            ends=ts + 172800,
            events=[
                dict(kind="Ministerial", timeMode="full_day", date="2026-12-24", note="fixture")
            ],
        )
        run(repo.db, path, ts)
        assert fresh(repo.db, ts)
        assert bool(energy_block(repo.db, ts, "WTI", CFG)) is expected
        assert not energy_block(repo.db, ts, "XAUUSD", CFG)


def test_gas_official_announcement_required_for_cached_table():
    report = "Weekly Natural Gas Storage Report Next Release: December 23, 2026 Notice: December 23 WNGSR will publish at noon"
    events = h.parse_eia(GAS, True, START, END)
    h.verify_gas_release(report, events, NOW)
    for invalid in ["", report.replace("noon", "1 PM"), report.replace("23,", "24,")]:
        with pytest.raises(ValueError):
            h.verify_gas_release(invalid, events, NOW)


def test_eligibility_with_incomplete_opec(repo, tmp_path, candidate):
    from src.config import load
    from src.markets.engine import Engine
    from src.risk.guardrails import guard
    from src.core.models import Quote
    from dataclasses import replace
    from unittest.mock import Mock

    cfg = load()
    run(repo.db, tmp_path / "absent.json")
    provider = Mock()
    provider.quote.return_value = Quote(100, 115, NOW)
    e = Engine(repo.db, provider, cfg.markets_config, cfg.markets, cfg.account.profile, {}, False)
    e.ready_at = e.assets_at = NOW
    e.assets = {"BTCUSD": (0, 1, 1)}
    for market, symbol in [
        ("crypto", "BTCUSD"),
        ("indices", "NAS100"),
        ("forex", "EURUSD"),
        ("commodities", "XAUUSD"),
        ("commodities", "XAGUSD"),
        ("commodities", "WTI"),
    ]:
        provider.reset_mock()
        asyncio.run(e.evaluate(market, symbol, NOW))
        assert provider.quote.called == (symbol != "WTI")
    with pytest.raises(Blocked, match="OPEP"):
        guard(cfg, repo, provider, replace(candidate, symbol="WTI", market="commodities"), NOW, 0)
    provider.account.assert_not_called()
