"""How would the live breakout alerts have done? Replays the exact live rules on past 5-minute candles and
prices every alert with the real option's past premiums from Groww's backtesting data (expired contracts too).

For each past trading day and symbol:
  1. the day's 5-minute candles are fed to the same BreakoutDetector the collector uses, one closed candle at a
     time, with the previous day's high/low (so it sees exactly what it would have seen live);
  2. an alert picks the at-the-money CE (up) or PE (down) of the expiry the collector would use (the nearest,
     or the next one on expiry day) and "buys" at that option's price when the alert candle closed;
  3. the premium stop-loss and 2x target are set the live way, then the option's later 5-minute candles decide
     the result: stop, target, or the 3:10 PM exit. If one candle touches both, the stop counts (cautious).
  4. Brokerage, taxes and slippage are taken off. Rupee results use your current risk settings and today's
     lot sizes.

If Groww has no option candles for an alert, the result is estimated from the index/stock move (delta 0.5, no
time decay), marked as an estimate and kept out of the rupee totals.

Run:  python -m algotrade.backtest_alerts [--days 60] [--stocks 20] [--symbols NIFTY,BANKNIFTY]
"""
from __future__ import annotations

import json
import logging
import math
import os
import sys
import time as _time
from datetime import date, datetime, timedelta
from datetime import time as dtime

import pandas as pd

from .breakout import BreakoutDetector, move_steps
from .candles import historical_to_frame
from .timeutil import IST, is_trading_day, now_ist, parse_hhmm, prev_trading_day

log = logging.getLogger("algotrade.backtest_alerts")

STATUS_FILE = "alert_test_status.json"
WINDOW_DAYS = 28                 # Groww allows 30 days of 5-minute candles per request
SESSION_OPEN, SESSION_END = dtime(9, 15), dtime(15, 30)
DELTA = 0.5                      # at-the-money option (the live card uses the real delta when Groww sends it)
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"], 1)}


# ---- settings ---------------------------------------------------------------------------------------------
def settings(cfg: dict) -> dict:
    from .risk import SLIPPAGE_MIN_TICKS, STOP_SLIP_PCT

    a = cfg.get("alert_test", {}) or {}
    return {"days": int(a.get("days", 60)), "stocks": int(a.get("stocks", 20)),
            "slippage_pct": float(a.get("slippage_pct", 0.5)),
            "slippage_min_ticks": max(0.0, float(a.get("slippage_min_ticks", SLIPPAGE_MIN_TICKS))),
            "stop_slip_pct": max(0.0, float(a.get("stop_slip_pct", STOP_SLIP_PCT))),
            "brokerage_per_order": float(a.get("brokerage_per_order", 20)),
            "rr": 2.0}


def round_trip_costs(buy: float, sell: float, qty: int, brokerage: float = 20.0) -> float:
    """Approximate charges for buying then selling an NSE option: brokerage per order (x2), STT 0.1% of the
    sell value, exchange charges ~0.0355% and SEBI fee on turnover, stamp duty 0.003% on the buy, 18% GST."""
    from .risk import charges

    return charges(buy * qty, sell * qty, 2, brokerage)


# ---- status --------------------------------------------------------------------------------------------------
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


# ---- helpers -------------------------------------------------------------------------------------------------
def trading_days(end: date, n: int, cfg: dict) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if is_trading_day(d, cfg):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def last_complete_session(now: datetime, cfg: dict) -> date:
    d = now.date()
    if is_trading_day(d, cfg) and now.time() >= SESSION_END:
        return d
    return prev_trading_day(d, cfg)


def parse_contract(gsym: str) -> tuple[date, float, str] | None:
    """'NSE-NIFTY-30Sep25-24650-CE' -> (2025-09-30, 24650.0, 'CE'). Symbols may contain '-' (BAJAJ-AUTO)."""
    p = str(gsym).split("-")
    if len(p) < 5 or p[-1] not in ("CE", "PE"):
        return None
    try:
        d = p[-3]
        exp = date(2000 + int(d[-2:]), MONTHS[d[-5:-2].title()], int(d[:-5]))
        return exp, float(p[-2]), p[-1]
    except (ValueError, KeyError):
        return None


def expiry_for(day: date, expiries: list[date]) -> date | None:
    """The expiry the collector would trade on `day`: the nearest, or the next one on expiry day."""
    later = sorted(e for e in expiries if e >= day)
    if not later:
        return None
    return later[1] if later[0] == day and len(later) > 1 else later[0]


def pick_atm(contracts: list[tuple[str, float, str]], side: str, spot: float) -> tuple[str, float] | None:
    """The strike nearest the price (the live card's 0.40-0.65 delta band is the at-the-money strike or the one
    next to it). None if the nearest listed strike is more than 3% away: that isn't an at-the-money option."""
    c = [(g, k) for g, k, s in contracts if s == side]
    if not c:
        return None
    best = min(c, key=lambda x: (abs(x[1] - spot), x[1]))
    return best if abs(best[1] - spot) <= 0.03 * spot else None


def simulate(opt: pd.DataFrame, t_alert: pd.Timestamp, entry: float, sl: float, target: float,
             exit_by: dtime) -> tuple[float, pd.Timestamp | None, str]:
    """Walk the option's 5-minute candles after the alert. Returns (exit price, time, reason)."""
    after = opt[(opt["time"] > t_alert) & (opt["time"].dt.time < exit_by)]
    for r in after.itertuples(index=False):
        if r.open <= sl:
            return float(r.open), r.time, "stop-loss (gap)"
        if r.open >= target:                 # cautious: a jump past the target still books only the target
            return float(target), r.time, "target"
        if r.low <= sl:                      # both touched in one candle: assume the stop came first
            return float(sl), r.time, "stop-loss"
        if r.high >= target:
            return float(target), r.time, "target"
    if after.empty:
        return float(entry), None, "no later prices"
    last = after.iloc[-1]
    return float(last["close"]), last["time"], "3:10 PM exit"


def simulate_underlying(day: pd.DataFrame, t_alert: pd.Timestamp, up: bool, close: float, stop_u: float,
                        rr: float, exit_by: dtime) -> tuple[float, str]:
    """Estimate in R from the index/stock itself (used only when option candles are missing)."""
    risk = abs(close - stop_u)
    tgt = close + rr * risk if up else close - rr * risk
    after = day[(day["time"] > t_alert) & (day["time"].dt.time < exit_by)]
    for r in after.itertuples(index=False):
        if (r.low <= stop_u) if up else (r.high >= stop_u):
            return -1.0, "stop-loss"
        if (r.high >= tgt) if up else (r.low <= tgt):
            return rr, "target"
    if after.empty or not risk:
        return 0.0, "no later prices"
    last = float(after.iloc[-1]["close"])
    return ((last - close) if up else (close - last)) / risk, "3:10 PM exit"


# ---- replay -----------------------------------------------------------------------------------------------
def replay_day(sym: str, day: pd.DataFrame, prev_high: float | None, prev_low: float | None,
               prev_close: float | None = None, steps: tuple = ()):
    """Feed one day's closed 5-minute candles to a fresh detector, one at a time, like the collector. Fast moves
    are checked on each candle's close (live they fire on the first price past the step, so a little sooner)."""
    from .breakout import ist_times

    det = BreakoutDetector(sym, prev_day_high=prev_high, prev_day_low=prev_low, prev_close=prev_close,
                           move_steps=steps)
    out = []
    day = day.reset_index(drop=True)
    times = pd.DatetimeIndex(ist_times(day["time"]))
    h, lo, c = (day[k].to_numpy(float) for k in ("high", "low", "close"))
    for i in range(1, len(day) + 1):
        if i >= 3:
            out.extend(det.check_arrays(times[:i], h[:i], lo[:i], c[:i]))
        out.extend(det.check_move_arrays(times[:i], h[:i], lo[:i], c[:i]))
    return out


class _Api:
    """Groww calls with the rate limiter, retries, and a pause while a plan build is running."""

    def __init__(self, groww, limiter, root):
        self.g, self.limiter, self.root, self.calls = groww, limiter, root, 0

    def __call__(self, name: str, _tries: int = 4, **kw):
        from .prep import _other_build_running, with_retry

        while _other_build_running():          # the plan build has priority on Groww's rate limit
            _time.sleep(10)

        def call():
            self.limiter.acquire()
            self.calls += 1
            fn = getattr(self.g, name)
            try:
                return fn(**kw, timeout=30)
            except TypeError:
                return fn(**kw)
        return with_retry(call, tries=_tries)


def candles_5m(api: _Api, exchange: str, segment: str, gsym: str, start: date, end: date) -> pd.DataFrame:
    frames, s = [], start
    while s <= end:
        e = min(end, s + timedelta(days=WINDOW_DAYS - 1))
        resp = api("get_historical_candles", exchange=exchange, segment=segment, groww_symbol=gsym,
                   start_time=f"{s} 09:15:00", end_time=f"{e} 15:30:00", candle_interval="5minute")
        frames.append(historical_to_frame(resp or {}))
        s = e + timedelta(days=1)
    df = pd.concat([f for f in frames if not f.empty], ignore_index=True) if any(not f.empty for f in frames) \
        else pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume", "oi"])
    if df.empty:
        return df
    df = df.drop_duplicates("time").sort_values("time").reset_index(drop=True)
    t = df["time"].dt.time
    return df[(t >= SESSION_OPEN) & (t < SESSION_END)].reset_index(drop=True)


def pick_symbols(store, universe: pd.DataFrame, cfg: dict, n_stocks: int, only: list[str] | None) -> pd.DataFrame:
    if only:
        want = [s.strip().upper() for s in only if s.strip()]
        return universe[universe["underlying"].isin(want)]
    idx = universe[universe["is_index"]]
    stocks = universe[~universe["is_index"]]
    sh = store.plan_table("plan_shares")
    if not sh.empty and "turnover_cr" in sh:
        rank = sh.set_index("symbol")["turnover_cr"].to_dict()
        stocks = stocks.assign(_t=stocks["underlying"].map(rank).fillna(0)).sort_values("_t", ascending=False)
    return pd.concat([idx, stocks.head(max(0, n_stocks))]).drop(columns=["_t"], errors="ignore")


def run(groww=None, store=None, cfg=None, limiter=None, days: int | None = None, stocks: int | None = None,
        symbols: list[str] | None = None, now: datetime | None = None) -> dict:
    from .access import PLAN_HELP, is_forbidden
    from .config import ROOT, load_config
    from .instruments import download as download_instruments
    from .instruments import fno_universe
    from .ratelimit import RateLimiter
    from .storage import Store
    from .timeutil import is_market_open

    cfg = cfg or load_config()
    st = settings(cfg)
    days = days or st["days"]
    stocks = st["stocks"] if stocks is None else stocks
    root = ROOT
    other = read_status(root)
    if other.get("running") and int(other.get("pid") or 0) != os.getpid():
        log.warning("The alert test is already running (process %s).", other.get("pid"))
        return {}
    try:
        _status(root, "running", "Logging in to Groww ...")
        if groww is None:
            from .auth import get_client
            groww = get_client()
        store = store or Store(root / cfg["storage"]["sqlite_path"])
        now = now or now_ist()
        if limiter is None:
            rl = cfg["rate_limits"]
            # during market hours the collector needs the rate limit for live prices and alerts
            share = 0.25 if is_market_open(cfg, now) else 1.0
            limiter = RateLimiter(max(1, int(rl["live_data_per_sec"] * share)), max(10, int(rl["live_data_per_min"] * share)))
        api = _Api(groww, limiter, root)
        _status(root, "running", "Loading the F&O list ...")
        inst = download_instruments(groww)
        uni = fno_universe(inst, cfg, today=now.date())
        if uni.empty:
            raise RuntimeError("Groww's instrument list has no F&O underlyings.")
        pick = pick_symbols(store, uni, cfg, stocks, symbols)
        end = last_complete_session(now, cfg)
        tdays = trading_days(end, days + 1, cfg)        # one extra day for the first day's previous high/low
        start, test_days = tdays[0], set(tdays[1:])
        exit_by = parse_hhmm(cfg["session"].get("square_off_by", "15:10"))
        trades, skipped, total = [], {}, len(pick)
        for n, r in enumerate(pick.itertuples(index=False), 1):
            sym, ex = r.underlying, r.exchange or "NSE"
            _status(root, "running", f"Testing {sym} ({n} of {total}) on {len(test_days)} past trading days ...", n - 1, total)
            try:
                trades += _test_symbol(api, sym, ex, r.groww_symbol or f"{ex}-{sym}", int(r.lot_size or 1),
                                       start, end, test_days, exit_by, st, skipped,
                                       move_steps(cfg, bool(getattr(r, "is_index", False))))
            except Exception as e:
                if is_forbidden(e):
                    raise RuntimeError("Groww refused historical data. " + PLAN_HELP) from e
                log.warning("%s skipped: %s: %s", sym, type(e).__name__, e)
                skipped[sym] = f"{type(e).__name__}: {e}"
        paths = []
        for i, row in enumerate(trades):      # each priced alert's option candles, for the paper trading test
            row["id"] = i
            path = row.pop("path", None)
            if path:
                paths.append({"id": i, "path": json.dumps(path, separators=(",", ":"))})
        tr = pd.DataFrame(trades)
        meta = {"ran_at": now_ist().isoformat(), "from": min(test_days).isoformat(), "to": end.isoformat(),
                "days": len(test_days), "symbols": list(pick["underlying"]), "skipped": skipped,
                "api_calls": api.calls, "slippage_pct": st["slippage_pct"],
                "brokerage_per_order": st["brokerage_per_order"], "exit_by": exit_by.strftime("%H:%M")}
        store.save_tables({"alert_test_trades": tr, "alert_test_paths": pd.DataFrame(paths),
                           "alert_test_meta": pd.DataFrame([{"json": json.dumps(meta)}])})
        s = summarise(tr, cfg)
        msg = (f"Done: {s['alerts']} past alerts on {len(pick)} symbols over {len(test_days)} trading days "
               f"({meta['from']} to {meta['to']}). Win rate {s['win_rate']}%, average {s['avg_r']:+.2f}R after costs.")
        _status(root, "done", msg, total, total)
        log.info(msg)
        return {"meta": meta, "summary": s}
    except Exception as e:
        _status(root, "failed", str(e))
        log.error("Alert test failed: %s", e)
        raise


def _test_symbol(api, sym, ex, gsym, lot, start, end, test_days, exit_by, st, skipped, steps=()) -> list[dict]:
    under = candles_5m(api, ex, "CASH", gsym, start, end)
    if under.empty:
        skipped[sym] = "no past 5-minute candles from Groww"
        return []
    under["d"] = under["time"].dt.date
    by_day = {d: g.drop(columns="d").reset_index(drop=True) for d, g in under.groupby("d")}
    exp_cache: dict[tuple[int, int], list[date]] = {}
    con_cache: dict[date, list] = {}
    opt_cache: dict[tuple[str, date], pd.DataFrame] = {}

    def expiries(d: date) -> list[date]:
        out = []
        for y, m in {(d.year, d.month), ((d + timedelta(days=32)).year, (d + timedelta(days=32)).month)}:
            if (y, m) not in exp_cache:
                try:
                    resp = api("get_expiries", exchange=ex, underlying_symbol=sym, year=y, month=m) or {}
                    exp_cache[(y, m)] = [date.fromisoformat(str(x)[:10]) for x in resp.get("expiries", [])]
                except Exception as e:
                    log.warning("expiries %s %d-%02d unavailable: %s", sym, y, m, e)
                    exp_cache[(y, m)] = []
            out += exp_cache[(y, m)]
        return out

    def contracts(exp: date) -> list:
        if exp not in con_cache:
            try:
                resp = api("get_contracts", exchange=ex, underlying_symbol=sym, expiry_date=exp.isoformat()) or {}
                con_cache[exp] = [(g, *parse_contract(g)[1:]) for g in resp.get("contracts", []) if parse_contract(g)]
            except Exception as e:
                log.warning("contracts %s %s unavailable: %s", sym, exp, e)
                con_cache[exp] = []
        return con_cache[exp]

    def option_day(g: str, d: date) -> pd.DataFrame:
        if (g, d) not in opt_cache:
            try:
                opt_cache[(g, d)] = candles_5m(api, ex, "FNO", g, d, d)
            except Exception as e:
                log.warning("option candles %s %s unavailable: %s", g, d, e)
                opt_cache[(g, d)] = pd.DataFrame()
        return opt_cache[(g, d)]

    out, days_sorted = [], sorted(by_day)
    for i, d in enumerate(days_sorted):
        if d not in test_days or i == 0:
            continue
        prev = by_day[days_sorted[i - 1]]
        day = by_day[d]                          # (a late first candle: the detector itself skips the opening range)
        for b in replay_day(sym, day, float(prev["high"].max()), float(prev["low"].min()),
                            float(prev["close"].iloc[-1]), steps):
            out.append(_price_alert(b, sym, d, day, lot, exit_by, st, expiries, contracts, option_day))
    return out


def _price_alert(b, sym, d, day, lot, exit_by, st, expiries, contracts, option_day) -> dict:
    up = b.direction == "UP"
    side = "CE" if up else "PE"
    t = pd.Timestamp(b.time).tz_convert(IST) if pd.Timestamp(b.time).tzinfo else pd.Timestamp(b.time).tz_localize(IST)
    move = abs(b.close - b.stop_underlying)
    row = {"date": d.isoformat(), "time": t.isoformat(), "underlying": sym, "level": b.kind, "action": f"BUY {side}",
           "underlying_close": round(b.close, 2), "level_price": round(b.level, 2),
           "fail_level": round(b.stop_underlying, 2), "lot_size": lot, "option": None, "expiry": None,
           "entry": None, "stop_loss": None, "target": None, "exit": None, "exit_time": None, "result": None,
           "r_gross": None, "priced_with": "estimate"}
    exp = expiry_for(d, expiries(d))
    pick = pick_atm(contracts(exp), side, b.close) if exp else None
    opt = option_day(pick[0], d) if pick else pd.DataFrame()
    if not opt.empty:
        at = opt[(opt["time"] <= t) & (opt["time"] >= t - pd.Timedelta(minutes=10))]
        if not at.empty:
            entry = float(at.iloc[-1]["close"])
            sl = max(0.05, round(entry - DELTA * move, 2))
            target = round(entry + st["rr"] * (entry - sl), 2)
            px, when, why = simulate(opt, t, entry, sl, target, exit_by)
            after = opt[(opt["time"] > t) & (opt["time"].dt.time < exit_by)]
            if why == "stop-loss":            # the candle's low: a stop that slips can't sell below it
                hit = after[after["time"] == when]
                row["exit_low"] = round(float(hit.iloc[0]["low"]), 2) if not hit.empty else None
            row["path"] = [[int(pd.Timestamp(a).timestamp()), round(float(o), 2), round(float(h), 2), round(float(lo), 2),
                            round(float(c), 2)] for a, o, h, lo, c in
                           zip(after["time"], after["open"], after["high"], after["low"], after["close"])]
            row.update(option=pick[0], expiry=exp.isoformat(), entry=entry, stop_loss=sl, target=target,
                       exit=round(px, 2), exit_time=when.isoformat() if when is not None else None, result=why,
                       r_gross=round((px - entry) / (entry - sl), 3) if entry > sl else 0.0,
                       priced_with="option prices")
            return row
    r, why = simulate_underlying(day, t, up, b.close, b.stop_underlying, st["rr"], exit_by)
    row.update(result=why, r_gross=round(r, 3), option=pick[0] if pick else None,
               expiry=exp.isoformat() if exp else None)
    return row


# ---- results --------------------------------------------------------------------------------------------
def with_rupees(tr: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Lots, rupee P&L after slippage and charges, and net R, at the CURRENT risk settings. Fills as live: a stop
    hit inside a candle sells stop_slip_pct below the stop (never below that candle's low), and slippage is at
    least slippage_min_ticks ticks. `exit` becomes that sale price; `exit_hit` keeps the price the candles reached (stop, target, close)."""
    from .risk import lots_for_risk, slippage_for, stop_sell_price

    if tr.empty:
        return tr
    st = settings(cfg)
    slip0, stop_slip = st["slippage_pct"] / 100, st["stop_slip_pct"] / 100
    cap, risk_pct = cfg["capital"], cfg["risk"]["risk_per_trade_pct"]
    tr = tr.copy()
    lots, pnl, net_r, costs, exits = [], [], [], [], []
    for r in tr.itertuples(index=False):
        exits.append(getattr(r, "exit", None))
        if r.priced_with != "option prices" or not (r.entry and r.entry > (r.stop_loss or 0)):
            lots.append(None)
            pnl.append(None)
            costs.append(None)
            net_r.append(None if _nan(r.r_gross) else float(r.r_gross))     # estimates: before costs
            continue
        n = max(1, lots_for_risk(cap, risk_pct, r.entry, r.stop_loss, int(r.lot_size)))
        qty = n * int(r.lot_size)
        out = float(r.exit)
        if r.result == "stop-loss" and stop_slip > 0:
            low = getattr(r, "exit_low", None)
            out = stop_sell_price(float(r.stop_loss), stop_slip, None if _nan(low) else float(low))
            exits[-1] = out
        slip = slippage_for(float(r.entry), slip0, st["slippage_min_ticks"])
        buy, sell = r.entry * (1 + slip), out * (1 - slip)
        c = round_trip_costs(buy, sell, qty, st["brokerage_per_order"])
        p = (sell - buy) * qty - c
        lots.append(n)
        costs.append(round(c, 2))
        pnl.append(round(p, 2))
        net_r.append(round(p / ((r.entry - r.stop_loss) * qty), 3))
    extra = {"exit_hit": tr["exit"], "exit": exits} if "exit" in tr else {}
    return tr.assign(**extra, lots=lots, costs=costs, pnl=pnl, r_net=net_r)


def _nan(x) -> bool:
    try:
        return math.isnan(float(x))
    except (TypeError, ValueError):
        return True


def _group(df: pd.DataFrame, key) -> list[dict]:
    out = []
    for k, g in df.groupby(key, sort=False):
        r = g["r_net"].astype(float)
        out.append({"key": str(k), "alerts": int(len(g)), "win_rate": round(100 * float((r > 0).mean()), 1),
                    "avg_r": round(float(r.mean()), 2), "total_r": round(float(r.sum()), 1),
                    "pnl": round(float(pd.to_numeric(g["pnl"], errors="coerce").sum()), 0)})
    return sorted(out, key=lambda x: -x["alerts"])


def summarise(tr: pd.DataFrame, cfg: dict) -> dict:
    """Headline numbers. They use alerts priced with real option candles (after slippage and charges); only if
    Groww had no option prices at all do they fall back to the estimates (marked basis='estimate')."""
    empty = {"alerts": 0, "priced": 0, "estimated": 0, "basis": None, "win_rate": 0.0, "avg_r": 0.0,
             "total_r": 0.0, "pnl": None, "avg_pnl": None, "max_drawdown": None, "max_drawdown_r": 0.0,
             "profit_factor": None, "by_level": [], "by_side": [], "by_hour": [], "by_symbol": [], "by_result": [],
             "equity": [], "risk_per_trade": round(cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100)}
    if tr is None or tr.empty:
        return empty
    t = with_rupees(tr, cfg)
    t = t[t["r_net"].notna()].sort_values("time").reset_index(drop=True)
    if t.empty:
        return empty
    priced = t[t["priced_with"] == "option prices"]
    basis = "option prices" if len(priced) else "estimate"
    b = (priced if len(priced) else t).reset_index(drop=True)
    b = b.assign(hour=pd.to_datetime(b["time"], utc=True).dt.tz_convert(IST).dt.strftime("%H:00"))
    r = b["r_net"].astype(float)
    eq_r = r.cumsum()
    out = {**empty, "alerts": int(len(t)), "priced": int(len(priced)), "estimated": int(len(t) - len(priced)),
           "basis": basis, "tested": int(len(b)),
           "win_rate": round(100 * float((r > 0).mean()), 1), "avg_r": round(float(r.mean()), 2),
           "total_r": round(float(r.sum()), 1),
           "max_drawdown_r": round(float((eq_r.cummax().clip(lower=0) - eq_r).max()), 1),
           "by_level": _group(b, "level"), "by_side": _group(b, "action"),
           "by_hour": sorted(_group(b, "hour"), key=lambda x: x["key"]), "by_symbol": _group(b, "underlying"),
           "by_result": _group(b, "result")}
    if basis == "option prices":
        pnl = pd.to_numeric(b["pnl"], errors="coerce").fillna(0)
        eq = pnl.cumsum()
        wins, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
        out.update(pnl=round(float(pnl.sum()), 0), avg_pnl=round(float(pnl.mean()), 0),
                   max_drawdown=round(float((eq.cummax().clip(lower=0) - eq).max()), 0),
                   profit_factor=round(float(wins / losses), 2) if losses > 0 else None,
                   equity=[{"time": str(a), "value": round(float(v), 0)} for a, v in zip(b["time"], eq)])
    else:
        out["equity"] = [{"time": str(a), "value": round(float(v), 2)} for a, v in zip(b["time"], eq_r)]
    return out


def main(argv=None) -> None:
    import argparse

    from .config import ROOT

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, help="past trading days to test (default: config alert_test.days, 60)")
    ap.add_argument("--stocks", type=int, help="most-traded F&O stocks to include besides the indices (default 20)")
    ap.add_argument("--symbols", help="only these, comma-separated (e.g. NIFTY,BANKNIFTY)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    (ROOT / "data").mkdir(parents=True, exist_ok=True)
    try:
        out = run(days=a.days, stocks=a.stocks, symbols=a.symbols.split(",") if a.symbols else None)
    except Exception:
        sys.exit(1)
    if out:
        print(json.dumps(out["summary"], indent=1, default=str)[:3000])


if __name__ == "__main__":
    main()
