"""Daily price loaders (Twelve Data, Alpha Vantage, yfinance, CSV) with a small local cache.

Every loader returns the same shape: a DataFrame indexed by a tz-naive ``DatetimeIndex`` in ascending order,
with float columns ``open, high, low, close`` and ``volume`` when the source has it.

API keys are read from environment variables (``TWELVE_DATA_API_KEY``, ``ALPHA_VANTAGE_API_KEY``) or passed in.
They are never written to the cache, printed, or put in an error message. Research only: nothing here trades.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Union

import pandas as pd
import requests

OHLCV = ("open", "high", "low", "close", "volume")
TWELVE_DATA_URL = "https://api.twelvedata.com"
ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
TWELVE_DATA_KEY_ENV = "TWELVE_DATA_API_KEY"
ALPHA_VANTAGE_KEY_ENV = "ALPHA_VANTAGE_API_KEY"
CACHE_ENV = "ALGO_STRATEGIES_CACHE"
SOURCES = ("auto", "twelvedata", "alphavantage", "yfinance", "csv")

DateLike = Union[str, pd.Timestamp, None]  # Union, not |: the console still runs Python 3.9


class DataError(RuntimeError):
    """A loader could not return prices (missing key, API error, bad file)."""


# ---- helpers ------------------------------------------------------------------------------------------------
def read_api_key(env: str, key: str | None = None) -> str:
    """The key passed in, else the environment variable ``env``. Raises DataError when neither is set."""
    key = (key or os.environ.get(env, "")).strip()
    if not key:
        raise DataError(f"Set the {env} environment variable (or pass api_key=...).")
    return key


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case OHLCV columns as floats on a sorted, tz-naive, de-duplicated DatetimeIndex."""
    out = df.rename(columns=lambda c: re.sub(r"^\d+\.\s*", "", str(c)).strip().lower())
    missing = [c for c in ("open", "high", "low", "close") if c not in out.columns]
    if missing:
        raise DataError(f"Price data is missing columns: {', '.join(missing)}")
    out = out[[c for c in OHLCV if c in out.columns]].apply(pd.to_numeric, errors="coerce").astype(float)
    idx = pd.DatetimeIndex(pd.to_datetime(out.index))
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    out.index = idx
    out.index.name = "datetime"
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out.dropna(subset=["close"])


def slice_dates(df: pd.DataFrame, start: DateLike = None, end: DateLike = None) -> pd.DataFrame:
    """Rows with ``start <= index <= end`` (either bound optional)."""
    if start is not None:
        df = df[df.index >= pd.Timestamp(start)]
    if end is not None:
        df = df[df.index <= pd.Timestamp(end)]
    return df


def _get_json(url: str, params: Mapping[str, Any], source: str, session: Any = None, timeout: float = 30) -> Any:
    """GET and decode JSON. Errors never include the URL, because the URL carries the API key."""
    try:
        r = (session or requests).get(url, params=dict(params), timeout=timeout)
    except requests.RequestException as e:
        raise DataError(f"{source}: request failed ({type(e).__name__})") from None
    if not getattr(r, "ok", True):
        raise DataError(f"{source}: HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise DataError(f"{source}: the response was not JSON") from None


# ---- Twelve Data --------------------------------------------------------------------------------------------
def load_twelvedata(symbol: str, start: DateLike = None, end: DateLike = None, interval: str = "1day",
                    api_key: str | None = None, session: Any = None, outputsize: int = 5000) -> pd.DataFrame:
    """Daily bars from Twelve Data's ``/time_series`` (newest first in the API, returned oldest first)."""
    params = {"symbol": symbol, "interval": interval, "outputsize": outputsize,
              "apikey": read_api_key(TWELVE_DATA_KEY_ENV, api_key)}
    js = _get_json(f"{TWELVE_DATA_URL}/time_series", params, "Twelve Data", session)
    if not isinstance(js, dict) or js.get("status") == "error" or not js.get("values"):
        msg = js.get("message", "no values returned") if isinstance(js, dict) else "unexpected response"
        raise DataError(f"Twelve Data: {msg}")
    df = pd.DataFrame(js["values"]).iloc[::-1].set_index("datetime")
    return slice_dates(normalize(df), start, end)


def fetch_twelvedata_indicator(symbol: str, indicator: str, interval: str = "1day", api_key: str | None = None,
                               session: Any = None, **params: Any) -> pd.DataFrame:
    """Optional: an indicator computed by Twelve Data, e.g. ``fetch_twelvedata_indicator("AAPL", "aroon",
    time_period=25)``. The library computes every indicator locally; this is only for cross-checking."""
    query = {"symbol": symbol, "interval": interval, "outputsize": 5000,
             "apikey": read_api_key(TWELVE_DATA_KEY_ENV, api_key), **params}
    js = _get_json(f"{TWELVE_DATA_URL}/{indicator}", query, "Twelve Data", session)
    if not isinstance(js, dict) or js.get("status") == "error" or not js.get("values"):
        msg = js.get("message", "no values returned") if isinstance(js, dict) else "unexpected response"
        raise DataError(f"Twelve Data: {msg}")
    df = pd.DataFrame(js["values"]).iloc[::-1].set_index("datetime")
    df.index = pd.to_datetime(df.index)
    return df.apply(pd.to_numeric, errors="coerce")


# ---- Alpha Vantage ------------------------------------------------------------------------------------------
def _alphavantage_block(js: Any, prefix: str) -> dict:
    if not isinstance(js, dict):
        raise DataError("Alpha Vantage: unexpected response")
    for k, v in js.items():
        if k.startswith(prefix) and isinstance(v, dict):
            return v
    msg = js.get("Error Message") or js.get("Note") or js.get("Information") or "no data returned"
    raise DataError(f"Alpha Vantage: {msg}")


def load_alphavantage(symbol: str, start: DateLike = None, end: DateLike = None, api_key: str | None = None,
                      session: Any = None, outputsize: str = "full") -> pd.DataFrame:
    """Daily bars from Alpha Vantage ``TIME_SERIES_DAILY``."""
    params = {"function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": outputsize,
              "apikey": read_api_key(ALPHA_VANTAGE_KEY_ENV, api_key)}
    block = _alphavantage_block(_get_json(ALPHA_VANTAGE_URL, params, "Alpha Vantage", session), "Time Series")
    df = pd.DataFrame.from_dict(block, orient="index")
    return slice_dates(normalize(df), start, end)


def fetch_alphavantage_indicator(symbol: str, function: str, interval: str = "daily", api_key: str | None = None,
                                 session: Any = None, **params: Any) -> pd.DataFrame:
    """Optional: an indicator computed by Alpha Vantage, e.g. ``fetch_alphavantage_indicator("AAPL", "STOCH",
    fastkperiod=14, slowdperiod=3)`` or ``("AAPL", "CCI", time_period=20, series_type="close")``."""
    query = {"function": function, "symbol": symbol, "interval": interval,
             "apikey": read_api_key(ALPHA_VANTAGE_KEY_ENV, api_key), **params}
    block = _alphavantage_block(_get_json(ALPHA_VANTAGE_URL, query, "Alpha Vantage", session), "Technical Analysis")
    df = pd.DataFrame.from_dict(block, orient="index").apply(pd.to_numeric, errors="coerce")
    df.index = pd.to_datetime(df.index)
    return df.sort_index()


# ---- yfinance (optional extra) and CSV ----------------------------------------------------------------------
def load_yfinance(symbol: str, start: DateLike = None, end: DateLike = None) -> pd.DataFrame:
    """Daily bars from Yahoo Finance via the optional ``yfinance`` package (split-adjusted, not dividend-adjusted,
    like Twelve Data's default). Install with ``pip install 'algo_strategies[yfinance]'``."""
    try:
        import yfinance as yf
    except ImportError:
        raise DataError("yfinance is not installed: pip install 'algo_strategies[yfinance]'") from None
    stop = None if end is None else (pd.Timestamp(end) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    first = None if start is None else pd.Timestamp(start).strftime("%Y-%m-%d")
    df = yf.Ticker(symbol).history(start=first or "1990-01-01", end=stop, interval="1d", auto_adjust=False)
    if df is None or df.empty:
        raise DataError(f"yfinance: no data for {symbol}")
    return slice_dates(normalize(df), start, end)


def load_csv(path: str | Path, start: DateLike = None, end: DateLike = None,
             date_column: str | None = None) -> pd.DataFrame:
    """Prices from a CSV file (or URL). The date column is ``date_column`` or the first of datetime/date/timestamp/time,
    else the first column."""
    try:
        raw = pd.read_csv(path)
    except (OSError, ValueError) as e:
        raise DataError(f"Could not read {path}: {e}") from None
    cols = {str(c).strip().lower(): c for c in raw.columns}
    col = date_column or next((cols[k] for k in ("datetime", "date", "timestamp", "time") if k in cols), raw.columns[0])
    raw[col] = pd.to_datetime(raw[col], utc=False)
    return slice_dates(normalize(raw.set_index(col)), start, end)


# ---- one entry point with a cache ---------------------------------------------------------------------------
def cache_dir() -> Path:
    """``$ALGO_STRATEGIES_CACHE`` or ``~/.cache/algo_strategies``."""
    return Path(os.environ.get(CACHE_ENV) or Path.home() / ".cache" / "algo_strategies")


def resolve_source(source: str = "auto") -> str:
    """``auto`` picks Twelve Data when its key is set, else yfinance when installed, else Alpha Vantage's key."""
    if source != "auto":
        if source not in SOURCES:
            raise DataError(f"Unknown source {source!r}; use one of {', '.join(SOURCES)}")
        return source
    if os.environ.get(TWELVE_DATA_KEY_ENV):
        return "twelvedata"
    try:
        import yfinance  # noqa: F401
        return "yfinance"
    except ImportError:
        pass
    if os.environ.get(ALPHA_VANTAGE_KEY_ENV):
        return "alphavantage"
    raise DataError(f"No data source: set {TWELVE_DATA_KEY_ENV}, install the yfinance extra, or pass a CSV file.")


def get_prices(symbol: str, start: DateLike = None, end: DateLike = None, source: str = "auto",
               path: str | Path | None = None, cache: bool = True, refresh: bool = False,
               max_age_hours: float = 12.0) -> pd.DataFrame:
    """Daily prices for ``symbol`` between ``start`` and ``end`` from ``source``.

    Downloads are cached as CSV under :func:`cache_dir` and reused for ``max_age_hours`` as long as they reach back to
    ``start``. ``source="csv"`` reads ``path`` (or ``symbol`` as a path) and is never cached.
    """
    src = "csv" if path is not None and source == "auto" else resolve_source(source)
    if src == "csv":
        return load_csv(path or symbol, start, end)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
    file = cache_dir() / f"{src}_{safe}_1day.csv"
    if cache and not refresh and file.exists() and (time.time() - file.stat().st_mtime) < max_age_hours * 3600:
        cached = load_csv(file)
        if not cached.empty and (start is None or cached.index[0] <= pd.Timestamp(start) + pd.Timedelta(days=7)):
            return slice_dates(cached, start, end)
    if src == "twelvedata":
        df = load_twelvedata(symbol)
    elif src == "alphavantage":
        df = load_alphavantage(symbol)
    else:
        df = load_yfinance(symbol, start=start)
    if cache:
        file.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(file)
    return slice_dates(df, start, end)
