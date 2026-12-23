"""COT Legacy Futures Only y proxies diarios de dólar amplio y tipo a 10 años."""

import csv
import json
from datetime import datetime, timezone, timedelta
from sqlite3 import Connection

import httpx

from src.consensus.ranker import number

CODES = {
    "EUR": "099741",
    "GBP": "096742",
    "JPY": "097741",
    "CAD": "090741",
    "AUD": "232741",
    "NZD": "112741",
    "CHF": "092741",
    "XAUUSD": "088691",
    "XAGUSD": "084691",
    "XPTUSD": "076651",
    "WTI": "067651",
    "NATGAS": "023651",
    "BRENT": "06765T",
}


async def refresh(db: Connection, client: httpx.AsyncClient, now: int) -> dict[str, float]:
    day = datetime.fromtimestamp(now, timezone.utc).date()
    cache = {
        r[0]: (r[1], json.loads(r[2]))
        for r in db.execute("SELECT * FROM feed_cache WHERE source IN ('cot','fred')")
    }
    stamp, cot = cache.get("cot", (0, {}))
    if not (0 <= now - stamp < 604800 and cot):
        codes = ",".join(f"'{c}'" for c in CODES.values())
        date_field = "report_date_as_yyyy_mm_dd"
        res = await client.get(
            "https://publicreporting.cftc.gov/resource/6dca-aqww.json",
            params={
                "$where": f"cftc_contract_market_code in ({codes})",
                "$order": date_field + " DESC",
                "$limit": 100,
            },
        )
        reverse = {v: k for k, v in CODES.items()}
        cot = {}
        for row in res.raise_for_status().json():
            name = reverse[row["cftc_contract_market_code"]]
            age = (day - datetime.fromisoformat(row[date_field]).date()).days
            if name not in cot and 0 <= age <= 13:
                long = number(row["noncomm_positions_long_all"])
                short = number(row["noncomm_positions_short_all"])
                cot[name] = (long - short) / (long + short)
        if not cot:
            raise ValueError("Sin observaciones COT vigentes")
        db.execute("INSERT OR REPLACE INTO feed_cache VALUES('cot',?,?)", (now, json.dumps(cot)))
    stamp, fred = cache.get("fred", (0, {}))
    if not (0 <= now - stamp < 86400 and fred):
        fred = {}
        for series, scale in (("DTWEXBGS", 1.0), ("DGS10", 0.15)):
            res = await client.get(
                "https://fred.stlouisfed.org/graph/fredgraph.csv",
                params={"id": series, "cosd": str(day - timedelta(days=30))},
            )
            rows = list(csv.reader(res.raise_for_status().text.splitlines()))[1:]
            values = [
                number(v)
                for d, v in rows
                if v not in ("", ".") and 0 <= (day - datetime.fromisoformat(d).date()).days < 21
            ]
            fred[series] = max(-1.0, min(1.0, (values[-1] - values[-6]) / scale))
        db.execute("INSERT OR REPLACE INTO feed_cache VALUES('fred',?,?)", (now, json.dumps(fred)))
    return {**cot, **fred, "USD": 0.0}
