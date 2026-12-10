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


def get_client():
    """Return a logged-in GrowwAPI client."""
    from growwapi import GrowwAPI

    return GrowwAPI(get_access_token())
