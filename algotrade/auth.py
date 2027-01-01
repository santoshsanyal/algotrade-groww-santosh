"""Login to Groww. Tokens expire daily at 06:00 IST and the token endpoint allows
only 150 calls/day, so the token is cached locally (gitignored) until expiry."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .config import ROOT, Secrets, load_secrets
from .timeutil import IST, now_ist

CACHE = ROOT / ".token_cache.json"


def next_expiry(now: datetime) -> datetime:
    """Next 06:00 IST after `now`."""
    six = now.replace(hour=6, minute=0, second=0, microsecond=0)
    return six if now < six else six + timedelta(days=1)


def _read_cache() -> str | None:
    try:
        data = json.loads(CACHE.read_text())
        if datetime.fromisoformat(data["expires"]) > now_ist() + timedelta(minutes=5):
            return data["token"]
    except Exception:
        return None
    return None


def _write_cache(token: str) -> None:
    CACHE.write_text(json.dumps({"token": token, "expires": next_expiry(now_ist()).isoformat()}))
    try:
        CACHE.chmod(0o600)
    except OSError:
        pass


def get_access_token(secrets: Secrets | None = None, use_cache: bool = True) -> str:
    if use_cache and (tok := _read_cache()):
        return tok
    from growwapi import GrowwAPI

    s = secrets or load_secrets()
    if s.totp_secret:
        import pyotp

        token = GrowwAPI.get_access_token(api_key=s.api_key, totp=pyotp.TOTP(s.totp_secret).now())
    else:
        token = GrowwAPI.get_access_token(api_key=s.api_key, secret=s.api_secret)
    _write_cache(token)
    return token


REQUEST_TIMEOUT_S = 30   # seconds a Groww call may wait for an answer when the caller sets no time limit


def with_time_limits(groww, seconds: float = REQUEST_TIMEOUT_S):
    """Give every call of a Groww client that takes a `timeout` a time limit, unless the caller sets one.
    Groww's client waits for ever for an answer by default: on 31 Dec 2026 one option-chain request that never got
    an answer held the plan build from 10:27 AM into the night. A call that runs out of time raises Groww's timeout
    error, which the callers already treat as "try again". The client keeps its own type, so code that checks for
    the Groww SDK (instruments.download) still finds it."""
    import functools
    import inspect
    import types

    for name in dir(type(groww)):
        if name.startswith("_"):
            continue
        raw = inspect.getattr_static(type(groww), name, None)
        if not isinstance(raw, types.FunctionType):   # plain methods only: no properties, static or class methods
            continue
        fn = getattr(groww, name)
        try:
            params = list(inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            continue
        if "timeout" not in params:
            continue
        at = params.index("timeout")

        def timed(*args, _fn=fn, _at=at, **kwargs):
            if kwargs.get("timeout") is None and len(args) <= _at:   # not given, by name or by position
                kwargs["timeout"] = seconds
            return _fn(*args, **kwargs)

        setattr(groww, name, functools.wraps(fn)(timed))
    return groww


def get_client():
    """Return a logged-in GrowwAPI client whose calls give up after REQUEST_TIMEOUT_S."""
    from growwapi import GrowwAPI

    return with_time_limits(GrowwAPI(get_access_token()))
