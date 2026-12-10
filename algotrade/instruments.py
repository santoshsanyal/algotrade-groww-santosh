"""F&O universe from Groww's instruments file (columns per Groww docs:
exchange, exchange_token, trading_symbol, groww_symbol, instrument_type, segment,
underlying_symbol, underlying_exchange_token, lot_size, expiry_date, strike_price, ...)."""
from __future__ import annotations

from datetime import date

import pandas as pd

INDEX_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}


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


def fno_universe(instruments: pd.DataFrame, cfg: dict, today: date | None = None) -> pd.DataFrame:
    """One row per underlying that has options: nearest expiry, lot size, underlying token."""
    today = today or date.today()
    u = cfg["universe"]
    opts = options_frame(instruments, u["exchange"])
    opts = opts[opts["expiry_date"] >= today]
    if not u.get("include_all_fno_stocks", True):
        opts = opts[opts["underlying_symbol"].isin(u["indices"])]
    rows = []
    for sym, g in opts.groupby("underlying_symbol"):
        exp = g["expiry_date"].min()
        near = g[g["expiry_date"] == exp]
        rows.append(
            {
                "underlying": sym,
                "is_index": sym in INDEX_NAMES,
                "nearest_expiry": exp,
                "lot_size": int(near["lot_size"].dropna().iloc[0]) if near["lot_size"].notna().any() else None,
                "underlying_exchange_token": near["underlying_exchange_token"].iloc[0],
                "n_strikes": near["strike_price"].nunique(),
            }
        )
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    # groww_symbol of the underlying itself (needed for historical candles), from the CASH row with its token
    cash = instruments[(instruments["exchange"] == u["exchange"]) & (instruments["segment"] == "CASH")]
    if "groww_symbol" in cash.columns and "exchange_token" in cash.columns:
        tok2gs = dict(zip(cash["exchange_token"].astype(str), cash["groww_symbol"]))
        out["groww_symbol"] = [tok2gs.get(str(t)) or f"{u['exchange']}-{s}"
                               for t, s in zip(out["underlying_exchange_token"], out["underlying"])]
    else:
        out["groww_symbol"] = u["exchange"] + "-" + out["underlying"]
    return out.sort_values(["is_index", "underlying"], ascending=[False, True]).reset_index(drop=True)


def expiries_for(instruments: pd.DataFrame, underlying: str, exchange: str = "NSE", today: date | None = None) -> list[date]:
    today = today or date.today()
    o = options_frame(instruments, exchange)
    return sorted(e for e in o[o["underlying_symbol"] == underlying]["expiry_date"].unique() if e >= today)
