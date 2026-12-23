from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import time


def utc() -> int:
    return int(time.time())


def display(ts: int, zone: str = "UTC") -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M:%S %Z")


def cutoff(ts: int, zone: str, hour: int) -> int:
    local = datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo(zone))
    start = local.replace(hour=hour, minute=0, second=0, microsecond=0, fold=0)
    if start.timestamp() > ts:
        start -= timedelta(days=1)
    return int(start.timestamp())
