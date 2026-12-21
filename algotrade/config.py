"""Load config.yaml and secrets from environment (.env). Secrets are never logged."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

CODE = Path(__file__).resolve().parent.parent            # where the code lives
ROOT = Path(os.environ.get("ALGOTRADE_HOME") or CODE)     # config.yaml, .env and data/ (normally the same folder)


SETTINGS = "data/settings.json"   # dashboard overrides (capital, risk %, what the plan covers), relative to ROOT

def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _int0(v) -> int:
    """A whole number, 0 or more."""
    n = int(float(v))
    if n < 0:
        raise ValueError(v)
    return n


def _int1(v) -> int:
    """A whole number, 1 or more."""
    n = _int0(v)
    if n < 1:
        raise ValueError(v)
    return n


def _float0(v) -> float:
    """A number, 0 or more (0 switches a paper trading step off)."""
    f = float(v)
    if not (0 <= f < float("inf")):
        raise ValueError(v)
    return f


def _hhmm(v) -> str:
    h, m = str(v).strip().split(":")
    if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
        raise ValueError(v)
    return f"{int(h):02d}:{int(m):02d}"


def _levels(v) -> list:
    """Alert levels for paper trading: a list or a comma-separated string of ORB, PDH, PDL, RANGE, MOVE."""
    items = v.split(",") if isinstance(v, str) else list(v)
    out = [str(x).strip().upper() for x in items if str(x).strip().upper() in ("ORB", "PDH", "PDL", "RANGE", "MOVE")]
    return list(dict.fromkeys(out))


# settings.json key -> (config section or None for top level, key, type)
SETTING_KEYS = {
    "capital": (None, "capital", float),
    "risk_per_trade_pct": ("risk", "risk_per_trade_pct", float),
    "daily_max_loss_pct": ("risk", "daily_max_loss_pct", float),
    "include_etfs": ("shares", "include_etfs", _bool),
    "include_sme": ("shares", "include_sme", _bool),
    "include_bse_indices": ("universe", "include_bse_indices", _bool),
    "commodities": ("universe", "commodities", _bool),
    # paper trading (see algotrade/paper.py)
    "max_trades_per_day": ("risk", "max_trades_per_day", _int1),
    "max_open_positions": ("risk", "max_open_positions", _int1),
    "paper_enabled": ("paper", "enabled", _bool),
    "paper_levels": ("paper", "levels", _levels),
    "paper_use_track_record": ("paper", "use_track_record", _bool),
    "paper_last_entry": ("paper", "last_entry", _hhmm),
    "paper_stop_after_losses": ("paper", "stop_after_losses", _int0),
    "paper_again_after_win": ("paper", "again_after_win", _bool),
    "paper_breakeven_at_r": ("paper", "breakeven_at_r", _float0),
    "paper_book_half": ("paper", "book_half", _bool),
    "paper_trail_r": ("paper", "trail_r", _float0),
    "paper_target_r": ("paper", "target_r", float),
    "paper_protect_rupees": ("paper", "protect_rupees", _float0),
    "paper_profit_rupees": ("paper", "profit_rupees", _float0),
    "paper_max_cost_r": ("paper", "max_cost_r", float),
    "paper_max_lots": ("paper", "max_lots", _int0),
    "paper_gap_allowance_r": ("paper", "gap_allowance_r", _float0),
}


def read_settings() -> dict:
    import json

    try:
        o = json.loads((ROOT / SETTINGS).read_text())
        return o if isinstance(o, dict) else {}
    except (OSError, ValueError):
        return {}


def apply_settings(cfg: dict, o: dict) -> dict:
    """Overlay dashboard settings on a config dict (bad or missing values are ignored)."""
    for name, (section, key, typ) in SETTING_KEYS.items():
        if name not in o or o[name] is None:
            continue
        try:
            v = typ(o[name])
        except (TypeError, ValueError):
            continue
        if typ is float and not (v > 0 and v < float("inf")):
            continue
        (cfg.setdefault(section, {}) if section else cfg)[key] = v
    return cfg


def load_config(path: str | Path | None = None) -> dict:
    """config.yaml, with the overrides saved from the dashboard's Settings (data/settings.json)."""
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return apply_settings(cfg, read_settings())


def save_settings(capital: float | None = None, risk_per_trade_pct: float | None = None,
                  daily_max_loss_pct: float | None = None, **toggles) -> dict:
    """Merge new values into data/settings.json (written atomically). Returns the saved settings."""
    import json
    import os

    o = read_settings()
    vals = {"capital": capital, "risk_per_trade_pct": risk_per_trade_pct, "daily_max_loss_pct": daily_max_loss_pct,
            **toggles}
    for k, v in vals.items():
        if k in SETTING_KEYS and v is not None:
            o[k] = SETTING_KEYS[k][2](v)
    p = ROOT / SETTINGS
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(o, indent=1))
    os.replace(tmp, p)
    return o


@dataclass(frozen=True)
class Secrets:
    api_key: str
    totp_secret: str | None
    api_secret: str | None

    def __repr__(self) -> str:  # never print secret values
        return "Secrets(api_key=***, totp_secret=%s, api_secret=%s)" % (
            "***" if self.totp_secret else None,
            "***" if self.api_secret else None,
        )


_B32 = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


class SecretError(RuntimeError):
    """A value in .env is missing or in the wrong format (message is safe to show; no secret values)."""


def _clean(v: str | None) -> str:
    return (v or "").strip().strip('"').strip("'").strip()


def clean_totp_secret(raw: str) -> str:
    """Normalise a TOTP secret: accept an otpauth:// URI, drop spaces/dashes/quotes, uppercase, re-pad.
    Raises SecretError with a plain explanation if it still isn't a valid base32 secret."""
    s = _clean(raw)
    if s.lower().startswith("otpauth://"):
        from urllib.parse import parse_qs, urlparse

        s = (parse_qs(urlparse(s).query).get("secret") or [""])[0]
    s = s.replace(" ", "").replace("-", "").replace("=", "").upper()
    if not s:
        raise SecretError("GROWW_TOTP_SECRET in .env is empty.")
    if s.isdigit() and len(s) in (6, 8):
        raise SecretError(
            "GROWW_TOTP_SECRET looks like a 6-digit code from an authenticator app. That code changes every "
            "30 seconds and won't work here. Paste the TOTP *secret* instead: the long string of letters "
            "A-Z and digits 2-7 shown under the QR code on the Groww Cloud API Keys page.")
    bad = sorted(set(s) - _B32)
    if bad or len(s) < 16:
        raise SecretError(
            "GROWW_TOTP_SECRET in .env is not a valid TOTP secret (it should be only letters A-Z and digits 2-7, "
            f"usually 16-32 characters; yours has {len(s)} characters"
            + (" and includes characters that are not allowed" if bad else "") + "). "
            "Common mix-ups: pasting the long 'TOTP token' (that one goes in GROWW_API_KEY) or the 6-digit code. "
            "On Groww Cloud > API Keys, generate a TOTP key and copy the *secret* shown with the QR code.")
    return s + "=" * (-len(s) % 8)


def load_secrets() -> Secrets:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    key = _clean(os.getenv("GROWW_API_KEY"))
    if not key:
        raise SecretError("GROWW_API_KEY is not set. Copy .env.example to .env and fill in your own keys.")
    totp_raw = _clean(os.getenv("GROWW_TOTP_SECRET"))
    totp = clean_totp_secret(totp_raw) if totp_raw else None
    secret = _clean(os.getenv("GROWW_API_SECRET")) or None
    if not totp and not secret:
        raise SecretError("Set GROWW_TOTP_SECRET (recommended) or GROWW_API_SECRET in .env.")
    return Secrets(api_key=key, totp_secret=totp, api_secret=secret)
