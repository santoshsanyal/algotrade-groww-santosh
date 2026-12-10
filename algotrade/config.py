"""Load config.yaml and secrets from environment (.env). Secrets are never logged."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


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


def load_secrets() -> Secrets:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    key = os.getenv("GROWW_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "GROWW_API_KEY is not set. Copy .env.example to .env and fill in your own keys."
        )
    totp = os.getenv("GROWW_TOTP_SECRET", "").strip() or None
    secret = os.getenv("GROWW_API_SECRET", "").strip() or None
    if not totp and not secret:
        raise RuntimeError("Set GROWW_TOTP_SECRET (recommended) or GROWW_API_SECRET in .env.")
    return Secrets(api_key=key, totp_secret=totp, api_secret=secret)
