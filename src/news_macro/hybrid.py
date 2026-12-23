"""Reconciliación de publicaciones con su organismo emisor, siempre en epoch UTC."""

import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from src.compliance.eightcap_guard import Blocked
from src.markets.base import Strict

ET = ZoneInfo("America/New_York")
COUNTRIES = ("US", "EU", "EA", "GB", "JP", "CA", "AU", "CH", "CN")
BIQUOTE = "https://api.biquote.io/api/calendar"
GAS = "https://ir.eia.gov/ngs/schedule.html"
GAS_RELEASE = "https://ir.eia.gov/ngs/ngs.html"
OIL = "https://www.eia.gov/petroleum/supply/weekly/schedule.php"
BLS = "https://www.bls.gov/schedule/{:%Y/%m}_sched_list.htm"
AGENT = "ConsensusHybridBot/1.0 (private economic calendar; calendar validation)"
MONTHS = (
    "January February March April May June July August September October November December".split()
)
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
BLS_NAMES = {
    "Employment Situation": "BLS Employment Situation / NFP",
    "Consumer Price Index": "BLS CPI",
}
OFFICIAL_US = re.compile(
    r"^(?:EIA\b|(?:Core )?(?:CPI\b|Consumer Price Index\b)|Employment Situation\b|"
    r"(?:Private |Government |Manufacturing )?Non[- ]?farm Payrolls?\b|NFP\b|"
    r"(?:Government|Manufacturing) Payrolls\b|Unemployment Rate\b|Participation Rate\b|"
    r"Average (?:Hourly Earnings|Weekly Hours)\b|U6 Unemployment Rate\b)",
    re.I,
)


class Item(Strict):
    ts: int
    title: str = Field(min_length=1, max_length=400)
    country: str = ""


class Meeting(Strict):
    ts: int
    kind: Literal["Ministerial", "JMMC"]
    timeMode: Literal["exact"]


class DayMeeting(Strict):
    date: str = Field(pattern=r"^\d{4}-\d\d-\d\d$")
    kind: Literal["Ministerial", "JMMC"]
    timeMode: Literal["full_day"]
    note: str = Field(min_length=1, max_length=500)

    @property
    def ts(self) -> int:
        return int(datetime.fromisoformat(self.date).replace(tzinfo=timezone.utc).timestamp())


class OpecSchedule(Strict):
    generated_at: int
    starts: int
    ends: int
    source_url: str = Field(pattern=r"^https://(?:www\.)?opec\.org/[A-Za-z0-9_./-]+$")
    ministerial_checked: bool
    jmmc_checked: bool
    events: list[Meeting | DayMeeting]

    def validate_window(self) -> None:
        if self.ends <= self.starts or any(
            not self.starts <= e.ts <= self.ends
            or (isinstance(e, DayMeeting) and e.ts + 86400 > self.ends)
            for e in self.events
        ):
            raise ValueError("Ventana OPEP inválida")
        if len({(e.ts, e.kind) for e in self.events}) != len(self.events):
            raise ValueError("Reunión OPEP duplicada")

    def reason(self, now: int, max_age: int, minutes: int) -> str:
        if not self.ministerial_checked or not self.jmmc_checked:
            return "OPEP/JMMC sin cobertura conjunta verificada"
        if not 0 <= now - self.generated_at <= max_age:
            return "Archivo OPEP/JMMC caducado o futuro"
        if self.starts > now - minutes * 60 or self.ends < now + 86400:
            return "Cobertura OPEP/JMMC insuficiente"
        for e in self.events:
            if isinstance(e, DayMeeting):
                if e.ts <= now < e.ts + 86400:
                    return f"OPEP {e.kind} · día completo UTC"
            elif abs(now - e.ts) <= minutes * 60:
                return f"OPEP {e.kind} · ventana de noticia"
        return ""


def parse_biquote(rows: list) -> list[Item]:
    if not isinstance(rows, list):
        raise ValueError("Formato biquote")
    result = []
    for row in rows:
        country = row["countryCode"]
        if country not in COUNTRIES or row["timeMode"] != "exact":
            continue
        title = row["name"].strip()
        if row["importance"] not in {"none", "low", "medium", "high"} or not title:
            raise ValueError("Evento biquote inválido")
        if row["importance"] != "high" and not re.search(
            r"\b(CPI|GDP|PMI|FOMC|EIA|OPEC|JMMC|NFP)\b|interest rate decision|nonfarm payroll",
            title,
            re.I,
        ):
            continue
        raw = row["time"]
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.0+)?(?:Z|\+00:00)", raw):
            raise ValueError("biquote sin hora UTC exacta")
        stamp = int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
        result.append(Item(ts=stamp, title=title, country="EU" if country == "EA" else country))
    return result


def reconcile(base: list[Item], official: list[Item]) -> list[Item]:
    # Eliminar la familia completa antes de insertar la publicación canónica.
    # El proveedor puede discrepar tanto en la fecha como en la hora.
    keep = [
        x
        for x in base
        if not (x.country == "US" and OFFICIAL_US.search(x.title))
        and not re.search(r"\b(?:OPEC|OPEP|JMMC)\b", x.title, re.I)
    ]
    unique = {(x.ts, x.country, x.title): x for x in keep + official}
    return [unique[k] for k in sorted(unique)]


def _rows(html: str):
    # Solo las celdas de las tablas oficiales, nunca scripts o enlaces.
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S):
        cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.I | re.S)
        yield [" ".join(unescape(re.sub(r"<[^>]+>", " ", cell)).split()) for cell in cells]


def _day(raw: str) -> date:
    match = re.fullmatch(r"([A-Za-z]+) (\d{1,2}), (\d{4})(?: - \(Updated\))?", raw)
    if not match:
        raise ValueError("Fecha oficial inválida")
    name, day, year = match.groups()
    return date(int(year), MONTHS.index(name) + 1, int(day))


def _eastern(day: date, clock: str) -> int:
    match = re.fullmatch(r"(0?[1-9]|1[0-2]):([0-5]\d) ([AP]M)", clock.upper().replace(".", ""))
    if not match:
        raise ValueError("Hora oficial inválida")
    h, m, ampm = match.groups()
    wall = datetime(
        day.year, day.month, day.day, int(h) % 12 + 12 * (ampm == "PM"), int(m), tzinfo=ET
    )
    if wall.utcoffset() != wall.replace(fold=1).utcoffset():
        raise ValueError("Hora ET ambigua o inexistente")
    return int(wall.timestamp())


def parse_bls(html: str, month: date) -> list[Item]:
    if "All times on calendar are Eastern Time" not in html:
        raise ValueError("BLS sin zona horaria")
    found = {}
    for row in _rows(html):
        if len(row) != 3:
            continue
        raw, clock, title = row
        name = title.split(" for ")[0]
        if name not in BLS_NAMES:
            continue
        weekday, raw = raw.split(", ", 1)
        d = _day(raw)
        if d.replace(day=1) != month or DAYS[d.weekday()] != weekday or name in found:
            raise ValueError("Mes o fecha BLS inconsistente")
        found[name] = Item(ts=_eastern(d, clock), title=BLS_NAMES[name], country="US")
    if found.keys() != BLS_NAMES.keys():
        raise ValueError("BLS sin IPC o empleo")
    return list(found.values())


def parse_eia(html: str, gas: bool, start: date, end: date) -> list[Item]:
    weekday = 3 if gas else 2
    standard = f"10:30 a.m. eastern time on {DAYS[weekday]}"
    if standard not in " ".join(html.split()) or "Alternate release date" not in html:
        raise ValueError("Regla semanal EIA desconocida")
    changes = {}
    for row in _rows(html):
        if not row or "Alternate release date" in row:
            continue
        if len(row) != (4 if gas else 5):
            raise ValueError("Tabla EIA inesperada")
        raw, day, clock, _ = row[-4:]
        d = _day(raw)
        if DAYS[d.weekday()] != day:
            raise ValueError("Día EIA inválido")
        if gas:
            # Un aplazamiento al lunes corresponde al jueves anterior.
            regular = d + timedelta(days=weekday - d.weekday() - (7 if d.weekday() == 0 else 0))
        else:
            regular = _day(row[0]) + timedelta(days=5)
        if regular in changes or regular.weekday() != weekday or abs((d - regular).days) > 4:
            raise ValueError("Excepciones EIA inconsistentes")
        changes[regular] = _eastern(d, clock)
    if not changes or min(changes).year > start.year or max(changes).year < end.year:
        raise ValueError("EIA sin calendario de excepciones vigente")
    events = []
    for i in range(-4, (end - start).days + 5):
        regular = start + timedelta(days=i)
        if regular.weekday() != weekday:
            continue
        ts = changes.get(regular, _eastern(regular, "10:30 AM"))
        if start <= datetime.fromtimestamp(ts, ET).date() <= end:
            events.append(
                Item(
                    ts=ts,
                    country="US",
                    title="EIA Natural Gas Storage Change"
                    if gas
                    else "EIA Crude Oil Stocks Change",
                )
            )
    return events


def verify_gas_release(html: str, events: list[Item], now: int) -> None:
    """Verificación independiente con el informe semanal vigente de la EIA."""
    plain = " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())
    match = re.search(r"Next Release:\s*([A-Za-z]+ \d{1,2}, \d{4})", plain)
    if not match or "Weekly Natural Gas Storage Report" not in plain:
        raise ValueError("Informe EIA sin próxima publicación")
    day = _day(match[1])
    name = day.strftime("%d").lstrip("0")
    when = f"{MONTHS[day.month - 1]} {name}"
    if re.search(re.escape(when) + r" WNGSR will publish at noon\b", plain, re.I):
        clock = "12:00 PM"
    elif day.weekday() == 3 and not re.search(
        r"Notice:.{0,600}" + re.escape(when) + r"\b", plain, re.I
    ):
        clock = "10:30 AM"
    else:
        raise ValueError("Horario excepcional de gas sin confirmar")
    expected = _eastern(day, clock)
    upcoming = [e.ts for e in events if e.ts >= now]
    if not upcoming or min(upcoming) != expected or not now <= expected <= now + 10 * 86400:
        raise ValueError("Discrepancia entre calendario e informe semanal EIA")


async def download(client: httpx.AsyncClient, now: int) -> tuple[list[Item], int]:
    """Descarga pública sin credenciales. Solo devuelve una vista parcial sin OPEP."""
    start = datetime.fromtimestamp(now - 900, ET).date()
    end = start + timedelta(days=24)
    deadline = now + 899

    async def fetch(url: str, **params) -> httpx.Response:
        nonlocal deadline
        r = await client.get(
            url, params=params, headers={"User-Agent": AGENT, "Cache-Control": "no-cache"}
        )
        if url == GAS_RELEASE and r.is_redirect:
            target = r.next_request.url
            if (
                target.scheme != "https"
                or target.host != "ir.eia.gov"
                or target.path != "/secure/ngs/ngs.html"
            ):
                raise ValueError("Redirección EIA inesperada")
            r = await client.send(r.next_request)
        r.raise_for_status()
        dt = parsedate_to_datetime(r.headers["Date"])
        age = int(r.headers.get("Age", "0"))
        if url == GAS and dt.tzinfo and 900 <= age < 86400 and abs(now - dt.timestamp() - age) < 90:
            # La tabla anual en CDN solo sirve como referencia. Exigir además
            # una confirmación operativa <15 min de la EIA para el próximo dato.
            reference = parse_eia(r.text, True, start, end)
            current = await fetch(GAS_RELEASE)
            verify_gas_release(current.text, reference, now)
            return r
        if (
            not dt.tzinfo
            or not -90 <= now - dt.timestamp() < 900
            or not 0 <= int(r.headers.get("Age", "0")) < 900
            or len(r.content) > 4_000_000
        ):
            raise ValueError("Respuesta caducada o excesiva")
        deadline = min(
            deadline, int(dt.timestamp()) + 899, now + 899 - int(r.headers.get("Age", 0))
        )
        return r

    label = "biquote"
    try:
        base = []
        seen = set()
        cursor = start
        while cursor <= end:
            until = min(cursor + timedelta(days=7), end + timedelta(days=1))
            response = await fetch(
                BIQUOTE,
                countries=",".join(COUNTRIES),
                limit=500,
                **{"from": str(cursor), "to": str(until)},
            )
            rows = response.json()
            if not isinstance(rows, list) or not 0 < len(rows) < 500:
                raise ValueError("Descarga vacía o truncada")
            seen.update("EU" if x["countryCode"] == "EA" else x["countryCode"] for x in rows)
            base.extend(parse_biquote(rows))
            cursor = until
        if set(COUNTRIES) - {"EA"} - seen or not any(now < x.ts < now + 25 * 86400 for x in base):
            raise ValueError("Cobertura biquote incompleta")
        official = []
        for gas, url in [(True, GAS), (False, OIL)]:
            label = "EIA gas" if gas else "EIA crudo"
            official.extend(parse_eia((await fetch(url)).text, gas, start, end))
        for month in sorted(
            {(start + timedelta(days=i)).replace(day=1) for i in range((end - start).days + 1)}
        ):
            label = f"BLS {month:%Y-%m}"
            official.extend(parse_bls((await fetch(BLS.format(month))).text, month))
        events = [e for e in reconcile(base, official) if now - 900 <= e.ts <= now + 24 * 86400]
        return events, deadline
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        reason = (
            f"HTTP {exc.response.status_code}"
            if isinstance(exc, httpx.HTTPStatusError)
            else type(exc).__name__
        )
        raise Blocked(f"Calendario bloqueado por {label} ({reason})") from None


async def hybrid(client: httpx.AsyncClient, now: int) -> tuple[int, list[Item], int]:
    public, deadline = await download(client, now)
    if not any(now < e.ts for e in public):
        raise Blocked("Calendario híbrido sin cobertura futura")
    return now, public, min(deadline, public[-1].ts - 1)
