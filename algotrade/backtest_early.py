"""How often was the Early mover score right? Replays past days through the same scoring the live view uses.

For each past trading day and every F&O stock it rebuilds, at set times of the morning (9:20, 9:25, 9:30, 9:45,
10:00, 10:30, 11:00), exactly what the live scanner would have seen at that moment: the day's 5-minute candles so far, the
volume pace against the stock's previous 10 sessions, NIFTY's move, futures open interest (near + next month, from
15-minute futures candles), sector peers' moves and the daily chart before that day. Then it looks at what
happened after that moment: did the stock keep going until the 3:10 PM exit, how far did it run, and did it end
the day a big mover (5% or more)?

The report compares the flagged stocks with every stock that had moved at least 1% by then (so you can see what
the score adds over "it is already moving"), shows results by score band, how many of the days' big movers were
flagged and how early, the top picks of each morning, and how movers that were holding VWAP did against movers
that had lost it.

Run:  python -m algotrade.backtest_early [--days 60] [--stocks 0 (= all F&O stocks)] [--symbols A,B] [--reuse]
"""
from __future__ import annotations

import json
import logging
import math
import os
import sys
from datetime import date, datetime, timedelta
from datetime import time as dtime

import numpy as np
import pandas as pd

from . import early
from .backtest_alerts import _Api, last_complete_session, trading_days
from .candles import historical_to_frame
from .timeutil import IST, now_ist, prev_trading_day

log = logging.getLogger("algotrade.backtest_early")

STATUS_FILE = "early_test_status.json"
CACHE_FILE = "early_test_data.pkl.gz"
CHECKPOINTS = ("09:20", "09:25", "09:30", "09:45", "10:00", "10:30", "11:00")   # the live scan starts at 9:20
MAIN_CHECKPOINT = "09:45"
EXIT_AT = dtime(15, 10)
BIG_MOVE = 5.0                 # a "big mover" ends the day 5% or more away from yesterday's close
COST_PCT = 0.1                 # intraday shares round trip (brokerage, STT, exchange charges), % of value
WINDOW = {"5minute": 28, "15minute": 85, "1day": 175}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ---- status ------------------------------------------------------------------------------------------------
def _status(root, state: str, message: str, done: int = 0, total: int = 0) -> None:
    path = root / "data" / STATUS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"state": state, "message": message, "done": done, "total": total,
                               "pid": os.getpid(), "updated": now_ist().isoformat()}))
    os.replace(tmp, path)


def read_status(root) -> dict:
    from .backend import _alive

    try:
        st = json.loads((root / "data" / STATUS_FILE).read_text())
    except Exception:
        return {"state": "never", "running": False}
    running = False
    if st.get("state") == "running" and _alive(int(st.get("pid") or 0)):
        try:
            running = (now_ist() - datetime.fromisoformat(st["updated"])).total_seconds() < 300
        except Exception:
            running = True
    st["running"] = running
    if st.get("state") == "running" and not running:
        st["state"], st["message"] = "stopped", "The test stopped unexpectedly. See Logs, then run it again."
    return st


# ---- downloads -----------------------------------------------------------------------------------------------
def candles(api, exchange: str, segment: str, gsym: str, start: date, end: date, interval: str,
            tries: int = 4) -> pd.DataFrame:
    """Past candles in request-sized windows (Groww: 30 days of 5-minute, 90 of 15-minute, 180 of daily)."""
    frames, s, step = [], start, WINDOW[interval]
    while s <= end:
        e = min(end, s + timedelta(days=step - 1))
        resp = api("get_historical_candles", _tries=tries, exchange=exchange, segment=segment, groww_symbol=gsym,
                   start_time=f"{s} 09:15:00", end_time=f"{e} 15:30:00", candle_interval=interval)
        f = historical_to_frame(resp or {}, need_open=interval != "1day")   # daily: highs/lows/closes are enough
        if not f.empty:
            frames.append(f)
        s = e + timedelta(days=1)
    if not frames:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume", "oi"])
    df = pd.concat(frames, ignore_index=True).drop_duplicates("time").sort_values("time").reset_index(drop=True)
    if interval != "1day":
        t = df["time"].dt.time
        df = df[(t >= dtime(9, 15)) & (t < dtime(15, 30))].reset_index(drop=True)
    return df


def fut_symbol(exchange: str, sym: str, exp: date, pad: bool = True) -> str:
    day = f"{exp.day:02d}" if pad else str(exp.day)
    return f"{exchange}-{sym}-{day}{MONTHS[exp.month - 1]}{exp.strftime('%y')}-FUT"


def stock_expiries(api, exchange: str, probe: str, start: date, end: date) -> list[date]:
    """Monthly stock F&O expiries from start to two months after end (the same for every stock)."""
    out, y, m = set(), start.year, start.month
    last = end + timedelta(days=70)
    while (y, m) <= (last.year, last.month):
        try:
            resp = api("get_expiries", exchange=exchange, underlying_symbol=probe, year=y, month=m) or {}
            out |= {date.fromisoformat(str(x)[:10]) for x in resp.get("expiries", [])}
        except Exception as e:
            log.warning("expiries %d-%02d unavailable: %s", y, m, e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return sorted(out)


def near_next(day: date, expiries: list[date]) -> list[date]:
    return [e for e in expiries if e >= day][:2]


def download(api, pick: pd.DataFrame, days: list[date], store=None, status=None, cfg=None) -> dict:
    """Everything the replay needs, for `pick` (rows of the F&O universe) over `days` (sessions, oldest first;
    the first VOL_HISTORY_DAYS are only for the volume pace)."""
    start, end = days[0], days[-1]
    data = {"days": [d.isoformat() for d in days], "spot": {}, "daily": {}, "fut": {}, "skipped": {}}
    say = status or (lambda *a, **k: None)
    say("Downloading NIFTY's past 5-minute candles ...", 0, len(pick))
    data["nifty"] = candles(api, "NSE", "CASH", "NSE-NIFTY", start - timedelta(days=5), end, "5minute")
    stocks = pick[~pick["is_index"]]
    probe = stocks["underlying"].iloc[0] if not stocks.empty else "RELIANCE"
    exps = stock_expiries(api, "NSE", probe, start, end)
    data["expiries"] = [e.isoformat() for e in exps]
    test_days = days[early.VOL_HISTORY_DAYS:]
    fut_fmt = {"pad": None, "tried": 0}      # how Groww writes expired futures symbols, learnt on the first stocks

    def fut_candles(sym, ex, e, s):
        from .access import is_forbidden

        if fut_fmt["pad"] == "none":
            return pd.DataFrame()
        for pad in ([fut_fmt["pad"]] if fut_fmt["pad"] in (True, False) else [True, False]):
            try:
                f = candles(api, ex, "FNO", fut_symbol(ex, sym, e, pad), s, min(e, end), "15minute", tries=2)
            except Exception as err:
                if is_forbidden(err):
                    raise
                log.debug("futures %s %s: %s", sym, e, err)
                f = pd.DataFrame()
            if not f.empty and "oi" in f and f["oi"].notna().any():
                fut_fmt["pad"] = pad
                return f
        return pd.DataFrame()

    for n, r in enumerate(stocks.itertuples(index=False), 1):
        sym, ex = r.underlying, r.exchange or "NSE"
        say(f"Downloading {sym} ({n} of {len(stocks)}): 5-minute candles, daily chart and futures OI ...", n - 1, len(stocks))
        try:
            spot = candles(api, ex, "CASH", r.groww_symbol or f"{ex}-{sym}", start, end, "5minute")
            if spot.empty:
                data["skipped"][sym] = "no past 5-minute candles from Groww"
                continue
            data["spot"][sym] = spot[["time", "open", "high", "low", "close", "volume"]]
            daily = store.load_daily(sym, need_open=False) if store is not None else pd.DataFrame()
            want_from = start - timedelta(days=200)
            if daily.empty or daily["time"].iloc[0].date() > want_from + timedelta(days=30) or \
                    daily["time"].iloc[-1].date() < end:
                daily = candles(api, ex, "CASH", r.groww_symbol or f"{ex}-{sym}", want_from, end, "1day")
            data["daily"][sym] = daily[["time", "open", "high", "low", "close", "volume"]] if not daily.empty else daily
            futs = {}
            used = sorted({e for d in test_days for e in near_next(d, exps)})
            for e in used:
                first_use = min(d for d in test_days if e in near_next(d, exps))
                f = fut_candles(sym, ex, e, prev_trading_day(first_use, cfg))
                if not f.empty:
                    futs[e.isoformat()] = f[["time", "close", "oi"]]
            data["fut"][sym] = futs
            if fut_fmt["pad"] is None:
                fut_fmt["tried"] += 1
                if fut_fmt["tried"] >= 3:          # three stocks and no futures data at all: leave OI out
                    fut_fmt["pad"] = "none"
                    log.warning("Groww returned no past futures candles for the first stocks, so futures OI is left "
                                "out of this test (the live score still uses it).")
        except Exception as e:
            from .access import is_forbidden

            if is_forbidden(e):
                raise
            log.warning("%s skipped: %s: %s", sym, type(e).__name__, e)
            data["skipped"][sym] = f"{type(e).__name__}: {e}"
    return data


# ---- replay --------------------------------------------------------------------------------------------------
def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _split_days(df: pd.DataFrame, cols: tuple) -> dict:
    """{date: {"end": candle end times in minutes after midnight, col: numpy array ...}} for fast lookups."""
    if df is None or df.empty:
        return {}
    t = pd.DatetimeIndex(df["time"])
    t = t.tz_convert(IST) if t.tz is not None else t
    step = int(round(pd.Series(t).diff().dt.total_seconds().div(60).where(lambda x: x > 0).min() or 5))
    step = step if step in (1, 5, 15, 30, 60) else 5
    mins = (t.hour * 60 + t.minute).to_numpy() + step
    dates = np.array(t.date)
    out = {}
    arrays = {c: pd.to_numeric(df[c], errors="coerce").to_numpy(float) for c in cols}
    bounds = np.flatnonzero(np.r_[True, dates[1:] != dates[:-1], True])
    for i, j in zip(bounds[:-1], bounds[1:]):
        out[dates[i]] = {"end": mins[i:j], "start": t[i:j], **{c: a[i:j] for c, a in arrays.items()}}
    return out


def _oi_change(contracts: list[dict], prev_day: date, day: date, at_min: int) -> float | None:
    """Futures OI change (%) from the close of prev_day to the last candle ending by at_min on day (contracts
    added together)."""
    before = now = 0.0
    used = 0
    for byd in contracts:
        p, cur = byd.get(prev_day), byd.get(day)
        if p is None or cur is None:
            continue
        po = p["oi"][np.isfinite(p["oi"]) & (p["oi"] > 0)]
        k = int(np.searchsorted(cur["end"], at_min, side="right"))
        co = cur["oi"][:k]
        co = co[np.isfinite(co) & (co > 0)]
        if not len(po) or not len(co):
            continue
        before += float(po[-1])
        now += float(co[-1])
        used += 1
    if not used or before <= 0:
        return None
    return round((now / before - 1) * 100, 2)


def evaluate(data: dict, checkpoints=CHECKPOINTS, cfg=None, progress=None) -> pd.DataFrame:
    """One row per stock, test day and checkpoint: the score at that moment and what happened afterwards."""
    days = [date.fromisoformat(x) for x in data["days"]]
    pos = {d: i for i, d in enumerate(days)}
    test_days = days[early.VOL_HISTORY_DAYS:]
    exps = [date.fromisoformat(x) for x in data.get("expiries", [])]
    cps = [(cp, _minutes(cp)) for cp in checkpoints]
    exit_min = EXIT_AT.hour * 60 + EXIT_AT.minute
    px_cols = ("open", "high", "low", "close", "volume")
    nifty = _split_days(data.get("nifty"), ("close",))
    spot = {s: _split_days(df, px_cols) for s, df in data["spot"].items()}
    curves = {s: {d: early.day_curve((x["end"] - 5 - (9 * 60 + 15)) // 5, x["volume"]) for d, x in byd.items()}
              for s, byd in spot.items()}
    daily = {}
    for s, df in data["daily"].items():
        if df is not None and not df.empty:
            t = pd.DatetimeIndex(df["time"])
            daily[s] = df.assign(_d=np.array((t.tz_convert(IST) if t.tz is not None else t).date))
    futs = {s: {date.fromisoformat(e): _split_days(f, ("oi",)) for e, f in fs.items()}
            for s, fs in data.get("fut", {}).items()}
    rows = []
    for di, d in enumerate(test_days, 1):
        if progress:
            progress(di, len(test_days))
        prev = days[pos[d] - 1]
        hist_days = days[max(0, pos[d] - early.VOL_HISTORY_DAYS):pos[d]]
        nd, npv = nifty.get(d), nifty.get(prev)
        nifty_prev = float(npv["close"][-1]) if npv is not None and len(npv["close"]) else None
        ctxs, today, day_close = {}, {}, {}
        for s, byd in spot.items():
            t5 = byd.get(d)
            if t5 is None or len(t5["close"]) < 3:
                continue
            dd = daily.get(s)
            before = dd[dd["_d"] < d].drop(columns="_d") if dd is not None else pd.DataFrame()
            if (before.empty or pd.Timestamp(before["time"].iloc[-1]).date() < prev) and prev in byd:
                x = byd[prev]                     # the daily chart is missing yesterday: add it from 5-minute candles
                before = early.daily_from_5m(before, pd.DataFrame({"time": x["start"], **{c: x[c] for c in px_cols}}))
            past = [c for c in (curves[s].get(x) for x in hist_days) if c is not None]
            curve = np.median(np.vstack(past), axis=0) if len(past) >= 3 else None
            ctx = early.day_context(before, None, curve=curve)
            if ctx is None:
                continue
            ctxs[s], today[s] = ctx, t5
            row = dd[dd["_d"] == d] if dd is not None else None
            day_close[s] = float(row["close"].iloc[-1]) if row is not None and not row.empty else float(t5["close"][-1])
        for cp, cpm in cps:
            snap, chg = {}, {}
            for s, t5 in today.items():
                k = int(np.searchsorted(t5["end"], cpm, side="right"))
                if k == 0:
                    continue
                snap[s] = k
                chg[s] = (float(t5["close"][k - 1]) / ctxs[s].prev_close - 1) * 100
            if not snap:
                continue
            nifty_chg = None
            if nd is not None and nifty_prev:
                k = int(np.searchsorted(nd["end"], cpm, side="right"))
                if k:
                    nifty_chg = (float(nd["close"][k - 1]) / nifty_prev - 1) * 100
            sect = early.sector_moves(chg)
            nn = near_next(d, exps)
            for s, k in snap.items():
                t5, ctx = today[s], ctxs[s]
                fs = futs.get(s) or {}
                oi = _oi_change([fs[e] for e in nn if e in fs], prev, d, cpm) if fs else None
                sc, npeer, sname = sect.get(s, (None, 0, None))
                idx = (t5["end"][:k] - 5 - (9 * 60 + 15)) // 5
                r = early.score(ctx, t5["open"][:k], t5["high"][:k], t5["low"][:k], t5["close"][:k],
                                t5["volume"][:k], idx, nifty_chg, oi, sc, npeer, sname)
                if r["dir"] is None:
                    continue
                rows.append(_outcome(s, d, cp, r, t5, k, exit_min, ctx.prev_close, day_close[s]))
    return pd.DataFrame(rows)


def _outcome(sym, d, cp, r, t5, k, exit_min, prev_close, close) -> dict:
    """What happened after the checkpoint (the first k candles were known then)."""
    up = r["dir"] == "UP"
    sgn = 1 if up else -1
    entry = float(t5["close"][k - 1])
    hi, lo = t5["high"][k:], t5["low"][k:]
    e = int(np.searchsorted(t5["end"], exit_min, side="right"))
    exit_px = float(t5["close"][e - 1]) if e > k else entry
    best = float((hi.max() if up else lo.min())) if len(hi) else entry
    worst = float((lo.min() if up else hi.max())) if len(hi) else entry
    day_chg = (close / prev_close - 1) * 100
    vw = r.get("vwap")
    return {"date": d.isoformat(), "checkpoint": cp, "symbol": sym, "sector": early.SECTORS.get(sym),
            "score": r["score"], "dir": r["dir"], "chg": r["chg"], "rvol": r["rvol"],
            "flag": early.is_flag(r), **{f"p_{p}": r["parts"].get(p) for p in early.WEIGHTS},
            "why": "; ".join(r["why"][:4]), "entry": round(entry, 2),
            "vwap_dist": round(sgn * (entry / vw - 1) * 100, 3) if vw else None,
            "ret_exit": round(sgn * (exit_px / entry - 1) * 100, 3),
            "mfe": round(sgn * (best / entry - 1) * 100, 3), "mae": round(sgn * (worst / entry - 1) * 100, 3),
            "day_chg": round(day_chg, 2), "day_chg_dir": round(sgn * day_chg, 2),
            "big": bool(sgn * day_chg >= BIG_MOVE)}


# ---- results ---------------------------------------------------------------------------------------------
def _stats(g: pd.DataFrame) -> dict:
    if g is None or g.empty:
        return {"n": 0}
    r = g["ret_exit"].astype(float)
    return {"n": int(len(g)), "kept_going": round(100 * float((r > 0).mean()), 1),
            "avg_ret": round(float(r.mean()), 2), "avg_ret_after_costs": round(float(r.mean()) - COST_PCT, 2),
            "median_ret": round(float(r.median()), 2), "avg_best": round(float(g["mfe"].mean()), 2),
            "avg_worst": round(float(g["mae"].mean()), 2),
            "ended_3pct": round(100 * float((g["day_chg_dir"] >= 3).mean()), 1),
            "ended_big": round(100 * float(g["big"].mean()), 1),
            "per_day": round(len(g) / max(1, g["date"].nunique()), 1)}


def summarise(rows: pd.DataFrame, main: str = MAIN_CHECKPOINT) -> dict:
    """Headline numbers: flagged vs all moving stocks, score bands, big movers caught, top picks per morning."""
    if rows is None or rows.empty:
        return {"rows": 0}
    out: dict = {"rows": int(len(rows)), "days": int(rows["date"].nunique()), "stocks": int(rows["symbol"].nunique()),
                 "main": main, "flag_rule": {"score": early.FLAG_SCORE, "min_move": early.FLAG_MIN_MOVE,
                                             "max_move": early.FLAG_MAX_MOVE}, "cost_pct": COST_PCT,
                 "big_move": BIG_MOVE}
    by_cp = []
    for cp, g in rows.groupby("checkpoint"):
        moving = g[g["chg"].abs().between(early.FLAG_MIN_MOVE, early.FLAG_MAX_MOVE)]
        by_cp.append({"checkpoint": cp, "flagged": _stats(g[g["flag"]]), "moving": _stats(moving), "all": _stats(g)})
    out["by_checkpoint"] = sorted(by_cp, key=lambda x: x["checkpoint"])
    m = rows[rows["checkpoint"] == main]
    moving = m[m["chg"].abs().between(early.FLAG_MIN_MOVE, early.FLAG_MAX_MOVE)]
    out["flagged"], out["moving"], out["all"] = _stats(m[m["flag"]]), _stats(moving), _stats(m)
    out["flagged_up"] = _stats(m[m["flag"] & (m["dir"] == "UP")])
    out["flagged_down"] = _stats(m[m["flag"] & (m["dir"] == "DOWN")])
    bands = []
    for lo, hi in ((0, 40), (40, 50), (50, 60), (60, 70), (70, 80), (80, 101)):
        g = moving[(moving["score"] >= lo) & (moving["score"] < hi)]
        bands.append({"band": f"{lo}–{min(hi, 100)}" if lo else f"under {hi}", **_stats(g)})
    out["bands"] = bands
    # the days' big movers: were they flagged, how early, and how far along were they then?
    firsts = rows[rows["flag"]].sort_values("checkpoint").drop_duplicates(["date", "symbol"])
    big = rows.drop_duplicates(["date", "symbol"])
    big = big.assign(big_any=big["day_chg"].abs() >= BIG_MOVE)
    big = big[big["big_any"]][["date", "symbol", "day_chg"]]
    caught = big.merge(firsts[["date", "symbol", "checkpoint", "chg", "dir"]], on=["date", "symbol"], how="left")
    caught["right_side"] = caught["dir"].notna() & ((caught["dir"] == "UP") == (caught["day_chg"] > 0))
    ok = caught[caught["right_side"]]
    out["big_movers"] = {"n": int(len(big)), "caught": int(len(ok)),
                         "caught_pct": round(100 * len(ok) / len(big), 1) if len(big) else 0.0,
                         "by_checkpoint": {cp: int((ok["checkpoint"] <= cp).sum()) for cp in sorted(rows["checkpoint"].unique())},
                         "avg_move_when_flagged": round(float(ok["chg"].abs().mean()), 2) if len(ok) else None,
                         "avg_day_move": round(float(ok["day_chg"].abs().mean()), 2) if len(ok) else None,
                         "wrong_side": int((caught["dir"].notna() & ~caught["right_side"]).sum()),
                         "list": [{"date": r.date, "symbol": r.symbol, "day_chg": r.day_chg,
                                   "flagged_at": r.checkpoint if r.right_side else None,
                                   "chg_then": r.chg if r.right_side else None}
                                  for r in caught.sort_values(["date", "day_chg"], ascending=[False, False]).itertuples()]}
    # what you would have looked at: the 3 highest scores each morning (among stocks moving 1-6%)
    top = moving.sort_values(["date", "score"], ascending=[True, False]).groupby("date").head(3)
    out["top3"] = _stats(top)
    # ... against simply the 3 biggest moves so far (does the score add anything over the % change?)
    top = moving.assign(_a=moving["chg"].abs()).sort_values(["date", "_a"], ascending=[True, False]).groupby("date").head(3)
    out["top3_move"] = _stats(top.drop(columns="_a"))
    # stocks on the Early movers list (score 40+, moving 1-6%): holding VWAP vs back through it ("lost VWAP")
    if "vwap_dist" in rows:
        lst = rows[(rows["score"] >= early.SHOW_SCORE) & rows["chg"].abs().between(early.FLAG_MIN_MOVE, early.FLAG_MAX_MOVE)
                   & rows["vwap_dist"].notna()]
        side = []
        for label, lo, hi in (("9:20 to 9:30", "00:00", "09:30"), ("9:45", "09:31", "09:59"), ("10:00 to 11:00", "10:00", "23:59")):
            g = lst[(lst["checkpoint"] >= lo) & (lst["checkpoint"] <= hi)]
            if len(g):
                side.append({"when": label, "holding": _stats(g[g["vwap_dist"] > 0]), "lost": _stats(g[g["vwap_dist"] <= 0])})
        out["vwap_side"] = side
    # the same split in two halves, to see if it held up over time
    ds = sorted(m["date"].unique())
    half = ds[len(ds) // 2] if ds else None
    if half:
        out["halves"] = [{"from": ds[0], "to": ds[len(ds) // 2 - 1] if len(ds) > 1 else ds[0],
                          **_stats(m[m["flag"] & (m["date"] < half)])},
                         {"from": half, "to": ds[-1], **_stats(m[m["flag"] & (m["date"] >= half)])}]
    contrib = []
    fl = m[m["flag"]]
    for p in early.WEIGHTS:
        col = f"p_{p}"
        if col in m and m[col].notna().any():
            hi_, lo_ = moving[moving[col] >= moving[col].median()], moving[moving[col] < moving[col].median()]
            contrib.append({"part": p, "weight": early.WEIGHTS[p],
                            "avg_points_flagged": round(float(fl[col].mean()), 1) if len(fl) else None,
                            "kept_going_high": _stats(hi_).get("kept_going"), "kept_going_low": _stats(lo_).get("kept_going"),
                            "avg_ret_high": _stats(hi_).get("avg_ret"), "avg_ret_low": _stats(lo_).get("avg_ret")})
    out["parts"] = contrib
    return out


# ---- run ---------------------------------------------------------------------------------------------------
def run(groww=None, store=None, cfg=None, limiter=None, days: int | None = None, stocks: int | None = None,
        symbols: list[str] | None = None, now: datetime | None = None, reuse: bool = False) -> dict:
    import pickle
    import gzip

    from .access import PLAN_HELP, is_forbidden
    from .backtest_alerts import pick_symbols
    from .config import ROOT, load_config
    from .instruments import download as download_instruments
    from .instruments import fno_universe
    from .ratelimit import RateLimiter
    from .storage import Store
    from .timeutil import is_market_open

    cfg = cfg or load_config()
    st = cfg.get("early_test", {}) or {}
    days = int(days or st.get("days", 60))
    stocks = int(st.get("stocks", 0) if stocks is None else stocks)
    root = ROOT
    other = read_status(root)
    if other.get("running") and int(other.get("pid") or 0) != os.getpid():
        log.warning("The early mover test is already running (process %s).", other.get("pid"))
        return {}
    cache = root / "data" / CACHE_FILE
    try:
        _status(root, "running", "Starting ...")
        store = store or Store(root / cfg["storage"]["sqlite_path"])
        now = now or now_ist()
        end = last_complete_session(now, cfg)
        sessions = trading_days(end, days + early.VOL_HISTORY_DAYS, cfg)
        data = None
        if cache.exists():
            # past candles don't change: reuse the last download when asked to, or when it covers exactly these days
            # and all the stocks (then a re-run takes a minute or two and makes no Groww calls)
            try:
                with gzip.open(cache, "rb") as f:
                    cached = pickle.load(f)
                same = (cached.get("days") == [d.isoformat() for d in sessions] and not symbols
                        and int(cached.get("stocks_arg") or 0) == stocks)
                if reuse or same:
                    data = cached
                    if symbols:
                        want = {s.strip().upper() for s in symbols}
                        data["spot"] = {k: v for k, v in data["spot"].items() if k in want}
                    log.info("Reusing the downloaded candles from %s (%d stocks, %s to %s).", cache.name,
                             len(data["spot"]), data["days"][0], data["days"][-1])
            except Exception as e:
                log.warning("Could not reuse %s (%s); downloading again.", cache.name, e)
                data = None
            if data is not None:     # the saved daily charts may have grown since (or had days without an open)
                for sym in data["spot"]:
                    d = store.load_daily(sym, need_open=False)
                    have = data["daily"].get(sym)
                    if not d.empty and len(d) > (0 if have is None else len(have)):
                        data["daily"][sym] = d[["time", "open", "high", "low", "close", "volume"]]
        api_calls = 0
        if data is None:
            _status(root, "running", "Logging in to Groww ...")
            if groww is None:
                from .auth import get_client
                groww = get_client()
            if limiter is None:
                rl = cfg["rate_limits"]
                share = 0.5 if is_market_open(cfg, now) else 1.0     # leave the collector room during market hours
                limiter = RateLimiter(max(1, int(rl["live_data_per_sec"] * share)),
                                      max(10, int(rl["live_data_per_min"] * share)))
            api = _Api(groww, limiter, root)
            _status(root, "running", "Loading the F&O list ...")
            uni = fno_universe(download_instruments(groww), cfg, today=now.date())
            if uni.empty:
                raise RuntimeError("Groww's instrument list has no F&O underlyings.")
            pick = pick_symbols(store, uni, cfg, stocks if stocks > 0 else 10_000, symbols)
            data = download(api, pick, sessions, store,
                            status=lambda m, a=0, b=0: _status(root, "running", m, a, b), cfg=cfg)
            api_calls = api.calls
            data["stocks_arg"] = stocks
            try:
                tmp = cache.with_suffix(".tmp")
                with gzip.open(tmp, "wb", compresslevel=5) as f:
                    pickle.dump(data, f)
                os.replace(tmp, cache)
            except Exception as e:
                log.warning("Could not save the downloaded candles (%s); the next run downloads them again.", e)
        _status(root, "running", "Scoring every stock at each checkpoint of every past day ...")
        rows = evaluate(data, cfg=cfg, progress=lambda a, b: _status(
            root, "running", f"Scoring past day {a} of {b} ...", a, b))
        s = summarise(rows)
        test_days = data["days"][early.VOL_HISTORY_DAYS:]
        meta = {"ran_at": now_ist().isoformat(), "from": test_days[0] if test_days else None,
                "to": test_days[-1] if test_days else None, "days": len(test_days), "stocks": len(data["spot"]),
                "skipped": data.get("skipped", {}), "api_calls": api_calls,
                "with_oi": sum(1 for v in data.get("fut", {}).values() if v), "checkpoints": list(CHECKPOINTS),
                "summary": s}
        keep = rows[(rows["score"] >= early.SHOW_SCORE) | rows["flag"] | (rows["day_chg"].abs() >= BIG_MOVE)] \
            if not rows.empty else rows
        store.save_tables({"early_test_rows": keep, "early_test_meta": pd.DataFrame([{"json": json.dumps(meta, default=str)}])})
        f = s.get("flagged", {})
        mv = s.get("moving", {})
        msg = (f"Done: {meta['stocks']} stocks over {meta['days']} days. At {MAIN_CHECKPOINT}, flagged stocks kept "
               f"going {f.get('kept_going', 0)}% of the time (avg {f.get('avg_ret', 0):+.2f}% to 3:10 PM) vs "
               f"{mv.get('kept_going', 0)}% for every stock moving 1-6%." if f.get("n") else
               f"Done: {meta['stocks']} stocks over {meta['days']} days; no stock was flagged at {MAIN_CHECKPOINT}.")
        _status(root, "done", msg, 1, 1)
        log.info(msg)
        return {"meta": meta, "summary": s, "rows": rows}
    except Exception as e:
        from .access import is_forbidden

        msg = ("Groww refused historical data. " + PLAN_HELP) if is_forbidden(e) else str(e)
        _status(root, "failed", msg)
        log.error("Early mover test failed: %s", msg)
        raise


def main(argv=None) -> None:
    import argparse

    from .config import ROOT

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, help="past trading days to test (default 60)")
    ap.add_argument("--stocks", type=int, help="most-traded F&O stocks to test (default 0 = all)")
    ap.add_argument("--symbols", help="only these, comma-separated")
    ap.add_argument("--reuse", action="store_true", help="reuse the candles downloaded by the last run")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    (ROOT / "data").mkdir(parents=True, exist_ok=True)
    try:
        out = run(days=a.days, stocks=a.stocks, symbols=a.symbols.split(",") if a.symbols else None, reuse=a.reuse)
    except Exception:
        sys.exit(1)
    if out:
        print(json.dumps({k: v for k, v in out["summary"].items() if k != "big_movers"}, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
