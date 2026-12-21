"""F&O universe from Groww's instruments file (columns per Groww docs:
exchange, exchange_token, trading_symbol, groww_symbol, instrument_type, segment,
underlying_symbol, underlying_exchange_token, lot_size, expiry_date, strike_price, ...).

download(groww) fetches that file with a time limit. The Groww SDK's own get_all_instruments() waits on the
download for ever: one stalled connection kept the collector at "Downloading Groww's instrument list ..." for
an hour after the close, so the next day's plan wasn't built."""
from __future__ import annotations

import io
import logging
import threading
import time
from datetime import date

import pandas as pd

log = logging.getLogger("algotrade.instruments")

CONNECT_S, READ_S, TOTAL_S = 15, 60, 180   # seconds: to connect, between two pieces of data, for the whole file
TRIES = 3

INDEX_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}


def tok(x) -> str:
    """Exchange tokens as clean strings ('2885', not '2885.0' when pandas read the column as float)."""
    if x is None or (isinstance(x, float) and x != x):
        return ""
    t = str(x).strip()
    return t[:-2] if t.endswith(".0") and t[:-2].isdigit() else t


def options_frame(instruments: pd.DataFrame, exchange: str = "NSE") -> pd.DataFrame:
    df = instruments[
        (instruments["exchange"] == exchange)
        & (instruments["segment"] == "FNO")
        & (instruments["instrument_type"].isin(["CE", "PE"]))
    ].copy()
    df["strike_price"] = pd.to_numeric(df["strike_price"], errors="coerce")
    df["lot_size"] = pd.to_numeric(df["lot_size"], errors="coerce").astype("Int64")
    df["expiry_date"] = pd.to_datetime(df["expiry_date"], errors="coerce").dt.date
    return df.dropna(subset=["strike_price", "expiry_date"])


def _exchanges(cfg: dict) -> list[str]:
    """NSE always; BSE (SENSEX, BANKEX options) only when switched on in Settings."""
    u = cfg["universe"]
    ex = [u.get("exchange", "NSE")]
    if u.get("include_bse_indices") and "BSE" not in ex:
        ex.append("BSE")
    return ex


def _today() -> date:
    from .timeutil import now_ist

    return now_ist().date()


def fno_universe(instruments: pd.DataFrame, cfg: dict, today: date | None = None) -> pd.DataFrame:
    """One row per underlying that has options, across the configured exchanges (NSE, plus BSE indices
    SENSEX / BANKEX when switched on): nearest option expiry on or after `today` (and the one after it), lot size,
    underlying token and groww_symbol, and the nearest futures contract (for futures analysis)."""
    today = today or _today()
    u = cfg["universe"]
    rows = []
    for ex in _exchanges(cfg):
        opts = options_frame(instruments, ex)
        opts = opts[opts["expiry_date"] >= today]
        if ex != "NSE" and u.get("bse_indices_only", True):
            opts = opts[opts["underlying_symbol"].isin(INDEX_NAMES)]
        if not u.get("include_all_fno_stocks", True):
            opts = opts[opts["underlying_symbol"].isin(list(u.get("indices") or []) + ["SENSEX", "BANKEX"])]
        cash = instruments[(instruments["exchange"] == ex) & (instruments["segment"] == "CASH")]
        tok2gs = (dict(zip(cash["exchange_token"].map(tok), cash["groww_symbol"]))
                  if {"groww_symbol", "exchange_token"} <= set(cash.columns) else {})
        futs = instruments[(instruments["exchange"] == ex) & (instruments["segment"] == "FNO") &
                           (instruments["instrument_type"] == "FUT")].copy()
        if not futs.empty:
            futs["expiry_date"] = pd.to_datetime(futs["expiry_date"], errors="coerce").dt.date
            futs = futs[futs["expiry_date"] >= today]
        seen = {r["underlying"] for r in rows}
        for sym, g in opts.groupby("underlying_symbol"):
            if sym in seen:
                continue
            exps = sorted(g["expiry_date"].unique())
            exp = exps[0]
            near = g[g["expiry_date"] == exp]
            utok = tok(near["underlying_exchange_token"].iloc[0])
            f = futs[futs["underlying_symbol"] == sym].sort_values("expiry_date") if not futs.empty else futs
            rows.append({
                "underlying": sym, "exchange": ex,
                "is_index": sym in INDEX_NAMES,
                "nearest_expiry": exp,
                "next_expiry": exps[1] if len(exps) > 1 else None,
                "lot_size": int(near["lot_size"].dropna().iloc[0]) if near["lot_size"].notna().any() else None,
                "underlying_exchange_token": utok,
                "groww_symbol": tok2gs.get(utok) or f"{ex}-{sym}",
                "n_strikes": near["strike_price"].nunique(),
                "fut_groww_symbol": f["groww_symbol"].iloc[0] if not f.empty and "groww_symbol" in f else None,
                "fut_trading_symbol": f["trading_symbol"].iloc[0] if not f.empty else None,
                "fut2_groww_symbol": f["groww_symbol"].iloc[1] if len(f) > 1 and "groww_symbol" in f else None,
            })
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    return out.sort_values(["is_index", "underlying"], ascending=[False, True]).reset_index(drop=True)


def expiries_for(instruments: pd.DataFrame, underlying: str, exchange: str = "NSE", today: date | None = None) -> list[date]:
    today = today or _today()
    o = options_frame(instruments, exchange)
    return sorted(e for e in o[o["underlying_symbol"] == underlying]["expiry_date"].unique() if e >= today)


# ---- downloading the file, never waiting for ever -------------------------------------------------------------
class InstrumentListTimeout(RuntimeError):
    pass


def _fetch_csv(url: str, total_s: float) -> pd.DataFrame:
    """The instrument CSV from `url`, read the way the Groww SDK reads it (every column as text)."""
    import requests  # comes with the Groww SDK

    start = time.monotonic()
    buf = io.BytesIO()
    with requests.get(url, timeout=(CONNECT_S, READ_S), stream=True) as r:
        r.raise_for_status()
        for chunk in r.iter_content(chunk_size=1 << 16):
            buf.write(chunk)
            if time.monotonic() - start > total_s:
                raise InstrumentListTimeout(f"the download took over {total_s:.0f} s")
    return pd.read_csv(io.BytesIO(buf.getvalue()), dtype="str")


def _within(fn, seconds: float):
    """fn() in a helper thread, giving up after `seconds` (a call that hangs is left behind in that thread)."""
    out: dict = {}

    def run():
        try:
            out["value"] = fn()
        except Exception as e:  # noqa: BLE001  (handed back to the caller)
            out["error"] = e

    t = threading.Thread(target=run, name="instrument-list", daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise InstrumentListTimeout(f"no answer in {seconds:.0f} s")
    if "error" in out:
        raise out["error"]
    return out["value"]


def download(groww, tries: int = TRIES, total_s: float = TOTAL_S, pause_s: float = 5.0) -> pd.DataFrame:
    """Groww's instrument list, like groww.get_all_instruments(), but each try has a time limit and it gives up
    with an error after `tries` tries instead of hanging. With the Groww SDK it downloads the SDK's own file and
    hands it to the client, so the SDK doesn't download it again for its other calls."""
    url = getattr(type(groww), "INSTRUMENT_CSV_URL", None)
    sdk = isinstance(url, str) and hasattr(groww, "instruments")
    if sdk and getattr(groww, "instruments", None) is not None:
        return groww.instruments
    last: Exception | None = None
    for i in range(1, max(1, tries) + 1):
        try:
            if sdk:
                df = _fetch_csv(url, total_s)
                groww.instruments = df
                return df
            return _within(groww.get_all_instruments, total_s)
        except Exception as e:  # noqa: BLE001  (network trouble of any kind: try again)
            last = e
            log.warning("Groww's instrument list: try %d of %d failed (%s: %s).", i, tries, type(e).__name__, e)
            if i < tries:
                time.sleep(pause_s * i)
    raise RuntimeError(f"Groww's instrument list could not be downloaded in {tries} tries ({type(last).__name__}: "
                       f"{last}). Groww's server may be slow; it is tried again shortly.") from last
