from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    return datetime.now(IST)


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def is_market_open(cfg: dict, at: datetime | None = None) -> bool:
    at = at or now_ist()
    if at.weekday() >= 5:  # exchange holidays are not handled here yet
        return False
    o, c = parse_hhmm(cfg["session"]["market_open"]), parse_hhmm(cfg["session"]["market_close"])
    return o <= at.time() <= c
