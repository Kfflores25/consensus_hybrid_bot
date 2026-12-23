"""Calendario de alto impacto común al guard y a los especialistas."""

import asyncio
import json
import os
import re
from collections.abc import Sequence
from datetime import datetime, timezone, timedelta
from pathlib import Path
from sqlite3 import Connection

import httpx
from pydantic import Field

from src.compliance.eightcap_guard import Blocked
from src.markets.base import CALENDAR_CURRENCIES, MarketsConfig, Strict
from src.news_macro.hybrid import Item, OpecSchedule, hybrid

COUNTRIES = {
    "USD": {"US", "USA", "United States", "United States of America"},
    "EUR": {
        "EU",
        "Euro Area",
        "Eurozone",
        "Euro Zone",
        "European Union",
        "Austria",
        "Belgium",
        "Bulgaria",
        "Croatia",
        "Cyprus",
        "Estonia",
        "Finland",
        "France",
        "Germany",
        "Greece",
        "Ireland",
        "Italy",
        "Latvia",
        "Lithuania",
        "Luxembourg",
        "Malta",
        "Netherlands",
        "Portugal",
        "Slovakia",
        "Slovenia",
        "Spain",
    },
    "GBP": {"GB", "UK", "United Kingdom", "Great Britain"},
    "JPY": {"JP", "Japan"},
    "CAD": {"CA", "Canada"},
    "AUD": {"AU", "Australia"},
    "CHF": {"CH", "Switzerland"},
    "CNY": {"CN", "China", "PRC", "CNH"},
    "GLOBAL": {"World", "Worldwide", "International", "OPEC", "G7", "G20"},
}


class Calendar(Strict):
    generated_at: int
    starts: int
    ends: int
    events: list[Item] = Field(min_length=1)


class CalendarStatus(Strict):
    stale: bool
    valid_until: int


def _current(db: Connection, now: int, source: str | None = None) -> bool:
    row = db.execute(
        """SELECT c.ts,c.payload,s.ts,s.payload FROM feed_cache c
           LEFT JOIN feed_cache s ON s.source='calendar_status' WHERE c.source='calendar'"""
    ).fetchone()
    if row is None:
        return False
    generated, origin, checked, status = row
    if checked is None:  # Caché de versiones anteriores. Renovar en el primer ciclo.
        return source is None and 0 <= now - generated < 900
    try:
        state = CalendarStatus.model_validate_json(status)
    except ValueError:
        return False
    return (
        not state.stale
        and generated <= checked <= now <= state.valid_until
        and now - checked < (600 if source is not None else 900)
        and (source is None or source == origin)
    )


def fresh(db: Connection, now: int) -> bool:
    return _current(db, now)


def energy_block(
    db: Connection, now: int, symbol: str, cfg: MarketsConfig, minutes: int = 15
) -> str:
    """Una incidencia OPEP nunca modifica la vigencia del calendario público."""
    if symbol not in {"WTI", "BRENT", *cfg.energy_symbols}:
        return ""
    if cfg.calendar_file or cfg.calendar_provider != "hybrid":
        return ""
    row = db.execute("SELECT payload FROM feed_cache WHERE source='opec'").fetchone()
    if row:
        try:
            data = OpecSchedule.model_validate_json(row[0])
            data.validate_window()
            return data.reason(now, cfg.calendar_max_age_seconds, minutes)
        except (ValueError, OverflowError):
            pass
    return "OPEP/JMMC sin archivo válido"


async def _sync_opec(db: Connection, now: int, path: Path | None) -> None:
    payload = "null"
    if path:
        try:
            raw = await asyncio.to_thread(path.read_bytes)
            schedule = OpecSchedule.model_validate_json(raw)
            schedule.validate_window()
            payload = schedule.model_dump_json()
        except (ValueError, OSError, OverflowError):
            pass
    db.execute("INSERT OR REPLACE INTO feed_cache VALUES('opec',?,?)", (now, payload))


def parse_te(
    data: list, *, all_countries: bool = True, currencies: Sequence[str] = CALENDAR_CURRENCIES
) -> list[Item]:
    allowed = {code.strip().upper() for code in currencies}
    for code in allowed.copy():
        allowed.update(name.upper() for name in COUNTRIES.get(code, ()))
    events = []
    for e in data:
        title = e["Event"]
        importance = int(e["Importance"])
        if importance not in (1, 2, 3):
            raise ValueError("Importancia inválida")
        if importance == 3 and not all_countries:
            country = e["Country"].strip().upper()
            currency = (e.get("Currency") or "").strip().upper()
            if country not in allowed and currency not in allowed:
                continue
        if importance == 3 or re.search(
            r"crude oil|EIA |OPEC|CPI|non.farm|nonfarm|FOMC|interest rate decision", title, re.I
        ):
            date = datetime.fromisoformat(e["Date"].replace("Z", "+00:00"))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            events.append(Item(ts=int(date.timestamp()), title=title, country=e["Country"]))
    if not events:
        raise ValueError("Calendario sin eventos")
    return events


async def _load(
    client: httpx.AsyncClient,
    path: str | None,
    now: int,
    offline: bool,
    max_age_seconds: int,
    all_countries: bool,
    currencies: Sequence[str],
) -> tuple[int, list[Item], int]:
    stamp = now
    valid_until = now + 899
    if offline:
        return stamp, [], valid_until
    if path:
        if not 3600 <= max_age_seconds <= 86400:
            raise ValueError("Antigüedad máxima fuera de intervalo")
        data = Calendar.model_validate_json(await asyncio.to_thread(Path(path).read_bytes))
        stamp = data.generated_at
        valid_until = min(valid_until, stamp + max_age_seconds, data.ends - 86400)
        if not stamp <= now <= valid_until or data.starts > now - 900:
            raise ValueError("Cobertura temporal insuficiente")
        events = data.events
        if any(not data.starts <= e.ts <= data.ends for e in events):
            raise ValueError("Eventos fuera de cobertura")
    else:
        key = os.environ["TRADINGECONOMICS_KEY"]
        day = datetime.fromtimestamp(now, timezone.utc).date()
        url = (
            "https://api.tradingeconomics.com/calendar/country/All/"
            f"{day - timedelta(days=1)}/{day + timedelta(days=5)}"
        )
        response = await client.get(url, headers={"Authorization": key}, params={"f": "json"})
        events = parse_te(
            response.raise_for_status().json(), all_countries=all_countries, currencies=currencies
        )
    last_event = max(e.ts for e in events)
    if last_event <= now:
        raise ValueError("Calendario sin cobertura futura")
    return stamp, events, min(valid_until, last_event - 1)


def _status(db: Connection, now: int, state: CalendarStatus) -> None:
    db.execute(
        "INSERT OR REPLACE INTO feed_cache VALUES('calendar_status',?,?)",
        (now, state.model_dump_json()),
    )


def _replace(
    db: Connection, now: int, source: str, stamp: int, events: list[Item], valid_until: int
) -> None:
    db.execute("SAVEPOINT calendar")
    try:
        db.execute("DELETE FROM news_events")
        db.executemany(
            "INSERT OR IGNORE INTO news_events(ts,title,country) VALUES(?,?,?)",
            [(e.ts, e.title, e.country) for e in events],
        )
        db.execute("INSERT OR REPLACE INTO feed_cache VALUES('calendar',?,?)", (stamp, source))
        _status(db, now, CalendarStatus(stale=False, valid_until=valid_until))
    except BaseException:
        db.execute("ROLLBACK TO calendar")
        raise
    finally:
        db.execute("RELEASE calendar")


async def refresh(
    db: Connection,
    client: httpx.AsyncClient,
    path: str | None,
    now: int,
    offline: bool,
    *,
    max_age_seconds: int = 3600,
    all_countries: bool = True,
    currencies: Sequence[str] = CALENDAR_CURRENCIES,
    provider: str = "tradingeconomics",
    opec_file: Path | None = None,
) -> None:
    use_hybrid = not offline and not path and provider == "hybrid"
    if offline:
        source = "offline"
    elif path:
        source = json.dumps(["file", path, max_age_seconds])
    else:
        source = json.dumps(["te", all_countries, sorted(currencies)])
    try:
        if (
            not offline
            and not path
            and not use_hybrid
            and not os.getenv("TRADINGECONOMICS_KEY", "").strip()
        ):
            raise Blocked("Falta configurar el calendario con TRADINGECONOMICS_KEY o calendar_file")
        if use_hybrid:
            await _sync_opec(db, now, opec_file)
            source = "hybrid-public-v2"
        if _current(db, now, source):
            return
        if use_hybrid:
            stamp, events, valid_until = await hybrid(client, now)
        else:
            stamp, events, valid_until = await _load(
                client, path, now, offline, max_age_seconds, all_countries, currencies
            )
        _replace(db, now, source, stamp, events, valid_until)
    except BaseException:
        # Registrar el fallo después del rollback sin alterar el último calendario válido.
        _status(db, now, CalendarStatus(stale=True, valid_until=0))
        raise
