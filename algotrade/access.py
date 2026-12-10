"""Detect Groww 'Access Forbidden' (plan / permission) errors and explain them once."""
from __future__ import annotations

import logging

log = logging.getLogger("algotrade.access")

PLAN_HELP = (
    "Groww refused market-data access (option chain / historical candles). This usually means your "
    "Trade API plan is the Free Trial, which does NOT include live data or backtesting data. "
    "Fix: subscribe to the Monthly or Yearly plan at https://groww.in/trade-api, then delete the file "
    ".token_cache.json in this folder and start again (the old token keeps the old permissions). "
    "Run `python -m algotrade.check_access` to confirm."
)


def is_forbidden(e: Exception) -> bool:
    try:
        from growwapi.groww.exceptions import GrowwAPIAuthorisationException

        if isinstance(e, GrowwAPIAuthorisationException):
            return True
    except ImportError:
        pass
    s = str(e).lower()
    return "forbidden" in s or "403" in s or "required roles" in s


class ForbiddenGate:
    """After a forbidden error, pause that kind of call and log the help text once."""

    def __init__(self):
        self.blocked: set[str] = set()
        self.warned = False

    def hit(self, kind: str, e: Exception) -> bool:
        if not is_forbidden(e):
            return False
        if kind not in self.blocked:
            self.blocked.add(kind)
            if not self.warned:
                log.error(PLAN_HELP)
                self.warned = True
            log.error("Pausing %s calls: access forbidden.", kind)
        return True

    def ok(self, kind: str) -> bool:
        return kind not in self.blocked
