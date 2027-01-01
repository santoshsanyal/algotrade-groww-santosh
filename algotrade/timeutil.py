"""Indian market time: IST clock, NSE trading days (weekends and exchange holidays) and session hours."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# NSE trading holidays (equity and F&O). 2026: NSE circular 212/2025 of 12 Dec 2025. 2027: NSE F&O circular
# 179/2026 of 22 Dec 2026 (the 10 weekday holidays; 29 Oct, Diwali, has only a short Muhurat session).
# Add more under `session: holidays:` in config.yaml (YYYY-MM-DD).
NSE_HOLIDAYS = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14", "2026-05-01",
    "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
    "2026-12-25",
    "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19",
    "2027-05-17", "2027-06-16", "2027-10-29",
}


def now_ist() -> datetime:
    return datetime.now(IST)


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def holidays(cfg: dict | None = None) -> set[str]:
    extra = ((cfg or {}).get("session") or {}).get("holidays") or []
    return NSE_HOLIDAYS | {str(d) for d in extra}


def is_trading_day(d: date, cfg: dict | None = None) -> bool:
    return d.weekday() < 5 and d.isoformat() not in holidays(cfg)


def next_trading_day(d: date, cfg: dict | None = None) -> date:
    """The first trading day strictly after d."""
    d += timedelta(days=1)
    while not is_trading_day(d, cfg):
        d += timedelta(days=1)
    return d


def prev_trading_day(d: date, cfg: dict | None = None) -> date:
    """The last trading day strictly before d."""
    d -= timedelta(days=1)
    while not is_trading_day(d, cfg):
        d -= timedelta(days=1)
    return d


def is_market_open(cfg: dict, at: datetime | None = None) -> bool:
    at = at or now_ist()
    if not is_trading_day(at.date(), cfg):
        return False
    o, c = parse_hhmm(cfg["session"]["market_open"]), parse_hhmm(cfg["session"]["market_close"])
    return o <= at.time() <= c


def last_settled_close(now: datetime, cfg: dict | None = None, settle: time = time(15, 45)) -> datetime:
    """When the latest finished session's prices became final: 15:45 IST today once today's session has ended
    (from 15:30), otherwise 15:45 on the previous trading day. Daily candles fetched after this moment already
    contain that session. (Between 15:30 and 15:45 this is a moment still ahead, so nothing counts as final yet.)"""
    d = now.date()
    if not (is_trading_day(d, cfg) and now.time() >= time(15, 30)):
        d = prev_trading_day(d, cfg)
    return datetime.combine(d, settle, tzinfo=IST)
