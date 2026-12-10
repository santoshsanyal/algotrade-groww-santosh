"""Normalise Groww option-chain responses and compute chain analytics."""
from __future__ import annotations

import pandas as pd

GREEKS = ["delta", "gamma", "theta", "vega", "rho", "iv"]


def chain_to_frame(resp: dict) -> tuple[float | None, pd.DataFrame]:
    """Groww get_option_chain -> (underlying_ltp, DataFrame one row per strike & side)."""
    ltp = resp.get("underlying_ltp")
    rows = []
    for strike, sides in (resp.get("strikes") or {}).items():
        for side in ("CE", "PE"):
            d = (sides or {}).get(side)
            if not d:
                continue
            g = d.get("greeks") or {}
            rows.append(
                {
                    "strike": float(strike),
                    "side": side,
                    "trading_symbol": d.get("trading_symbol"),
                    "ltp": d.get("ltp"),
                    "oi": d.get("open_interest"),
                    "volume": d.get("volume"),
                    **{k: g.get(k) for k in GREEKS},
                }
            )
    df = pd.DataFrame(rows, columns=["strike", "side", "trading_symbol", "ltp", "oi", "volume", *GREEKS])
    return ltp, df.sort_values(["strike", "side"]).reset_index(drop=True)


def atm_strike(df: pd.DataFrame, spot: float) -> float | None:
    if df.empty or spot is None:
        return None
    strikes = df["strike"].unique()
    return float(min(strikes, key=lambda s: abs(s - spot)))


def window(df: pd.DataFrame, spot: float, n: int) -> pd.DataFrame:
    """Keep n strikes either side of ATM."""
    if df.empty:
        return df
    strikes = sorted(df["strike"].unique())
    atm = atm_strike(df, spot)
    i = strikes.index(atm)
    keep = set(strikes[max(0, i - n): i + n + 1])
    return df[df["strike"].isin(keep)].reset_index(drop=True)


def pcr(df: pd.DataFrame) -> float | None:
    ce = df.loc[df["side"] == "CE", "oi"].fillna(0).sum()
    pe = df.loc[df["side"] == "PE", "oi"].fillna(0).sum()
    return float(pe / ce) if ce else None


def max_pain(df: pd.DataFrame) -> float | None:
    """Strike at which option writers' total payout at expiry is smallest."""
    if df.empty:
        return None
    ce = df[df["side"] == "CE"].set_index("strike")["oi"].fillna(0)
    pe = df[df["side"] == "PE"].set_index("strike")["oi"].fillna(0)
    strikes = sorted(df["strike"].unique())
    best, best_pay = None, None
    for s in strikes:
        pay = sum(max(0.0, s - k) * oi for k, oi in ce.items()) + sum(max(0.0, k - s) * oi for k, oi in pe.items())
        if best_pay is None or pay < best_pay:
            best, best_pay = s, pay
    return float(best)


def oi_walls(df: pd.DataFrame) -> dict:
    """Highest call OI (resistance) and put OI (support) strikes."""
    ce = df[df["side"] == "CE"]
    pe = df[df["side"] == "PE"]
    return {
        "resistance": float(ce.loc[ce["oi"].idxmax(), "strike"]) if not ce.empty and ce["oi"].notna().any() else None,
        "support": float(pe.loc[pe["oi"].idxmax(), "strike"]) if not pe.empty and pe["oi"].notna().any() else None,
    }


def summary(df: pd.DataFrame, spot: float) -> dict:
    return {"spot": spot, "atm": atm_strike(df, spot), "pcr": pcr(df), "max_pain": max_pain(df), **oi_walls(df)}
