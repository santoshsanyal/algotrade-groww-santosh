"""Next-day plan (after market hours). Guidance only; nothing here places orders.

For every NSE stock and every NSE index / stock with options (plus, when switched on in Settings, ETFs, SME
stocks, SENSEX / BANKEX and MCX commodities) it runs the full analysis in analysis.py (multi-timeframe trend, ADX,
momentum, relative strength vs NIFTY, volatility squeeze, accumulation/distribution, support/resistance,
candlestick patterns) and builds:

- F&O setups: BUY CE above / BUY PE below levels, plus today's OI/PCR behaviour, ATM IV and
  IV percentile, one-lot cost, and a defined-risk spread when a single option is too costly.
- Share setups: buy-above (or intraday sell-below) levels with stop, target and quantity sized
  to your capital and risk per trade. No stock is left out for being illiquid or cheap: those are flagged.
- Track record: how these setups did on past data (backtest_daily.py).

Run:  python -m algotrade.prep        (the collector also builds it automatically after 15:35 IST)
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta
from time import monotonic

import pandas as pd

from .analysis import analyse, grade_for

log = logging.getLogger("algotrade.prep")
INDEX_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}
MAINBOARD_SERIES = {"EQ", "BE", "BZ"}     # BE / BZ = trade-for-trade (delivery only)
SME_SERIES = {"SM", "ST"}                 # NSE Emerge
T2T_SERIES = {"BE", "BZ"}
MIN_HISTORY = 60                          # trading days analyse() needs
STALE_DAYS = 7                            # no candle for this long = suspended / delisted


def plan_date_for(now: datetime, cfg: dict | None = None) -> date:
    """Trading day the plan is for: today if before the open on a trading day, else the next trading day
    (weekends and NSE holidays skipped)."""
    from .timeutil import is_trading_day, next_trading_day

    d = now.date()
    if is_trading_day(d, cfg) and now.time() < time(9, 15):
        return d
    return next_trading_day(d, cfg)


# ---- universes ----------------------------------------------------------------
def _col(df: pd.DataFrame, name: str, default="") -> pd.Series:
    return df[name] if name in df.columns else pd.Series([default] * len(df), index=df.index)


def share_universe(instruments: pd.DataFrame, exchange: str = "NSE", include_etfs: bool = True,
                   include_sme: bool = False) -> pd.DataFrame:
    """Every stock on the exchange from Groww's instrument list: equity series EQ, BE and BZ (plus SME series
    when asked), never indices. ETFs are marked (and dropped unless include_etfs). Falls back to instrument_type
    EQ, then to every cash instrument, if the file's series column looks different from what we expect."""
    df = instruments[(instruments["exchange"] == exchange) & (instruments["segment"] == "CASH")].copy()
    if df.empty:
        return pd.DataFrame(columns=["symbol", "groww_symbol", "exchange_token", "is_etf", "series", "lot_size", "name"])
    full = df
    series = _col(df, "series").astype(str).str.strip().str.upper()
    itype = _col(df, "instrument_type").astype(str).str.strip().str.upper()
    keep_series = MAINBOARD_SERIES | (SME_SERIES if include_sme else set())
    if series.isin(MAINBOARD_SERIES).any():
        df = df[series.isin(keep_series)]
    elif (itype == "EQ").any():
        df = df[itype == "EQ"]
    if df.empty:   # unknown format: fall back to every cash instrument
        df = full
    sym = df["trading_symbol"].astype(str).str.strip()
    is_index = sym.isin(INDEX_NAMES) | sym.str.replace(" ", "").str.upper().isin({"INDIAVIX"}) | \
        _col(df, "instrument_type").astype(str).str.upper().isin({"IDX", "INDEX"})
    df = df[~is_index]
    names = _col(df, "name").astype(str)
    df = df.assign(symbol=df["trading_symbol"].astype(str).str.strip(),
                   is_etf=[is_etf(s_, nm) for s_, nm in zip(df["trading_symbol"].astype(str), names)],
                   series=_col(df, "series").astype(str).str.strip().str.upper().replace({"NONE": "", "NAN": ""}),
                   lot_size=pd.to_numeric(_col(df, "lot_size", 1), errors="coerce").fillna(1).clip(lower=1).astype(int),
                   name=names)
    if not include_etfs:
        df = df[~df["is_etf"]]
    return df[["symbol", "groww_symbol", "exchange_token", "is_etf", "series", "lot_size", "name"]] \
        .drop_duplicates("symbol").reset_index(drop=True)


ETF_SUFFIXES = ("BEES", "ETF", "IETF", "BETA")


def is_etf(symbol: str, name: str = "") -> bool:
    """Exchange-traded funds look like shares but track an index or commodity (e.g. NIFTYBEES, GOLDBEES)."""
    s, n = symbol.upper(), (name or "").upper()
    if "ETF" in s or s.endswith(ETF_SUFFIXES) or s.startswith(("MON100", "MAFANG", "MASPTOP", "HNGSNGBEES")):
        return True
    return ("ETF" in n) or ("EXCHANGE TRADED" in n) or (" BEES" in n)


# ---- sizing / F&O helpers -------------------------------------------------------
def share_qty(entry: float, stop: float, cfg: dict, lot: int = 1) -> int:
    """Shares so that hitting the stop-loss costs about your per-trade risk (at least one lot). No capital cap.
    SME stocks trade in lots, so the quantity is a whole number of lots."""
    try:
        entry, stop = float(entry), float(stop)
        lot = int(lot) if lot is not None and lot == lot and float(lot) >= 1 else 1
    except (TypeError, ValueError, OverflowError):
        return 0
    risk = abs(entry - stop)
    if not (risk > 0 and entry > 0) or math.isinf(risk):
        return 0
    budget = cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100
    return max(lot, int(budget // (risk * lot)) * lot)


def share_sizing(entry: float, stop: float, cfg: dict, lot: int = 1) -> dict:
    """Quantity and rupee figures for one share idea under the given risk settings."""
    qty = share_qty(entry, stop, cfg, lot)
    try:
        return {"qty": qty, "capital_used": round(qty * float(entry)), "risk_rupees": round(qty * abs(float(entry) - float(stop)))}
    except (TypeError, ValueError):
        return {"qty": 0, "capital_used": 0, "risk_rupees": 0}


def resize_plan(fno: pd.DataFrame, shares: pd.DataFrame, cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Re-apply the *current* risk settings to a saved plan, so a settings change shows at once without a rebuild."""
    if not shares.empty and {"entry", "stop_loss"} <= set(shares.columns):
        lots = shares["lot"] if "lot" in shares.columns else pd.Series([1] * len(shares), index=shares.index)
        sized = pd.DataFrame([share_sizing(e, s_, cfg, lt) for e, s_, lt in zip(shares["entry"], shares["stop_loss"], lots)],
                             index=shares.index)
        shares = shares.assign(**{c: sized[c] for c in sized.columns})
        shares = shares.drop(columns=[c for c in ("fits_capital", "note") if c in shares.columns])
    if not fno.empty:
        fno = fno.drop(columns=[c for c in ("fits_capital",) if c in fno.columns])
    return fno, shares


def fno_context(chain_summary: pd.DataFrame, chain_rows: pd.DataFrame, iv_hist: pd.Series | None) -> dict:
    """Today's option-chain behaviour for one underlying (summary/rows of today only, oldest first)."""
    out: dict = {"pcr": None, "pcr_change": None, "oi_view": "no option data saved today", "atm_iv": None,
                 "iv_pct": None, "max_pain": None}
    if chain_summary.empty:
        return out
    first, last = chain_summary.iloc[0], chain_summary.iloc[-1]
    out["pcr"] = last["pcr"]
    out["max_pain"] = last["max_pain"]
    out["call_oi_wall"] = last.get("resistance")
    out["put_oi_wall"] = last.get("support")
    out["snapshots"] = int(chain_summary["ts"].nunique()) if "ts" in chain_summary else 1
    if pd.notna(first["pcr"]) and pd.notna(last["pcr"]):
        out["pcr_change"] = float(last["pcr"]) - float(first["pcr"])
    if not chain_rows.empty:
        ts0, ts1 = chain_rows["ts"].min(), chain_rows["ts"].max()
        a, b = chain_rows[chain_rows["ts"] == ts0], chain_rows[chain_rows["ts"] == ts1]
        ce = b.loc[b.side == "CE", "oi"].sum() - a.loc[a.side == "CE", "oi"].sum()
        pe = b.loc[b.side == "PE", "oi"].sum() - a.loc[a.side == "PE", "oi"].sum()
        price_up = (last["spot"] or 0) >= (first["spot"] or 0)
        out["ce_oi_change"], out["pe_oi_change"] = float(ce), float(pe)
        out["ce_oi_total"] = float(b.loc[b.side == "CE", "oi"].sum())
        out["pe_oi_total"] = float(b.loc[b.side == "PE", "oi"].sum())
        if ts0 == ts1:
            out["oi_view"] = ("end-of-day option data only (no intraday change: the collector wasn't running "
                              "during market hours)")
        elif pe > ce and pe > 0:
            out["oi_view"] = "put writers added more OI than call writers (support building, bullish)"
        elif ce > pe and ce > 0:
            out["oi_view"] = "call writers added more OI than put writers (resistance building, bearish)"
        elif ce < 0 and pe < 0:
            out["oi_view"] = "OI unwinding on both sides (" + ("short covering" if price_up else "long unwinding") + ")"
        else:
            out["oi_view"] = "no clear OI change"
        atm = last["atm"]
        iv = b[(b.strike == atm) & b["iv"].notna()]["iv"]
        if not iv.empty:
            out["atm_iv"] = float(iv.mean())
            if iv_hist is not None and len(iv_hist) >= 20:
                out["iv_pct"] = float((iv_hist <= out["atm_iv"]).mean() * 100)
    return out


def spread_idea(rows: pd.DataFrame, side: str, spot: float, atr: float, lot_size: int) -> dict | None:
    """Debit spread from the last chain snapshot: buy ATM, sell ~1 ATR away. Max loss = net debit."""
    s = rows[(rows.side == side) & rows["ltp"].notna()]
    if s.empty or not lot_size:
        return None
    strikes = sorted(s["strike"].unique())
    atm = min(strikes, key=lambda k: abs(k - spot))
    far_target = atm + atr if side == "CE" else atm - atr
    far = min(strikes, key=lambda k: abs(k - far_target))
    if far == atm:
        return None
    buy, sell = float(s[s.strike == atm]["ltp"].iloc[0]), float(s[s.strike == far]["ltp"].iloc[0])
    debit = buy - sell
    if debit <= 0:
        return None
    width = abs(far - atm)
    return {"text": f"Buy {atm:g} {side} / sell {far:g} {side}", "max_loss": round(debit * lot_size),
            "max_profit": round((width - debit) * lot_size)}


# ---- building the plan ---------------------------------------------------------
def build_fno_row(sym: str, a: dict, ctx: dict, lot: int | None, atm_prem: float | None,
                  spreads: dict, cfg: dict, fut: dict | None = None) -> dict:
    cost = atm_prem * lot if atm_prem and lot else None
    reasons = a["reasons"]
    score = a["score"]
    if ctx.get("oi_view", "").endswith("bullish)"):
        score += 5
        reasons += "\n+ " + ctx["oi_view"]
    elif ctx.get("oi_view", "").endswith("bearish)"):
        score -= 5
        reasons += "\n− " + ctx["oi_view"]
    fut = fut or {}
    if fut.get("buildup") in BUILDUP_SCORE:
        pts, why = BUILDUP_SCORE[fut["buildup"]]
        score += pts
        reasons += ("\n+ " if pts > 0 else "\n− ") + why + (f" (OI {fut['oi_change_pct']:+.1f}%)" if fut.get("oi_change_pct") is not None else "")
    if fut.get("basis_pct") is not None:
        reasons += f"\n• futures at {fut['basis_pct']:+.2f}% {'premium' if fut['basis_pct'] >= 0 else 'discount'} to spot"
    if ctx.get("iv_pct") is not None and ctx["iv_pct"] >= 80:
        reasons += f"\n• options are expensive today (IV in top {100 - ctx['iv_pct']:.0f}% of recent days): prefer a spread"
    side_pref = {"LONG": "CE", "SHORT": "PE"}.get(a["setup"])
    sp = spreads.get(side_pref) if side_pref else None
    bias = {"LONG": "Bullish: BUY CE", "SHORT": "Bearish: BUY PE", "BOTH": "Squeeze: CE or PE on breakout",
            "NONE": "No clear edge"}[a["setup"]]
    return {
        "underlying": sym, "grade": grade_for(score), "score": round(score, 1), "bias": bias, "close": a["close"],
        "buy_ce_above": a["long_entry"], "ce_exit_if_below": a["long_stop"], "ce_spot_target": a["long_target"],
        "buy_pe_below": a["short_entry"], "pe_exit_if_above": a["short_stop"], "pe_spot_target": a["short_target"],
        "support": a["support"], "resistance": a["resistance"], "trend": f"{a['trend_daily']} / wk {a['trend_weekly']}",
        "rsi": round(a["rsi"], 1), "pcr": ctx.get("pcr"), "pcr_change": ctx.get("pcr_change"),
        "max_pain": ctx.get("max_pain"), "oi_view": ctx.get("oi_view"), "atm_iv": ctx.get("atm_iv"),
        "call_oi_wall": ctx.get("call_oi_wall"), "put_oi_wall": ctx.get("put_oi_wall"),
        "call_oi": ctx.get("ce_oi_total"), "put_oi": ctx.get("pe_oi_total"),
        "call_oi_change": ctx.get("ce_oi_change"), "put_oi_change": ctx.get("pe_oi_change"),
        "iv_percentile": ctx.get("iv_pct"), "lot_size": lot, "est_lot_cost": round(cost) if cost else None,
        "futures_buildup": fut.get("buildup"), "futures_oi_change_%": fut.get("oi_change_pct"),
        "futures_premium_%": fut.get("basis_pct"),
        "spread": sp["text"] if sp else None, "spread_max_loss": sp["max_loss"] if sp else None,
        "spread_max_profit": sp["max_profit"] if sp else None,
        "patterns": a["patterns"], "reasons": reasons,
    }


def build_share_row(sym: str, a: dict, in_fno: bool, cfg: dict, etf: bool = False, series: str = "EQ",
                    lot: int = 1) -> dict:
    """Every analysed stock gets a row, whatever its price or liquidity. Setups below the threshold are marked
    'Watch' with their levels; illiquid, penny and trade-for-trade (delivery-only) stocks are flagged."""
    sc = cfg["shares"]
    series = (series or "EQ").upper()
    t2t = series in T2T_SERIES
    side = "LONG" if a["score"] >= 0 else "SHORT"
    if side == "LONG":
        entry, stop, target = a["long_entry"], a["long_stop"], a["long_target"]
        action = "BUY above"
    else:
        entry, stop, target = a["short_entry"], a["short_stop"], a["short_target"]
        action = "SELL below (intraday only)"
    reasons = a["reasons"]
    if a["setup"] == "NONE" or (t2t and side == "SHORT"):
        action = "Watch: " + action
    if t2t:
        reasons += ("\n• trade-for-trade stock (series " + series + "): delivery only, so you can't sell it the same day "
                    "and can't short it; the stop and target apply from the next session")
    turnover = a.get("turnover_cr")
    low_liq = turnover is not None and not (isinstance(turnover, float) and math.isnan(turnover)) and \
        turnover < sc["min_turnover_cr"]
    penny = bool(a["close"] < sc["min_price"])
    if low_liq:
        reasons += f"\n• thinly traded (about ₹{turnover:,.1f} cr a day): orders may fill at worse prices"
    if penny:
        reasons += f"\n• penny stock (under ₹{sc['min_price']:g}): moves are erratic and easy to manipulate"
    return {
        "symbol": sym, "grade": a["grade"], "score": a["score"], "action": action, "close": a["close"],
        "change_pct": round(a["change_pct"], 2) if a.get("change_pct") is not None else None,
        "entry": entry, "stop_loss": stop, "target": target, **share_sizing(entry, stop, cfg, lot),
        "capital_for_1_share": round(entry, 2),
        "risk_per_share": round(abs(entry - stop), 2),
        "trend": f"{a['trend_daily']} / wk {a['trend_weekly']}", "rsi": round(a["rsi"], 1),
        "rs_vs_nifty_20d": round(a["rs20"], 1) if a["rs20"] is not None else None,
        "turnover_cr": round(turnover, 1) if turnover is not None and turnover == turnover else None,
        "support": a["support"], "resistance": a["resistance"], "patterns": a["patterns"],
        "in_fno": "yes" if in_fno else "no", "type": "ETF" if etf else "Stock", "series": series, "lot": int(lot or 1),
        "low_liquidity": bool(low_liq), "penny": penny, "t2t": bool(t2t), "sme": series in SME_SERIES,
        "reasons": reasons,
    }


# ---- runner -------------------------------------------------------------------
def _status(state: str, message: str, done: int = 0, total: int = 0) -> None:
    """Write progress for the dashboard (data/prep_status.json)."""
    import json
    import os

    from .config import ROOT
    from .timeutil import now_ist

    path = ROOT / "data" / "prep_status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"state": state, "message": message, "done": done, "total": total,
                                "pid": os.getpid(), "updated": now_ist().isoformat()}))


STATUS_EVERY_S = 15   # a long phase refreshes the build's status this often: the dashboard calls a build whose
                      # status is 5 minutes old stopped, and the alert test pauses only for a build with a fresh one
LOG_EVERY_S = 60      # and logs how far it has got this often


class _Progress:
    """Keeps a long phase of the build visible while it runs: its status for the dashboard and the alert test,
    and a log line about once a minute. `bar` is what the dashboard's progress bar shows meanwhile (after the
    download it stays full, as it did before)."""

    def __init__(self, what: str, total: int, bar: tuple[int, int] = (0, 0)):
        self.what, self.total, self.bar = what, total, bar
        self.status_at = self.log_at = monotonic()

    def __call__(self, done: int) -> None:
        now = monotonic()
        if now - self.status_at >= STATUS_EVERY_S:
            _status("running", f"{self.what} ({done}/{self.total}) ...", *self.bar)
            self.status_at = now
        if now - self.log_at >= LOG_EVERY_S:
            log.info("%s: %d of %d done.", self.what, done, self.total)
            self.log_at = now


# ---- errors, retries ----------------------------------------------------------
PLAIN = {
    "rate_limit": "Groww said 'too many requests' (rate limit)",
    "timeout": "Groww took too long to answer (timeout)",
    "no_data": "Groww has no daily data for this symbol (new listing, suspended or renamed)",
    "bad_request": "Groww rejected the request for this symbol (symbol format not accepted)",
    "network": "network problem (connection dropped)",
    "other": "unexpected error",
}
RETRYABLE = {"rate_limit", "timeout", "network", "other"}
RETRY_BASE_SLEEP = 3.0   # seconds; doubled each retry (and x2 for rate limits)
RETRY_PAUSE = 30.0       # pause before the end-of-run retry pass


def classify_error(e: Exception) -> str:
    s = f"{type(e).__name__} {e}".lower()
    code = str(getattr(e, "code", "")).lower()
    if "429" in code or "ratelimit" in s or "rate limit" in s or "too many" in s:
        return "rate_limit"
    if "504" in code or "timeout" in s or "timed out" in s:
        return "timeout"
    if "404" in code or "ga004" in code or "not found" in s:
        return "no_data"
    if "400" in code or "ga001" in code or "bad request" in s:
        return "bad_request"
    if "connection" in s or "remote end closed" in s or "max retries" in s:
        return "network"
    return "other"


def with_retry(fn, tries: int = 4, base_sleep: float | None = None, sleep=None):
    """Call fn(); on rate-limit / timeout / network errors wait 3, 6, 12 s and try again."""
    import time as _t

    sleep = sleep or _t.sleep
    for attempt in range(tries):
        try:
            return fn()
        except Exception as e:
            kind = classify_error(e)
            from .access import is_forbidden

            if is_forbidden(e) or kind not in RETRYABLE or attempt == tries - 1:
                raise
            wait = (RETRY_BASE_SLEEP if base_sleep is None else base_sleep) * (2 ** attempt) * (2 if kind == "rate_limit" else 1)
            log.info("%s; waiting %.0f s and retrying ...", PLAIN[kind], wait)
            sleep(wait)


def fetch_fno_daily(groww, gsym: str, exchange: str, segment: str, now: datetime, limiter, days: int = 20) -> pd.DataFrame:
    """Recent daily candles (with open interest) for a futures contract. Not cached."""
    from .candles import historical_to_frame

    def call():
        limiter.acquire()
        kw = dict(exchange=exchange, segment=segment, groww_symbol=gsym,
                  start_time=(now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"),
                  end_time=now.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day")
        try:
            return groww.get_historical_candles(**kw, timeout=30)
        except TypeError:
            return groww.get_historical_candles(**kw)

    return historical_to_frame(with_retry(call, tries=2))


def fetch_chain_now(groww, store, sym: str, info: dict, now: datetime, limiter, state: dict, cfg: dict):
    """No option data saved today (collector not running in market hours): fetch the chain once now."""
    from .access import is_forbidden
    from .optionchain import chain_to_frame, summary, window

    try:
        limiter.acquire()
        exp = pd.Timestamp(info["nearest_expiry"]).date().isoformat()
        resp = groww.get_option_chain(exchange=info.get("exchange", "NSE"), underlying=sym, expiry_date=exp)
        spot, df = chain_to_frame(resp)
        df = window(df, spot, cfg["universe"]["strikes_around_atm"])
        summ = summary(df, spot)
        ts = now.isoformat()
        store.chain(ts, sym, exp, summ, df)
        state["fails"] = 0
        return (pd.DataFrame([{"ts": ts, "underlying": sym, "expiry": exp, **summ}]),
                df.assign(ts=ts, underlying=sym, expiry=exp))
    except Exception as e:
        state["fails"] += 1
        if is_forbidden(e) or state["fails"] >= 5:
            state["ok"] = False
            state["reason"] = ("your Groww plan doesn't include option chain data" if is_forbidden(e)
                               else PLAIN[classify_error(e)])
            log.warning("Option chain (OI) data unavailable: %s. OI, PCR and max pain will be blank.", state["reason"])
        return pd.DataFrame(), pd.DataFrame()


def futures_view(fut: pd.DataFrame, spot_close: float | None) -> dict:
    """OI buildup on the latest day and the futures premium/discount to spot."""
    out = {"fut_close": None, "basis_pct": None, "buildup": None, "oi_change_pct": None}
    f = fut.dropna(subset=["close"]).reset_index(drop=True) if not fut.empty else fut
    if f.empty:
        return out
    out["fut_close"] = float(f["close"].iloc[-1])
    if spot_close:
        out["basis_pct"] = round((out["fut_close"] / spot_close - 1) * 100, 2)
    if len(f) >= 2 and f["oi"].notna().sum() >= 2:
        oi = pd.to_numeric(f["oi"], errors="coerce").dropna()
        if len(oi) >= 2 and oi.iloc[-2] > 0:
            dp = f["close"].iloc[-1] - f["close"].iloc[-2]
            doi = (oi.iloc[-1] / oi.iloc[-2] - 1) * 100
            out["oi_change_pct"] = round(float(doi), 1)
            if dp > 0 and doi > 0:
                out["buildup"] = "Long buildup"
            elif dp < 0 and doi > 0:
                out["buildup"] = "Short buildup"
            elif dp > 0 and doi < 0:
                out["buildup"] = "Short covering"
            elif dp < 0 and doi < 0:
                out["buildup"] = "Long unwinding"
    return out


BUILDUP_SCORE = {"Long buildup": (5, "futures: long buildup (price up, open interest up): fresh buying"),
                 "Short covering": (3, "futures: short covering (price up, open interest down)"),
                 "Short buildup": (-5, "futures: short buildup (price down, open interest up): fresh selling"),
                 "Long unwinding": (-3, "futures: long unwinding (price down, open interest down)")}


def commodity_universe(instruments: pd.DataFrame, today: date) -> pd.DataFrame:
    """Nearest MCX futures contract per commodity (crude oil, gold, silver, natural gas, metals, minis...)."""
    m = instruments[(instruments["exchange"] == "MCX") & (instruments["instrument_type"] == "FUT")].copy()
    if m.empty:
        return pd.DataFrame()
    m["expiry_date"] = pd.to_datetime(m["expiry_date"], errors="coerce").dt.date
    m = m[m["expiry_date"] >= today].sort_values("expiry_date")
    m = m.drop_duplicates("underlying_symbol")
    opt_names = set(instruments[(instruments["exchange"] == "MCX") &
                                instruments["instrument_type"].isin(["CE", "PE"])]["underlying_symbol"])
    return pd.DataFrame({"commodity": m["underlying_symbol"], "contract": m["trading_symbol"],
                         "groww_symbol": m.get("groww_symbol"), "segment": m["segment"].fillna("COMMODITY"),
                         "expiry": m["expiry_date"].astype(str),
                         "lot_size": pd.to_numeric(m["lot_size"], errors="coerce"),
                         "has_options": m["underlying_symbol"].isin(opt_names)}).reset_index(drop=True)


def build_commodities(groww, inst: pd.DataFrame, now: datetime, limiter, store=None,
                      bar: tuple[int, int] = (0, 0)) -> pd.DataFrame:
    """Nearest MCX futures per commodity, analysed like any other chart. Best effort: Groww's docs say
    MCX trading isn't available via the API yet; if its data is refused we say so and skip."""
    cu = commodity_universe(inst, now.date())
    if cu.empty:
        log.info("No MCX commodity contracts in Groww's instrument list; skipping commodities.")
        return pd.DataFrame()
    rows, fails = [], 0
    progress = _Progress("Analysing MCX commodities", len(cu), bar)
    for k, r in enumerate(cu.itertuples(index=False), 1):
        progress(k)
        try:
            df = fetch_fno_daily(groww, r.groww_symbol or f"MCX-{r.contract}", "MCX", r.segment or "COMMODITY",
                                 now, limiter, days=179)
            fails = 0
            if store is not None:   # kept for the dashboard's chart
                try:
                    store.save_daily("MCX:" + r.commodity, df)
                except Exception:
                    pass
        except Exception as e:
            fails += 1
            if fails >= 3 and not rows:
                log.warning("Groww didn't return MCX commodity data (%s). Commodities are skipped; Groww's API "
                            "currently lists MCX as not available.", PLAIN[classify_error(e)])
                return pd.DataFrame()
            continue
        try:
            a = analyse(df)
        except Exception as e:
            log.warning("%s: skipped in analysis (%s).", r.commodity, e)
            continue
        if not a:
            continue
        fv = futures_view(df, None)
        score, reasons = a["score"], a["reasons"]
        if fv.get("buildup") in BUILDUP_SCORE:
            pts, why = BUILDUP_SCORE[fv["buildup"]]
            score += pts
            reasons += ("\n+ " if pts > 0 else "\n− ") + why
        rows.append({
            "commodity": r.commodity, "contract": r.contract, "expiry": r.expiry, "lot_size": r.lot_size,
            "grade": grade_for(score), "score": round(score, 1),
            "bias": {"LONG": "Bullish", "SHORT": "Bearish", "BOTH": "Squeeze (either way)", "NONE": "No clear edge"}[a["setup"]],
            "close": a["close"], "buy_above": a["long_entry"], "buy_exit_below": a["long_stop"], "buy_target": a["long_target"],
            "sell_below": a["short_entry"], "sell_exit_above": a["short_stop"], "sell_target": a["short_target"],
            "trend": f"{a['trend_daily']} / wk {a['trend_weekly']}", "rsi": round(a["rsi"], 1),
            "oi_buildup": fv.get("buildup"), "has_options": "yes" if r.has_options else "no",
            "support": a["support"], "resistance": a["resistance"], "reasons": reasons,
        })
    log.info("Commodities analysed: %d of %d.", len(rows), len(cu))
    out = pd.DataFrame(rows)
    if not out.empty:
        out = out.reindex(out["score"].abs().sort_values(ascending=False).index).reset_index(drop=True)
    return out


def _skip_summary(skips: list[dict]) -> list[dict]:
    """Group skip reasons ('only 34 days of history' -> 'only N days of history') with counts and examples."""
    import re

    groups: dict = {}
    for s in skips:
        key = (s["stage"], re.sub(r"[\d.,]+", "N", s["reason"]))
        g = groups.setdefault(key, {"stage": s["stage"], "reason": key[1], "count": 0, "fno": 0, "examples": []})
        g["count"] += 1
        g["fno"] += int(bool(s["in_fno"]))
        if len(g["examples"]) < 6:
            g["examples"].append(s["symbol"])
    return sorted(groups.values(), key=lambda g: -g["count"])


def _other_build_running() -> int | None:
    """PID of another live plan build (fresh status from a different, alive process), else None."""
    import json
    import os

    from .backend import _alive
    from .config import ROOT
    from .timeutil import now_ist

    try:
        st = json.loads((ROOT / "data" / "prep_status.json").read_text())
        pid = int(st.get("pid") or 0)
        fresh = (now_ist() - datetime.fromisoformat(st["updated"])).total_seconds() < 300
    except Exception:
        return None
    if st.get("state") == "running" and fresh and pid and pid != os.getpid() and _alive(pid):
        return pid
    return None


DAILY_CACHE_VERSION = 2   # 2: download every history once more, now with real daily opens (see fetch_daily)
LEGACY_MAX_FAILS = 15     # stop asking the older endpoint after this many symbols in a row get nothing from it


def new_legacy_state() -> dict:
    """Per-build state of Groww's older daily-candle endpoint (see fetch_daily)."""
    return {"ok": True, "fails": 0, "used": 0, "fallback": 0, "reason": None}


def _legacy_daily(groww, limiter, tsym: str, exchange: str, start: datetime, end: datetime) -> pd.DataFrame:
    """Daily candles from Groww's older endpoint (get_historical_candle_data, interval 1440 min). Unlike
    get_historical_candles it still sends each day's real open. Its candles are stamped 00:00 IST, so the window
    starts at midnight to include its first day. One call covers up to 1080 days."""
    import warnings

    from .candles import historical_to_frame

    def call():
        limiter.acquire()
        kw = dict(trading_symbol=tsym, exchange=exchange, segment="CASH",
                  start_time=start.strftime("%Y-%m-%d 00:00:00"), end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
                  interval_in_minutes=1440)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                return groww.get_historical_candle_data(**kw, timeout=30)
            except TypeError:  # fakes / older SDKs without timeout
                return groww.get_historical_candle_data(**kw)

    return historical_to_frame(with_retry(call, tries=2))


def fetch_daily(groww, store, sym: str, gsym: str, now: datetime, limiter, deep: bool, exchange: str,
                cfg: dict | None = None, tsym: str | None = None, legacy: dict | None = None) -> pd.DataFrame:
    """Daily candles with a local cache: first time ~180 days (or ~360 if deep), then only recent days.
    A symbol already downloaded after the latest session's close is not downloaded again (so a second build
    the same evening is quick). A short or corrupt cache, or one saved in an older format (DAILY_CACHE_VERSION),
    is refetched in full.

    Source: Groww's get_historical_candles leaves the open blank on every past daily candle, so when `legacy` (a
    new_legacy_state() dict) and the cash trading symbol `tsym` are given, the older get_historical_candle_data is
    asked first: it sends real opens. If it fails or returns nothing, get_historical_candles is used and the opens
    are estimated (clean_ohlc). After LEGACY_MAX_FAILS symbols in a row without data the older endpoint is no longer
    asked during this build."""
    from .access import is_forbidden
    from .candles import historical_to_frame
    from .timeutil import is_market_open, last_settled_close

    last = store.last_daily_date(sym)
    if last and last > (now.date() + timedelta(days=1)).isoformat():   # dates in the future: corrupt cache
        store.delete_daily(sym)
        last = None
    short = bool(last) and (store.daily_count(sym) < (200 if deep else 100)        # interrupted first download
                            or store.daily_version(sym) < DAILY_CACHE_VERSION)    # saved before real opens
    if last and not short and cfg is not None and not is_market_open(cfg, now):
        fa = store.fetched_at(sym)
        if fa and fa >= last_settled_close(now, cfg).isoformat():
            return store.load_daily(sym)
    if short:
        last = None
    if last and (now.date() - date.fromisoformat(last)).days < 150:
        windows = [(datetime.fromisoformat(last).replace(tzinfo=now.tzinfo) - timedelta(days=3), now)]
    else:
        windows = [(now - timedelta(days=179), now)]
        if deep:
            windows.insert(0, (now - timedelta(days=358), now - timedelta(days=180)))

    got = False
    if legacy is not None and legacy["ok"] and tsym and hasattr(groww, "get_historical_candle_data"):
        try:
            df = _legacy_daily(groww, limiter, tsym, exchange, windows[0][0], now)
        except Exception as e:
            df = None
            legacy["reason"] = f"{type(e).__name__}: {str(e)[:120]}"
            if is_forbidden(e):
                legacy["fails"] = LEGACY_MAX_FAILS
        if df is not None and not df.empty:
            store.save_daily(sym, df)
            legacy["fails"], legacy["used"] = 0, legacy["used"] + 1
            got = True
        else:
            legacy["fails"] += 1
            if legacy["fails"] >= LEGACY_MAX_FAILS:
                legacy["ok"] = False
                log.info("Groww's older daily-candle endpoint isn't answering (%s); using the newer one, which "
                         "leaves opening prices blank (they are estimated from the previous close).",
                         legacy["reason"] or "no data")
    if not got:
        if legacy is not None:
            legacy["fallback"] += 1
        for start, end in windows:
            def call(start=start, end=end):
                limiter.acquire()
                kw = dict(exchange=exchange, segment="CASH", groww_symbol=gsym,
                          start_time=start.strftime("%Y-%m-%d %H:%M:%S"),
                          end_time=end.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day")
                try:
                    return groww.get_historical_candles(**kw, timeout=30)
                except TypeError:  # fakes / older SDKs without timeout
                    return groww.get_historical_candles(**kw)

            store.save_daily(sym, historical_to_frame(with_retry(call)))
    store.mark_fetched(sym, now.isoformat())
    if last is None:
        store.set_daily_version(sym, DAILY_CACHE_VERSION)
    return store.load_daily(sym)


def run_strategies(daily: dict, analysed: dict, fno_syms: set, cfg: dict, total: int = 0) -> dict:
    """The 23 classic strategies (algo-strategies/) on the plan's daily candles: tables saved with the plan.
    Never stops the plan: on any trouble the Strategies tab just shows nothing for this build."""
    from .strategy_scan import TABLES, pick_symbols, scan, settings

    empty = {name: pd.DataFrame() for name in TABLES}
    if not settings(cfg)["enabled"]:
        return empty
    syms = pick_symbols(analysed, fno_syms, cfg)
    _status("running", f"Running the 23 classic strategies on {len(syms)} symbols ...", total, total)
    try:
        return scan({s: daily[s] for s in syms if s in daily}, cfg)
    except Exception as e:
        log.warning("Classic strategies skipped for this plan (%s: %s).", type(e).__name__, e)
        return empty


def run(groww=None, store=None, cfg=None, limiter=None) -> date:
    from .access import PLAN_HELP, is_forbidden
    from .backtest_daily import backtest_symbol, summarise
    from .config import ROOT, load_config
    from .instruments import download as download_instruments
    from .instruments import fno_universe
    from .ratelimit import RateLimiter
    from .storage import Store
    from .timeutil import now_ist

    other = _other_build_running()
    if other:
        log.warning("A plan build is already running (process %s). Not starting a second one, "
                    "because two at once would exceed Groww's rate limit.", other)
        return plan_date_for(now_ist(), cfg)
    try:
        cfg = cfg or load_config()
        _status("running", "Logging in to Groww ...")
        if groww is None:
            from .auth import get_client

            groww = get_client()
        store = store or Store(ROOT / cfg["storage"]["sqlite_path"])
        rl = cfg["rate_limits"]
        limiter = limiter or RateLimiter(rl["live_data_per_sec"], rl["live_data_per_min"])
        ex = cfg["universe"]["exchange"]
        sc = cfg["shares"]
        now = now_ist()
        pdate = plan_date_for(now, cfg)

        _status("running", "Loading instrument lists ...")
        inst = download_instruments(groww)
        fno = fno_universe(inst, cfg, today=pdate)      # option contracts still trading on the plan date
        fno_syms = set(fno["underlying"]) if not fno.empty else set()
        shares = share_universe(inst, ex, include_etfs=bool(sc.get("include_etfs", False)),
                                include_sme=bool(sc.get("include_sme", False)))
        if sc["universe"] == "fno":
            shares = shares[shares["symbol"].isin(fno_syms)]
        if len(shares) > sc["max_symbols"]:
            log.warning("%d stocks in Groww's list; only the first %d are analysed (shares: max_symbols in "
                        "config.yaml).", len(shares), sc["max_symbols"])
            shares = shares.head(sc["max_symbols"])
        n_etf = int(shares["is_etf"].sum()) if not shares.empty else 0
        log.info("Universe: %d F&O underlyings (%d indices) and %d %s stocks%s. Every stock is analysed; illiquid "
                 "and penny stocks are flagged, not dropped.", len(fno), int(fno["is_index"].sum()) if not fno.empty else 0,
                 len(shares) - n_etf, ex, f" plus {n_etf} ETFs" if n_etf else "")
        info_sh = shares.set_index("symbol")[["is_etf", "series", "lot_size"]].to_dict("index") if not shares.empty else {}

        cash_inst = inst[inst["segment"] == "CASH"]
        gs2ts = (dict(zip(cash_inst["groww_symbol"].astype(str), cash_inst["trading_symbol"].astype(str).str.strip()))
                 if {"groww_symbol", "trading_symbol"} <= set(inst.columns) else {})
        targets = [(r.underlying, r.groww_symbol, True, getattr(r, "exchange", ex), gs2ts.get(str(r.groww_symbol), r.underlying))
                   for r in fno.itertuples(index=False)]
        targets += [(r.symbol, r.groww_symbol, False, ex, r.symbol) for r in shares.itertuples(index=False)
                    if r.symbol not in fno_syms]
        vix_row = inst[(inst["exchange"] == ex) & (inst["segment"] == "CASH") &
                       inst["trading_symbol"].astype(str).str.replace(" ", "").str.upper().isin(["INDIAVIX"])]
        vix_gsym = vix_row["groww_symbol"].iloc[0] if not vix_row.empty else f"{ex}-INDIAVIX"
        vix_tsym = str(vix_row["trading_symbol"].iloc[0]).strip() if not vix_row.empty else "INDIA VIX"
        legacy = new_legacy_state()   # Groww's older daily endpoint: it still sends real opening prices
        total = len(targets)
        if not total:
            raise RuntimeError("Groww's instrument list has no NSE stocks or F&O contracts. Try again in a few minutes.")
        log.info("Downloading daily candles for %d symbols (first run takes longer; later runs use the cache) ...", total)
        daily, failed = {}, {}   # failed: sym -> (kind, target)

        def get(t):
            sym, gsym, deep, tex, tsym = t
            try:
                daily[sym] = fetch_daily(groww, store, sym, gsym or f"{tex}-{sym}", now, limiter, deep, tex, cfg,
                                         tsym=tsym, legacy=legacy)
                failed.pop(sym, None)
            except Exception as e:
                if is_forbidden(e):
                    raise RuntimeError(PLAN_HELP) from e
                kind = classify_error(e)
                failed[sym] = (kind, t)
                cached = store.load_daily(sym)
                if not cached.empty:
                    daily[sym] = cached
                log.warning("%s: no fresh data. %s%s.", sym, PLAIN[kind],
                            " (using yesterday's cached data)" if not cached.empty else "")

        for i, t in enumerate(targets, 1):
            get(t)
            if i == 15 and not any(len(v) for v in daily.values()):
                first = next(iter(failed.values()), ("other", None))[0]
                raise RuntimeError("Groww returned no daily data for the first 15 symbols: " + PLAIN[first])
            if i % 25 == 0 or i == total:
                _status("running", f"Downloading daily data ({i}/{total}, {len(failed)} to retry)", i, total)
                log.info("Daily data %d/%d (%d not downloaded yet)", i, total, len(failed))

        try:  # India VIX is optional (used only for the market mood)
            vix = fetch_daily(groww, store, "INDIAVIX", vix_gsym, now, limiter, True, ex, cfg, tsym=vix_tsym, legacy=legacy)
        except Exception as e:
            vix = store.load_daily("INDIAVIX")
            log.info("India VIX data not available from Groww (%s); the market mood uses the other readings.",
                     PLAIN[classify_error(e)])

        retry = [v[1] for v in failed.values() if v[0] in RETRYABLE]
        if retry:
            log.info("Retrying %d symbols that failed for temporary reasons, after a 30 s pause ...", len(retry))
            _status("running", f"Retrying {len(retry)} symbols ...", total, total)
            import time as _t

            _t.sleep(RETRY_PAUSE)
            for t in retry:
                get(t)
        if failed:
            by_kind: dict = {}
            for sym, (kind, _) in failed.items():
                by_kind.setdefault(kind, []).append(sym)
            for kind, syms in by_kind.items():
                log.warning("%d symbols skipped: %s. Examples: %s", len(syms), PLAIN[kind], ", ".join(syms[:8]))
        errors = list(failed)
        if legacy["used"] or legacy["fallback"]:
            log.info("Daily candles: %d symbols downloaded with real opening prices, %d from Groww's newer endpoint "
                     "(opening prices estimated from the previous close)%s.", legacy["used"], legacy["fallback"],
                     f"; older endpoint: {legacy['reason']}" if legacy["fallback"] and legacy["reason"] else "")

        _status("running", "Analysing every symbol ...", total, total)
        bench = daily.get("NIFTY")
        today = now.date().isoformat()
        tomorrow = (now.date() + timedelta(days=1)).isoformat()
        cs = store.query("SELECT * FROM chain_summary WHERE ts >= ? AND ts < ? ORDER BY ts", (today, tomorrow))
        cr = store.query("SELECT * FROM chain_rows WHERE ts >= ? AND ts < ? AND "
                         "(ts IN (SELECT MIN(ts) FROM chain_rows WHERE ts >= ? AND ts < ? GROUP BY underlying) OR "
                         " ts IN (SELECT MAX(ts) FROM chain_rows WHERE ts >= ? AND ts < ? GROUP BY underlying))",
                         (today, tomorrow) * 3)
        ivh = store.query("SELECT * FROM iv_history")
        info = fno.set_index("underlying").to_dict("index")
        fno_rows, share_rows, analysed = [], [], {}
        skipped_analysis: list[str] = []
        counts = {"new_listing": 0, "stale": 0, "low_liquidity": 0, "penny": 0}
        fut_state = {"ok": True, "fails": 0}
        etf_syms = set(shares.loc[shares["is_etf"], "symbol"]) if "is_etf" in shares else set()
        ref_day = pd.Timestamp(bench["time"].iloc[-1]).date() if bench is not None and not bench.empty else now.date()
        chain_state = {"ok": True, "fails": 0, "reason": None}
        skips: list[dict] = []   # why a symbol is not in the plan (shown in the dashboard's diagnostics)

        def skip(sym, stage, reason):
            skips.append({"symbol": sym, "in_fno": sym in fno_syms, "stage": stage, "reason": reason})

        def _fno_row(sym, a):
            """F&O row for one underlying: price levels + option chain (OI) + futures."""
            s_cs, s_cr = cs[cs.underlying == sym], cr[cr.underlying == sym]
            want_exp = str(pd.Timestamp(info[sym]["nearest_expiry"]).date())
            if s_cs.empty and chain_state["ok"]:
                s_cs, s_cr = fetch_chain_now(groww, store, sym, info[sym], now, limiter, chain_state, cfg)
            hist = ivh[ivh.underlying == sym]["atm_iv"] if not ivh.empty else None
            ctx = fno_context(s_cs, s_cr, hist)
            if s_cs.empty:
                ctx["oi_view"] = "OI not available: " + (chain_state["reason"] or "Groww returned no option data")
            if ctx.get("atm_iv"):
                store.save_iv(sym, today, ctx["atm_iv"])
            last_rows = s_cr[s_cr["ts"] == s_cr["ts"].max()] if not s_cr.empty else s_cr
            last_cs = s_cs
            if not s_cs.empty and str(s_cs.iloc[-1].get("expiry") or want_exp) != want_exp and chain_state["ok"]:
                # today's snapshots are for an expiry that ends before the plan date: price on the next expiry
                n_cs, n_cr = fetch_chain_now(groww, store, sym, info[sym], now, limiter, chain_state, cfg)
                if not n_cr.empty:
                    last_rows, last_cs = n_cr, n_cs
            atm_prem, spreads = None, {}
            if not last_rows.empty and not last_cs.empty:
                atm = last_cs.iloc[-1]["atm"]
                ce = last_rows[(last_rows.side == "CE") & (last_rows.strike == atm)]["ltp"]
                atm_prem = float(ce.iloc[0]) if not ce.empty and pd.notna(ce.iloc[0]) else None
                lot = info[sym].get("lot_size")
                for side in ("CE", "PE"):
                    sp = spread_idea(last_rows, side, a["close"], a["atr"], lot)
                    if sp:
                        spreads[side] = sp
            fv = {}
            fgs = info[sym].get("fut_groww_symbol")
            if fgs and fut_state["ok"]:
                try:
                    fv = futures_view(fetch_fno_daily(groww, fgs, info[sym].get("exchange", ex), "FNO", now, limiter),
                                      a["close"])
                    fut_state["fails"] = 0
                except Exception as e:
                    fut_state["fails"] += 1
                    if is_forbidden(e) or fut_state["fails"] >= 5:
                        fut_state["ok"] = False
                        log.warning("Futures data unavailable from Groww (%s); skipping futures analysis.",
                                    PLAIN[classify_error(e)])
            return build_fno_row(sym, a, ctx, info[sym].get("lot_size"), atm_prem, spreads, cfg, fv)

        progress = _Progress("Analysing every symbol", len(daily), (total, total))
        for i, (sym, df) in enumerate(daily.items(), 1):
            progress(i)
            try:
                if df is None or df.empty:
                    skip(sym, "download", "Groww returned no daily candles")
                    continue
                last_day = pd.Timestamp(df["time"].iloc[-1]).date()
                if (ref_day - last_day).days > STALE_DAYS:
                    counts["stale"] += 1
                    skip(sym, "suspended", f"no trades since {last_day} (suspended, delisted or renamed)")
                    continue
                a = analyse(df, bench if sym != "NIFTY" else None)
                if not a:
                    counts["new_listing"] += 1
                    skip(sym, "history", f"only {len(df)} days of price history (needs {MIN_HISTORY}; "
                                         "usually a recent listing)")
                    continue
                analysed[sym] = a
                if sym in fno_syms:
                    try:
                        fno_rows.append(_fno_row(sym, a))
                    except Exception as e:   # OI / futures trouble: still list the idea with price levels only
                        skip(sym, "options data", f"{type(e).__name__}: {e}")
                        fno_rows.append(build_fno_row(sym, a, {"oi_view": f"OI not available ({type(e).__name__})"},
                                                      info[sym].get("lot_size"), None, {}, cfg, {}))
                if sym not in INDEX_NAMES:
                    meta = info_sh.get(sym, {})
                    row = build_share_row(sym, a, sym in fno_syms, cfg, bool(meta.get("is_etf", sym in etf_syms)),
                                          meta.get("series") or "EQ", meta.get("lot_size") or 1)
                    counts["low_liquidity"] += int(row["low_liquidity"])
                    counts["penny"] += int(row["penny"])
                    share_rows.append(row)
            except Exception as e:  # one bad symbol must never stop the whole plan
                skipped_analysis.append(sym)
                skip(sym, "analysis", f"{type(e).__name__}: {e}")
                log.warning("%s: skipped in analysis (%s: %s).", sym, type(e).__name__, e)
        if skipped_analysis:
            log.warning("%d symbols skipped during analysis because of bad or missing data: %s",
                        len(skipped_analysis), ", ".join(skipped_analysis[:10]))

        commodities = pd.DataFrame()
        if cfg["universe"].get("commodities", False):
            _status("running", "Analysing MCX commodities ...", total, total)
            commodities = build_commodities(groww, inst, now, limiter, store, bar=(total, total))

        from .mood import advice, market_mood, tilt

        # NIFTY PCR from the plan row (covers chains fetched on demand after hours, not just the live collector's)
        nifty_pcr = next((r.get("pcr") for r in fno_rows if r["underlying"] == "NIFTY"), None)
        mood = market_mood(daily.get("NIFTY"), vix if vix is not None and not vix.empty else None, nifty_pcr,
                           {k: v for k, v in analysed.items() if k not in INDEX_NAMES and k not in etf_syms})
        tl = tilt(mood["value"])
        log.info("Market mood: %s (%s).", mood["value"], mood["zone"])
        if tl:
            # scores are signed (+ bullish, − bearish): adding the tilt favours trades with the market's direction
            note = f"\n{'+' if tl > 0 else '−'} market mood is {mood['zone']} ({mood['value']:.0f}/100)"
            for r in fno_rows + share_rows:
                r["score"] = round(r["score"] + tl, 1)
                r["grade"] = grade_for(r["score"])   # keep the grade in step with the score shown
                r["reasons"] += note

        _status("running", "Measuring the setups' track record on past data ...", total, total)
        liquid = sorted((s for s in analysed if s not in INDEX_NAMES and s not in etf_syms),
                        key=lambda s: -(analysed[s].get("turnover_cr") or 0))[: cfg["shares"]["backtest_symbols"]]
        trades = []
        tested = [x for x in ("NIFTY", "BANKNIFTY") if x in daily] + liquid
        progress = _Progress("Measuring the setups' track record on past data", len(tested), (total, total))
        for k, s in enumerate(tested, 1):
            progress(k)
            try:
                for t in backtest_symbol(daily[s], bench if s != "NIFTY" else None, cfg["shares"]["backtest_days"]):
                    trades.append({**t, "symbol": s})
            except Exception as e:
                log.warning("%s: skipped in track record (%s: %s).", s, type(e).__name__, e)
        track = summarise(pd.DataFrame(trades))

        fno_df = pd.DataFrame(fno_rows)
        if not fno_df.empty:
            fno_df = fno_df.reindex(fno_df["score"].abs().sort_values(ascending=False).index).reset_index(drop=True)
        sh_df = pd.DataFrame(share_rows)
        if not sh_df.empty:
            sh_df = sh_df.reindex(sh_df["score"].abs().sort_values(ascending=False).index).reset_index(drop=True)
        for sym, (kind, _t) in failed.items():
            skip(sym, "download", PLAIN[kind])
        not_downloaded = [t[0] for t in targets if t[0] not in daily and t[0] not in failed]
        for sym in not_downloaded:
            skip(sym, "download", "no data returned")
        trades_df = pd.DataFrame(trades)
        extra = {"plan_commodities": commodities, "plan_skips": pd.DataFrame(skips),
                 "plan_trades": trades_df.dropna(subset=["r"]) if not trades_df.empty else trades_df}
        extra.update(run_strategies(daily, analysed, fno_syms, cfg, total))
        store.save_plan(pdate.isoformat(), now.isoformat(), fno_df, sh_df, track, extra=extra,
                        mood={"value": mood["value"], "zone": mood["zone"], "advice": advice(mood["value"]),
                              "components": mood["components"],
                              "stats": {"shares_in_list": int(len(shares)), "etfs_in_list": n_etf,
                                        "stocks_in_list": int(len(shares) - n_etf), "downloaded": int(len(daily)),
                                        "analysed": int(len(analysed)),
                                        "too_short_history": int(counts["new_listing"]), "stale": int(counts["stale"]),
                                        "low_liquidity": int(counts["low_liquidity"]), "penny": int(counts["penny"]),
                                        "share_rows": int(len(share_rows)),
                                        "share_setups": int(sum(not r["action"].startswith("Watch") for r in share_rows)),
                                        "failed_download": int(len(failed)),
                                        "fno_underlyings": int(len(fno)), "fno_rows": int(len(fno_df)),
                                        "universe": {"exchange": ex,
                                                     "include_etfs": bool(sc.get("include_etfs", False)),
                                                     "include_sme": bool(sc.get("include_sme", False)),
                                                     "include_bse_indices": bool(cfg["universe"].get("include_bse_indices", False)),
                                                     "commodities": bool(cfg["universe"].get("commodities", False))},
                                        "skips_by_reason": _skip_summary(skips)}})
        n_setups = int(sum(not r["action"].startswith("Watch") for r in share_rows))
        msg = (f"Plan for {pdate} ready: {len(fno_df)} F&O underlyings, {len(sh_df)} stocks rated "
               f"({n_setups} with a trade setup), track record from {len(trades)} past setups")
        if errors:
            msg += f" ({len(errors)} symbols had no data)"
        log.info(msg)
        _status("done", msg, total, total)
        return pdate
    except Exception as e:
        log.error("Plan build failed: %s", e)
        _status("failed", str(e))
        raise


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run()
    except Exception:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
