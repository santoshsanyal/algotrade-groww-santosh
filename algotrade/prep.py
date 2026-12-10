"""Next-day plan (after market hours). Guidance only; nothing here places orders.

Uses daily candles for every F&O underlying plus the day's saved option-chain data to build:
- Option setups: "if X breaks above <level> -> BUY CE; below <level> -> BUY PE", with OI/PCR context
  and whether one lot fits your capital.
- Equity (cash stock) ideas: long breakouts sized to your capital and risk per trade.

Run:  python -m algotrade.prep        (the collector also builds it automatically after 15:35 IST)
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from . import indicators as ind

log = logging.getLogger("algotrade.prep")


def plan_date_for(now: datetime) -> date:
    """Trading day the plan is for: today if before the open on a weekday, else the next weekday.
    (Exchange holidays are not handled.)"""
    d = now.date()
    if now.weekday() < 5 and now.time() < time(9, 15):
        return d
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def levels(daily: pd.DataFrame) -> dict | None:
    """Key levels and context from daily candles (oldest first, last row = latest session)."""
    df = daily.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if len(df) < 25:
        return None
    last, prev = df.iloc[-1], df.iloc[-2]
    h, l, c = float(last["high"]), float(last["low"]), float(last["close"])
    p = (h + l + c) / 3
    a = float(ind.atr(df, 14).iloc[-1])
    e20, e50 = float(ind.ema(df["close"], 20).iloc[-1]), float(ind.ema(df["close"], min(50, len(df))).iloc[-1])
    rng = (df["high"] - df["low"]).tail(7)
    vol = pd.to_numeric(df.get("volume"), errors="coerce") if "volume" in df else pd.Series([np.nan] * len(df))
    avgv = vol.tail(21).iloc[:-1].mean()
    trend = "UP" if c > e20 > e50 else "DOWN" if c < e20 < e50 else "SIDEWAYS"
    return {
        "close": c, "high": h, "low": l, "prev_close": float(prev["close"]),
        "change_pct": (c / float(prev["close"]) - 1) * 100,
        "pivot": p, "r1": 2 * p - l, "s1": 2 * p - h,
        "atr": a, "atr_pct": a / c * 100,
        "ema20": e20, "ema50": e50, "trend": trend,
        "rsi": float(ind.rsi(df["close"]).iloc[-1]),
        "nr7": bool(rng.iloc[-1] <= rng.min() + 1e-9),
        "inside_day": bool(h <= float(prev["high"]) and l >= float(prev["low"])),
        "hi20": float(df["high"].tail(20).max()), "lo20": float(df["low"].tail(20).min()),
        "vol_ratio": float(vol.iloc[-1] / avgv) if avgv and not math.isnan(avgv) and avgv > 0 else None,
    }


def option_setup(sym: str, lv: dict, oi: dict, lot_size: int | None, atm_premium: float | None, cfg: dict) -> dict:
    a = lv["atr"]
    buf = 0.1 * a
    up_t, dn_t = lv["high"] + buf, lv["low"] - buf
    squeeze = lv["nr7"] or lv["inside_day"]
    if lv["trend"] == "UP":
        bias = "CE (bullish)"
    elif lv["trend"] == "DOWN":
        bias = "PE (bearish)"
    else:
        bias = "Either way (range)" if squeeze else "No clear edge"
    score = (1.0 if lv["trend"] != "SIDEWAYS" else 0) + (0.8 if squeeze else 0) + min((lv.get("vol_ratio") or 1) - 1, 1) * 0.5
    notes = []
    if lv["nr7"]:
        notes.append("narrowest range in 7 days (breakout likely)")
    if lv["inside_day"]:
        notes.append("inside day")
    if oi.get("resistance") and oi["resistance"] > lv["close"]:
        notes.append(f"call OI wall {oi['resistance']:,.0f} may cap upside")
    if oi.get("support") and oi["support"] < lv["close"]:
        notes.append(f"put OI wall {oi['support']:,.0f} may hold downside")
    cost = atm_premium * lot_size if atm_premium and lot_size else None
    cap_limit = cfg["capital"] * cfg["risk"].get("max_premium_pct_of_capital", 80) / 100
    fits = None if cost is None else cost <= cap_limit
    return {
        "underlying": sym, "bias": bias, "score": round(score, 2), "close": lv["close"],
        "buy_ce_above": round(up_t, 2), "ce_invalid_below": round(up_t - 0.5 * a, 2), "ce_target_spot": round(up_t + a, 2),
        "buy_pe_below": round(dn_t, 2), "pe_invalid_above": round(dn_t + 0.5 * a, 2), "pe_target_spot": round(dn_t - a, 2),
        "pivot": round(lv["pivot"], 2), "pcr": oi.get("pcr"), "max_pain": oi.get("max_pain"),
        "lot_size": lot_size, "est_lot_cost": round(cost, 0) if cost else None,
        "fits_capital": "yes" if fits else ("no" if fits is False else "unknown"),
        "notes": "; ".join(notes),
    }


def equity_idea(sym: str, lv: dict, cfg: dict) -> dict | None:
    """Long-only cash-stock breakout idea, sized for capital and risk per trade. None if no setup."""
    if lv["trend"] != "UP" or not (45 <= lv["rsi"] <= 72):
        return None
    if not (lv["nr7"] or lv["inside_day"] or lv["close"] >= 0.98 * lv["hi20"]):
        return None
    a = lv["atr"]
    entry = lv["high"] + 0.1 * a
    stop = max(lv["low"], entry - a)
    risk_ps = entry - stop
    if risk_ps <= 0:
        return None
    capital = cfg["capital"]
    risk_budget = capital * cfg["risk"]["risk_per_trade_pct"] / 100
    qty = int(min(risk_budget // risk_ps, capital // entry))
    if qty < 1:
        return None
    why = []
    if lv["nr7"]:
        why.append("tight range (NR7)")
    if lv["inside_day"]:
        why.append("inside day")
    if lv["close"] >= 0.98 * lv["hi20"]:
        why.append("near 20-day high")
    if (lv.get("vol_ratio") or 0) > 1.3:
        why.append(f"volume {lv['vol_ratio']:.1f}x average")
    return {
        "symbol": sym, "close": lv["close"], "buy_above": round(entry, 2), "stop_loss": round(stop, 2),
        "target": round(entry + 2 * risk_ps, 2), "qty": qty, "capital_used": round(qty * entry, 0),
        "risk_rupees": round(qty * risk_ps, 0), "rsi": round(lv["rsi"], 1),
        "score": round((1 if lv["nr7"] else 0) + (1 if lv["inside_day"] else 0) + (lv.get("vol_ratio") or 1), 2),
        "why": ", ".join(why) + ". Uptrend (close > EMA20 > EMA50).",
    }


def build_plan(daily: dict[str, pd.DataFrame], universe: pd.DataFrame, chain_latest: pd.DataFrame,
               atm_prem: dict[str, float], cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    info = universe.set_index("underlying").to_dict("index")
    oi = chain_latest.set_index("underlying").to_dict("index") if not chain_latest.empty else {}
    opts, eq = [], []
    for sym, df in daily.items():
        lv = levels(df)
        if not lv:
            continue
        u = info.get(sym, {})
        opts.append(option_setup(sym, lv, oi.get(sym, {}), u.get("lot_size"), atm_prem.get(sym), cfg))
        if not u.get("is_index"):
            idea = equity_idea(sym, lv, cfg)
            if idea:
                eq.append(idea)
    o = pd.DataFrame(opts)
    if not o.empty:
        o = o.sort_values("score", ascending=False).reset_index(drop=True)
    e = pd.DataFrame(eq)
    if not e.empty:
        e = e.sort_values("score", ascending=False).reset_index(drop=True)
    return o, e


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


def run(groww=None, store=None, cfg=None, limiter=None) -> date:
    from .access import PLAN_HELP, is_forbidden
    from .candles import historical_to_frame
    from .config import ROOT, load_config
    from .instruments import fno_universe
    from .ratelimit import RateLimiter
    from .storage import Store
    from .timeutil import now_ist

    try:
        cfg = cfg or load_config()
        _status("running", "Logging in to Groww ...")
        if groww is None:
            from .auth import get_client

            groww = get_client()
        store = store or Store(ROOT / cfg["storage"]["sqlite_path"])
        rl = cfg["rate_limits"]
        limiter = limiter or RateLimiter(rl["live_data_per_sec"], rl["live_data_per_min"])
        now = now_ist()
        pdate = plan_date_for(now)
        _status("running", "Loading the F&O list ...")
        universe = fno_universe(groww.get_all_instruments(), cfg)
        total = len(universe)
        log.info("Building plan for %s: fetching daily candles for %d symbols", pdate, total)
        daily, errors = {}, []
        for i, r in enumerate(universe.itertuples(index=False), 1):
            limiter.acquire()
            try:
                resp = groww.get_historical_candles(
                    exchange=cfg["universe"]["exchange"], segment="CASH",
                    groww_symbol=getattr(r, "groww_symbol", None) or f"NSE-{r.underlying}",
                    start_time=(now - timedelta(days=150)).strftime("%Y-%m-%d %H:%M:%S"),
                    end_time=now.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day")
                daily[r.underlying] = historical_to_frame(resp)
            except Exception as e:
                if is_forbidden(e):
                    raise RuntimeError(PLAN_HELP) from e
                errors.append(f"{r.underlying}: {e}")
            if i == 15 and not daily:
                raise RuntimeError("Groww returned no daily data for the first 15 symbols. First error: "
                                   + (errors[0] if errors else "unknown"))
            if i % 10 == 0 or i == total:
                _status("running", f"Downloading daily data ({i}/{total})", i, total)
                log.info("Daily data %d/%d (failed %d)", i, total, len(errors))
        _status("running", "Calculating levels ...", total, total)
        chain_latest = store.query(
            "SELECT * FROM chain_summary WHERE rowid IN (SELECT MAX(rowid) FROM chain_summary GROUP BY underlying)")
        atm = store.query(
            """SELECT r.underlying, r.ltp FROM chain_rows r JOIN chain_summary s
               ON r.underlying=s.underlying AND r.ts=s.ts AND r.strike=s.atm
               WHERE r.side='CE' AND s.rowid IN (SELECT MAX(rowid) FROM chain_summary GROUP BY underlying)""")
        atm_prem = dict(zip(atm["underlying"], atm["ltp"])) if not atm.empty else {}
        o, e = build_plan(daily, universe, chain_latest, atm_prem, cfg)
        store.save_plan(pdate.isoformat(), now.isoformat(), o, e)
        msg = f"Plan for {pdate} ready: {len(o)} option setups, {len(e)} equity ideas"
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
