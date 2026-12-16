"""Strategy registry: name -> class, for the CLI and batch runs. Names also resolve from the original file names."""

from __future__ import annotations

import re
import typing
from dataclasses import fields

from .base import BaseParams, Strategy

REGISTRY: dict[str, type[Strategy]] = {}
CATALOGUE = (  # the order of the original repo's catalogue
    "ao", "cci", "coppock", "disparity", "kst", "macd", "rsi", "rvi", "stoch", "tsi", "williams_r",
    "adx", "aroon", "choppiness", "bollinger", "keltner", "sma", "supertrend",
    "adx_rsi", "bb_kc_rsi", "bb_stoch", "stoch_macd", "williams_r_macd",
)


def _key(text: str) -> str:
    text = re.sub(r"\.py$", "", text.strip(), flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "_", text.replace("%", "_r_").lower()).strip("_").replace("_r_r", "_r")


def register(cls: type[Strategy]) -> type[Strategy]:
    """Class decorator: add a strategy under its ``name``."""
    if cls.name in REGISTRY:
        raise ValueError(f"duplicate strategy name {cls.name!r}")
    REGISTRY[cls.name] = cls
    return cls


def names() -> list[str]:
    """Registered strategy names in catalogue order (any extra registered strategies last)."""
    order = {n: i for i, n in enumerate(CATALOGUE)}
    return sorted(REGISTRY, key=lambda n: order.get(n, len(order)))


def get(name: str) -> type[Strategy]:
    """The strategy class for ``name`` (e.g. ``"rsi"``) or its original file name (e.g. ``"RSI.py"``)."""
    if name in REGISTRY:
        return REGISTRY[name]
    k = _key(name)
    for cls in REGISTRY.values():
        if k in (_key(cls.name), _key(cls.original_file), _key(cls.title)):
            return cls
    raise KeyError(f"Unknown strategy {name!r}. Known: {', '.join(REGISTRY)}")


def _cast(value: str, hint: object) -> object:
    if hint is bool:
        if value.lower() in ("1", "true", "yes", "y", "on"):
            return True
        if value.lower() in ("0", "false", "no", "n", "off"):
            return False
        raise ValueError(f"not a boolean: {value!r}")
    origin = typing.get_origin(hint)
    if origin is tuple:
        args = typing.get_args(hint)
        parts = [p for p in value.replace(" ", "").split(",") if p]
        item = args[0] if args else str
        return tuple(_cast(p, item) for p in parts)
    if hint in (int, float, str):
        return hint(value)
    return value


def parse_params(cls: type[Strategy], pairs: list[str] | None) -> BaseParams:
    """``Params`` from ``key=value`` strings (types taken from the dataclass, e.g. ``n=21 legacy=true``)."""
    hints = typing.get_type_hints(cls.Params)
    known = {f.name for f in fields(cls.Params)}
    values: dict[str, object] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"parameters look like key=value, got {pair!r}")
        k, v = (s.strip() for s in pair.split("=", 1))
        if k not in known:
            raise ValueError(f"{cls.name} has no parameter {k!r} (has: {', '.join(sorted(known))})")
        values[k] = _cast(v, hints[k])
    return cls.Params(**values)


def create(name: str, **params: object) -> Strategy:
    """An instance of strategy ``name`` with parameter overrides."""
    return get(name)(**params)
