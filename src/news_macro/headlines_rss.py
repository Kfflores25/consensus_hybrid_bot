import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from sqlite3 import Connection

import httpx
from defusedxml.ElementTree import fromstring


def parse(raw: bytes, now: int) -> list[tuple[int, str]]:
    if len(raw) > 4000000:
        raise ValueError("RSS excesivo")
    root = fromstring(raw)
    items = root.findall(".//{*}item") + root.findall(".//{*}entry")
    if not items:
        raise ValueError("RSS vacío o incompatible")
    result = []
    for item in items:
        title = " ".join(item.findtext("{*}title", "").split())[:300]
        date = (
            item.findtext("{*}pubDate")
            or item.findtext("{*}published")
            or item.findtext("{*}updated")
            or item.findtext("{*}date")
        )
        if not title or not date:
            continue
        try:
            dt = parsedate_to_datetime(date)
        except ValueError:
            dt = datetime.fromisoformat(date.replace("Z", "+00:00"))
        if dt.tzinfo and int(dt.timestamp()) <= now:
            result.append((int(dt.timestamp()), title))
    if not result:
        raise ValueError("RSS sin fechas verificables")
    return result


async def collect(db: Connection, client: httpx.AsyncClient, urls: list[str], now: int) -> None:
    for url in urls:
        response = await client.get(url, follow_redirects=True)
        rows = parse(response.raise_for_status().content, now)
        db.executemany(
            "INSERT OR IGNORE INTO headlines VALUES(?,?,?)",
            [(ts, title, url) for ts, title in rows],
        )
    db.execute("DELETE FROM headlines WHERE ts<?", (now - 7 * 86400,))


def relevant(db: Connection, symbol: str, now: int) -> list[str]:
    terms = [symbol, "Fed", "FOMC", "inflation", "CPI", "interest rate", "Treasury", "NFP"]
    if len(symbol) == 6:
        terms.extend((symbol[:3], symbol[3:]))
    for code, keywords in {
        "BTC": ["Bitcoin", "crypto"],
        "ETH": ["Ethereum", "crypto"],
        "SOL": ["Solana"],
        "XAU": ["gold", "war"],
        "XAG": ["silver", "war"],
        "EUR": ["ECB", "euro"],
        "GBP": ["Bank of England"],
        "JPY": ["Bank of Japan"],
        "NAS": ["Nasdaq"],
        "SPX": ["S&P"],
        "US3": ["Dow"],
        "GER": ["DAX", "ECB"],
    }.items():
        if symbol.startswith(code) or symbol.endswith(code):
            terms.extend(keywords)
    if symbol in {"WTI", "BRENT", "NATGAS"}:
        terms.extend(["OPEC", "oil", "gas", "Iran", "EIA", "war", "pipeline", "sanctions"])
    pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.I)
    rows = db.execute(
        "SELECT title FROM headlines WHERE ts BETWEEN ? AND ? ORDER BY ts DESC", (now - 86400, now)
    )
    return [row[0] for row in rows if pattern.search(row[0])][:6]
