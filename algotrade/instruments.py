"""F&O universe from Groww's instruments file (columns per Groww docs:
exchange, exchange_token, trading_symbol, groww_symbol, instrument_type, segment,
underlying_symbol, underlying_exchange_token, lot_size, expiry_date, strike_price, ...)."""
from __future__ import annotations

from datetime import date

import pandas as pd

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
