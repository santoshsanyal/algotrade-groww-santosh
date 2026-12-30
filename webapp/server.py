"""AlgoTrade web dashboard (FastAPI + a single-page app in webapp/static).

Run:  ./start.sh        (or: python -m webapp)
Opening the dashboard also starts the background collector (live prices, breakout alerts, next-day plan).
Signals only: nothing here places orders.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from algotrade import backend, config, logview, rule_lock
from algotrade.instruments import INDEX_NAMES
from algotrade.storage import Store
from algotrade.timeutil import is_market_open, is_trading_day, next_trading_day, now_ist, parse_hhmm
from webapp import phone

STATIC = Path(__file__).parent / "static"


def _apply_pending_if_due() -> dict | None:
    """Apply rule changes that waited for the market to close (see algotrade/rule_lock.py), and restart the
    collector so the paper trader and the alert cards use them."""
    try:
        applied = rule_lock.apply_if_due(config.load_config(), now_ist())
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if applied and backend.running_pid():
        backend.stop()
        backend.start()
    return applied


def _pending_loop() -> None:
    import time as _t

    while True:
        _t.sleep(60)
        _apply_pending_if_due()


@asynccontextmanager
async def lifespan(_app):
    if not os.environ.get("ALGOTRADE_NO_AUTOSTART"):
        _apply_pending_if_due()    # changes that waited for yesterday's close, if the app wasn't running then
        backend.start()   # opening the dashboard starts the collector (live prices, alerts, next-day plan)
        threading.Thread(target=_pending_loop, daemon=True, name="rule-lock").start()
    phone.start_if_on(_app)   # 📱 a second, code-protected listener for the user's phone, if they switched it on
    yield
    phone.stop()


app = FastAPI(title="AlgoTrade", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

_stores: dict[str, Store] = {}
_health: dict = {"running": False, "results": [], "finished": None}


# ---- helpers -------------------------------------------------------------------------
def cfg() -> dict:
    return config.load_config()


def store() -> Store:
    path = str(config.ROOT / cfg()["storage"]["sqlite_path"])
    if path not in _stores:
        _stores[path] = Store(path)
    return _stores[path]


def data_dir() -> Path:
    return config.ROOT / "data"


def clean(v):
    """JSON-safe values (NaN -> None, numpy -> python)."""
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    if v is pd.NaT:
        return None
    return v


def records(df: pd.DataFrame) -> list[dict]:
    if df is None or df.empty:
        return []
    return [clean(r) for r in df.to_dict("records")]


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def prep_status() -> dict:
    st = read_json(data_dir() / "prep_status.json")
    running = False
    if st.get("state") == "running" and backend._alive(int(st.get("pid") or 0)):
        try:
            running = (now_ist() - datetime.fromisoformat(st["updated"])).total_seconds() < 300
        except Exception:
            running = True
    st["running"] = running
    if st.get("state") == "running" and not running:
        st["state"], st["message"] = "stopped", "The plan builder stopped unexpectedly. See Logs, then build again."
    return st


def universe_view(c: dict) -> dict:
    """What the plan covers (switches in Settings)."""
    return {"exchange": c["universe"].get("exchange", "NSE"),
            "include_etfs": bool(c["shares"].get("include_etfs", False)),
            "include_sme": bool(c["shares"].get("include_sme", False)),
            "include_bse_indices": bool(c["universe"].get("include_bse_indices", False)),
            "commodities": bool(c["universe"].get("commodities", False))}


def settings_view(c: dict) -> dict:
    r = c["risk"]
    return {"capital": c["capital"], "risk_per_trade_pct": r["risk_per_trade_pct"],
            "max_trades_per_day": r.get("max_trades_per_day", 2), "max_open_positions": r.get("max_open_positions", 1),
            "daily_max_loss_pct": r["daily_max_loss_pct"],
            "risk_per_trade": round(c["capital"] * r["risk_per_trade_pct"] / 100),
            "daily_max_loss": round(c["capital"] * r["daily_max_loss_pct"] / 100),
            "min_price": c["shares"].get("min_price", 20), "min_turnover_cr": c["shares"].get("min_turnover_cr", 5),
            **universe_view(c)}


def fast_json(obj) -> Response:
    """Serialise with the standard library (much faster than FastAPI's encoder for a 2,000-row plan)."""
    return Response(json.dumps(clean(obj), separators=(",", ":"), allow_nan=False), media_type="application/json")


@app.get("/")
def index():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "today.js", "style.css"):      # a new version of the app never runs with an old cached script
        html = html.replace(f"/static/{name}", f"/static/{name}?v={int((STATIC / name).stat().st_mtime)}")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


# ---- status ----------------------------------------------------------------------------
def session_view(c: dict, now: datetime) -> dict:
    """Today's trading hours and the next session, so the Today screen can say what to do now (display only)."""
    s, today = c["session"], now.date()
    trading = is_trading_day(today, c)
    ahead = trading and now.time() <= parse_hhmm(s["market_close"])
    return {"trading_day": trading, "next": (today if ahead else next_trading_day(today, c)).isoformat(),
            "open": s["market_open"], "alerts_from": "09:30", "alerts_until": s.get("no_new_trades_after", "14:45"),
            "exit_by": s.get("square_off_by", "15:10"), "close": s["market_close"]}


def _paper_events(s: Store, day: str) -> list[dict]:
    """Today's paper trade moments (taken, half booked, stop to break-even, closed) for the popups."""
    from algotrade import paper
    try:
        return paper.events(s, day)
    except (OSError, ValueError, TypeError, KeyError):
        return []


@app.get("/api/status")
def status():
    _apply_pending_if_due()
    c = cfg()
    s = store()
    meta = s.query("SELECT * FROM plan_meta ORDER BY plan_date DESC LIMIT 1")
    pid = backend.running_pid()
    cstate = read_json(data_dir() / "collector_state.json") if pid else {}
    last = logview.load({"Collector": backend.LOG}, max_lines=60)
    now = now_ist()
    al = s.query("SELECT COUNT(*) AS n, MAX(time) AS last FROM signals WHERE time >= ?", (now.date().isoformat(),))
    latest = s.query("SELECT underlying, action, trading_symbol, entry, time FROM signals WHERE time >= ? "
                     "ORDER BY time DESC LIMIT 1", (now.date().isoformat(),))
    early = ((_live_prices_file(now.date()) or {}).get("early") or {}) if pid else {}
    pp = s.query("SELECT COUNT(*) AS n, MAX(id) AS last, SUM(status='open') AS open FROM paper_trades "
                 "WHERE day=? AND status != 'skipped'", (now.date().isoformat(),))
    last_p = s.query("SELECT id, underlying, option, status, reason, pnl FROM paper_trades WHERE status != 'skipped' "
                     "ORDER BY id DESC LIMIT 1")
    return clean({
        "now": now.isoformat(), "market_open": is_market_open(c, now), "session": session_view(c, now),
        "collector": {"running": bool(pid), "pid": pid, **cstate},
        "plan": {**prep_status(), "plan_date": meta["plan_date"].iloc[0] if not meta.empty else None,
                 "built_at": meta["built_at"].iloc[0] if not meta.empty else None},
        "alerts": {"today": int(al["n"].iloc[0]) if not al.empty else 0,
                   "last": records(latest)[0] if not latest.empty else None},
        "early": {"session": early.get("session"), "flagged": early.get("flagged") or []},
        "paper": {"today": int(pp["n"].iloc[0] or 0), "open": int(pp["open"].iloc[0] or 0),
                  "last": records(last_p)[0] if not last_p.empty else None,
                  "events": _paper_events(s, now.date().isoformat())},
        "settings": settings_view(c),
        "pending": rule_lock.view(c),
        "last_log": last.iloc[0].to_dict() if not last.empty else None,
    })


# ---- next-day plan -------------------------------------------------------------------------
_spark_cache: dict = {}


def _sparks(s: Store, built_at, n: int = 30) -> dict[str, list[float]]:
    """Last n daily closes per symbol, for the cards' mini charts (cached per plan build)."""
    key = (id(s), built_at)
    if key in _spark_cache:
        return _spark_cache[key]
    since = (now_ist().date() - pd.Timedelta(days=75)).isoformat()
    df = s.query("SELECT symbol, close FROM daily_candles WHERE date >= ? ORDER BY symbol, date", (since,))
    out = {k: [round(float(x), 2) for x in g["close"].tail(n)] for k, g in df.groupby("symbol", sort=False)}
    _spark_cache.clear()
    _spark_cache[key] = out
    return out


def _visible(fno: pd.DataFrame, shares: pd.DataFrame, com: pd.DataFrame, c: dict):
    """Apply the current Settings switches to a saved plan (switching something off hides it at once;
    switching something on needs a rebuild to download it)."""
    u = universe_view(c)
    if not u["include_bse_indices"] and not fno.empty and "underlying" in fno:
        fno = fno[~fno["underlying"].isin(["SENSEX", "BANKEX"])]
    if not shares.empty:
        if not u["include_etfs"] and "type" in shares:
            shares = shares[shares["type"] != "ETF"]
        if not u["include_sme"] and "sme" in shares:
            shares = shares[~shares["sme"].fillna(False).astype(bool)]
    if not u["commodities"]:
        com = pd.DataFrame()
    return fno, shares, com


@app.get("/api/plan")
def plan():
    from algotrade.prep import resize_plan

    c = cfg()
    s = store()
    pdate, built, fno, shares, track = s.latest_plan()
    fno, shares = resize_plan(fno, shares, c)
    n_fno, n_stock = len(fno), int((shares["type"] != "ETF").sum()) if "type" in shares else len(shares)
    fno, shares, com = _visible(fno, shares, s.plan_table("plan_commodities"), c)
    hidden = {"fno": n_fno - len(fno),          # switched off in Settings since the build (SENSEX, SME ...)
              "stocks": n_stock - (int((shares["type"] != "ETF").sum()) if "type" in shares else len(shares))}
    mood = s.latest_mood()
    sp = _sparks(s, built)
    f = records(fno)
    for r in f:
        r["spark"] = sp.get(r["underlying"], [])
        r["is_index"] = r["underlying"] in INDEX_NAMES
    sh = records(shares)
    for r in sh:
        r["spark"] = sp.get(r["symbol"], [])
    sk = s.plan_table("plan_skips")
    skips = records(sk[["symbol", "stage", "reason"]]) if not sk.empty else []
    return fast_json({"plan_date": pdate, "built_at": built, "mood": mood, "fno": f, "shares": sh,
                      "commodities": records(com), "track": records(track), "settings": settings_view(c),
                      "universe": universe_view(c), "skips": skips, "hidden": hidden,
                      "backtest_days": c["shares"]["backtest_days"]})


@app.post("/api/plan/build")
def build_plan():
    st = prep_status()
    if st.get("running"):
        return {"started": False, "message": "A plan build is already running."}
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "prep.log", "w") as out:
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.prep"], cwd=str(config.CODE),
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    (d / "prep_status.json").write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid,
                                                    "updated": now_ist().isoformat()}))
    return {"started": True, "pid": p.pid}


# ---- live alerts tested on past data -----------------------------------------------------------
@app.get("/api/alert-test")
def alert_test(limit: int = 3000):
    from algotrade import backtest_alerts as bt

    c = cfg()
    s = store()
    st = bt.read_status(config.ROOT)
    tr = s.plan_table("alert_test_trades")
    meta_t = s.plan_table("alert_test_meta")
    meta = json.loads(meta_t["json"].iloc[0]) if not meta_t.empty else None
    trades = bt.with_rupees(tr, c) if not tr.empty else tr
    if not trades.empty:
        trades = trades.sort_values("time", ascending=False).head(max(1, min(limit, 5000)))
    return fast_json({"status": st, "meta": meta, "summary": bt.summarise(tr, c), "trades": records(trades),
                      "trades_total": int(len(tr)),
                      "settings": bt.settings(c), "plan_running": prep_status().get("running", False)})


class AlertTestRun(BaseModel):
    days: int = Field(60, ge=5, le=250)
    stocks: int = Field(20, ge=0, le=250)


@app.post("/api/alert-test/run")
def alert_test_run(r: Optional[AlertTestRun] = None):
    from algotrade import backtest_alerts as bt

    r = r or AlertTestRun()
    if bt.read_status(config.ROOT).get("running"):
        return {"started": False, "message": "The test is already running."}
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "alert_test.log", "w") as out:
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.backtest_alerts", "--days", str(r.days),
                              "--stocks", str(r.stocks)], cwd=str(config.CODE), stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
    (d / bt.STATUS_FILE).write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid,
                                                "updated": now_ist().isoformat()}))
    return {"started": True, "pid": p.pid}


# ---- paper trading (simulated trades on the alerts: never sends an order) -------------------------------
@app.get("/api/paper")
def paper_account():
    from algotrade import paper

    c = cfg()
    return fast_json({**paper.account_view(store(), c, now_ist()), "pending": rule_lock.view(c)})


@app.get("/api/paper/test")
def paper_test():
    from algotrade import backtest_alerts as bt
    from algotrade import paper

    out = paper.paper_test(store(), cfg())
    return fast_json({**out, "status": bt.read_status(config.ROOT), "plan_running": prep_status().get("running", False)})


class PaperSettings(BaseModel):
    paper_enabled: Optional[bool] = None
    paper_levels: Optional[List[str]] = None
    paper_use_track_record: Optional[bool] = None
    paper_last_entry: Optional[str] = None
    paper_stop_after_losses: Optional[int] = Field(None, ge=0, le=20)
    paper_again_after_win: Optional[bool] = None
    paper_breakeven_at_r: Optional[float] = Field(None, ge=0, le=10)
    paper_book_half: Optional[bool] = None
    paper_trail_r: Optional[float] = Field(None, ge=0, le=10)
    paper_target_r: Optional[float] = Field(None, ge=0.5, le=10)
    paper_protect_rupees: Optional[float] = Field(None, ge=0, le=10_000_000)
    paper_profit_rupees: Optional[float] = Field(None, ge=0, le=10_000_000)
    paper_max_cost_r: Optional[float] = Field(None, gt=0, le=5)
    paper_max_lots: Optional[int] = Field(None, ge=0, le=500)
    paper_gap_allowance_r: Optional[float] = Field(None, ge=0, le=5)
    max_trades_per_day: Optional[int] = Field(None, ge=1, le=50)
    max_open_positions: Optional[int] = Field(None, ge=1, le=20)


PAPER_KEYS = ("paper_enabled", "paper_levels", "paper_use_track_record", "paper_last_entry", "paper_stop_after_losses",
              "paper_breakeven_at_r", "paper_book_half", "paper_trail_r", "paper_target_r", "max_trades_per_day",
              "max_open_positions", "paper_max_cost_r", "paper_max_lots", "paper_gap_allowance_r",
              "paper_again_after_win", "paper_protect_rupees", "paper_profit_rupees")


@app.post("/api/paper/settings")
def save_paper_settings(s: PaperSettings):
    from algotrade import paper

    vals = {k: getattr(s, k) for k in PAPER_KEYS if getattr(s, k) is not None}
    if "paper_last_entry" in vals:
        try:
            vals["paper_last_entry"] = config._hhmm(vals["paper_last_entry"])
        except (ValueError, TypeError):
            raise HTTPException(400, "Last entry time must look like 14:30.")
    before = cfg()
    lock = rule_lock.save(before, vals, now_ist())   # mid-day: what adds risk waits for the close
    restarted = False
    if cfg() != before and backend.running_pid():   # the collector reads the rules at start
        backend.stop()
        backend.start()
        restarted = True
    c = cfg()
    return {"saved": True, "restarted": restarted, "settings": paper.paper_settings(c),
            "rules": paper.describe(paper.rules_from(c)), "applied": lock["applied"], "held": lock["held"],
            "pending": rule_lock.view(c)}


# ---- early mover score tested on past days ------------------------------------------------------
@app.get("/api/early-test")
def early_test(limit: int = 2000):
    from algotrade import backtest_early as be
    from algotrade import early

    s = store()
    meta_t = s.plan_table("early_test_meta")
    meta = json.loads(meta_t["json"].iloc[0]) if not meta_t.empty else None
    rows = s.plan_table("early_test_rows")
    flags = rows[rows["flag"].astype(bool)] if not rows.empty and "flag" in rows else pd.DataFrame()
    if not flags.empty:
        flags = flags.sort_values(["date", "checkpoint", "score"], ascending=[False, True, False])
        flags = flags.drop_duplicates(["date", "symbol"]).head(max(1, min(limit, 5000)))
    return fast_json({"status": be.read_status(config.ROOT), "meta": meta, "flags": records(flags),
                      "rule": {"score": early.FLAG_SCORE, "min_move": early.FLAG_MIN_MOVE,
                               "max_move": early.FLAG_MAX_MOVE, "weights": early.WEIGHTS},
                      "plan_running": prep_status().get("running", False),
                      "has_download": (data_dir() / be.CACHE_FILE).exists()})


class EarlyTestRun(BaseModel):
    days: int = Field(60, ge=10, le=120)
    reuse: bool = False          # score the last download again (no Groww calls)


@app.post("/api/early-test/run")
def early_test_run(r: Optional[EarlyTestRun] = None):
    from algotrade import backtest_early as be

    r = r or EarlyTestRun()
    if be.read_status(config.ROOT).get("running"):
        return {"started": False, "message": "The test is already running."}
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "early_test.log", "w") as out:
        args = ["--reuse"] if r.reuse and (d / be.CACHE_FILE).exists() else ["--days", str(r.days)]
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.backtest_early", *args],
                             cwd=str(config.CODE), stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    (d / be.STATUS_FILE).write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid,
                                                "updated": now_ist().isoformat()}))
    return {"started": True, "pid": p.pid}


# ---- the 23 classic strategies (algo-strategies/, run after each plan build) --------------------
def _strategy_tables(s: Store) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    sig, summ, meta = (s.plan_table(n) for n in ("plan_strategy_signals", "plan_strategy_summary",
                                                 "plan_strategy_meta"))
    return sig, summ, (records(meta)[0] if not meta.empty else {})


@app.get("/api/strategies")
def strategies():
    from algotrade.strategy_scan import settings as strat_settings

    s = store()
    pdate, built, *_ = s.latest_plan()
    sig, summ, meta = _strategy_tables(s)
    fresh = []
    if not sig.empty:
        agree = sig.groupby("symbol").agg(long_count=("position", "sum"), tested=("strategy", "size"))
        f = sig[sig["signal"] != 0].join(agree, on="symbol")
        f = f.sort_values(["signal", "total_return"], ascending=[False, False])
        fresh = records(f)
    st = strat_settings(cfg())
    return fast_json({"plan_date": pdate, "built_at": built, "meta": meta, "fresh": fresh,
                      "summary": records(summ.sort_values("number")) if not summ.empty else [],
                      "enabled": bool(st["enabled"]), "universe": st["universe"]})


# ---- one symbol (drill-down) ------------------------------------------------------------------
@app.get("/api/symbol/{sym}")
def symbol(sym: str):
    from algotrade import indicators as ind
    from algotrade.analysis import analyse
    from algotrade.prep import resize_plan

    sym = sym.upper()
    s = store()
    c = cfg()
    daily = s.load_daily(sym)
    if daily.empty:
        daily = s.load_daily("MCX:" + sym)     # commodities
    out: dict = {"symbol": sym, "daily": [], "analysis": None}
    if not daily.empty:
        d = daily.tail(260).copy()
        e20 = ind.ema(daily["close"], 20).tail(260)
        e50 = ind.ema(daily["close"], 50).tail(260)
        out["daily"] = [{"time": t.strftime("%Y-%m-%d"), "open": o, "high": h, "low": l, "close": cl,
                         "volume": v, "ema20": a, "ema50": b}
                        for t, o, h, l, cl, v, a, b in zip(d["time"], d["open"], d["high"], d["low"], d["close"],
                                                            d["volume"], e20, e50)]
        bench = s.load_daily("NIFTY") if sym != "NIFTY" else None
        try:
            a = analyse(daily, bench if bench is not None and not bench.empty else None)
        except Exception:
            a = None
        out["analysis"] = a
    _, _, fno, shares, _ = s.latest_plan()
    fno, shares = resize_plan(fno, shares, c)
    if not fno.empty and (fno["underlying"] == sym).any():
        out["fno"] = records(fno[fno["underlying"] == sym])[0]
    if not shares.empty and (shares["symbol"] == sym).any():
        out["share"] = records(shares[shares["symbol"] == sym])[0]
    com = s.plan_table("plan_commodities")
    if not com.empty and (com["commodity"] == sym).any():
        out["commodity"] = records(com[com["commodity"] == sym])[0]
    cs = s.query("SELECT * FROM chain_summary WHERE underlying=? ORDER BY ts DESC LIMIT 1", (sym,))
    out["chain_summary"] = records(cs)[0] if not cs.empty else None
    cr = s.query("SELECT strike, side, trading_symbol, ltp, oi, volume, delta, iv, expiry, ts FROM chain_rows "
                 "WHERE underlying=? AND ts=(SELECT MAX(ts) FROM chain_rows WHERE underlying=?) ORDER BY strike",
                 (sym, sym))
    out["chain"] = records(cr)
    # 1-minute candles of today's session, or of the latest earlier session when today has none yet
    last = s.query("SELECT MAX(start) AS m FROM candles_1m WHERE symbol=?", (sym,))
    lv = last["m"].iloc[0] if not last.empty else None
    day = str(lv)[:10] if lv else now_ist().date().isoformat()
    m1 = s.query("SELECT start, open, high, low, close FROM candles_1m WHERE symbol=? AND start >= ? "
                 "ORDER BY start", (sym, day))
    out["intraday"] = records(m1)
    out["intraday_session"] = day
    out["intraday_is_today"] = day == now_ist().date().isoformat()
    sig = s.query("SELECT * FROM signals WHERE underlying=? ORDER BY time DESC LIMIT 20", (sym,))
    out["signals"] = records(sig)
    sk = s.plan_table("plan_skips")
    if not sk.empty and "symbol" in sk and (sk["symbol"] == sym).any():
        out["skip"] = records(sk[sk["symbol"] == sym][["stage", "reason"]])[0]
    sg, _, smeta = _strategy_tables(s)
    if not sg.empty and (sg["symbol"] == sym).any():
        out["strategies"] = records(sg[sg["symbol"] == sym].sort_values("number"))
        out["strategies_meta"] = smeta
    if not (out["daily"] or out.get("fno") or out.get("share") or out.get("commodity") or out["chain"]):
        why = out.get("skip", {}).get("reason")
        raise HTTPException(404, f"{sym} is not in the plan: {why}." if why else
                            f"No data for {sym}. It isn't an NSE stock or F&O symbol in Groww's list, or the plan "
                            "hasn't been built since it was listed.")
    return clean(out)


# ---- live market ----------------------------------------------------------------------------
def _session_day(s: Store, today: date, market_open: bool) -> date:
    """The session the Live page shows: today while the market is open or once today has data; otherwise the
    latest earlier session that has data (so evenings, weekends and early mornings show the last session)."""
    if market_open:
        return today
    nxt = (today + timedelta(days=1)).isoformat()
    m = s.query("SELECT MAX(x) AS m FROM (SELECT MAX(start) AS x FROM candles_1m WHERE start < ? "
                "UNION ALL SELECT MAX(time) AS x FROM signals WHERE time < ?)", (nxt, nxt))
    v = m["m"].iloc[0] if not m.empty else None
    try:
        return date.fromisoformat(str(v)[:10]) if v else today
    except ValueError:
        return today


def _live_prices_file(day: date) -> dict | None:
    """data/live_prices.json from the collector (rewritten every 2 s), if it is for the session being shown."""
    try:
        d = json.loads((data_dir() / "live_prices.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("session") != day.isoformat() or not isinstance(d.get("rows"), list):
        return None
    return d


@app.get("/api/live")
def live():
    s = store()
    now = now_ist()
    open_ = is_market_open(cfg(), now)
    day = _session_day(s, now.date(), open_)
    lo, hi = day.isoformat(), (day + timedelta(days=1)).isoformat()
    sig = s.query("SELECT * FROM signals WHERE time >= ? AND time < ? ORDER BY time DESC", (lo, hi))
    latest = s.query("SELECT * FROM chain_summary WHERE rowid IN "
                     "(SELECT MAX(rowid) FROM chain_summary WHERE ts >= ? AND ts < ? GROUP BY underlying)", (lo, hi))
    live_px = _live_prices_file(day)
    if live_px is not None:          # the collector's real-time prices, change measured from yesterday's close
        return {"market_open": open_, "session": lo, "is_today": day == now.date(), "signals": records(sig),
                "scanner": records(latest), "prices": clean(live_px["rows"]), "prices_basis": "prev_close",
                "prices_updated": live_px.get("updated"), "early": clean(live_px.get("early"))}
    px = s.query("SELECT l.symbol, l.close, l.start, f.open FROM "
                 "(SELECT c.symbol, c.close, c.start FROM candles_1m c JOIN (SELECT symbol, MAX(start) AS s FROM candles_1m "
                 "  WHERE start >= ? AND start < ? GROUP BY symbol) m ON c.symbol = m.symbol AND c.start = m.s) l JOIN "
                 "(SELECT c.symbol, c.open FROM candles_1m c JOIN (SELECT symbol, MIN(start) AS s FROM candles_1m "
                 "  WHERE start >= ? AND start < ? GROUP BY symbol) m ON c.symbol = m.symbol AND c.start = m.s) f "
                 "ON l.symbol = f.symbol", (lo, hi, lo, hi))
    if not px.empty:
        px["change_pct"] = (px["close"] / px["open"] - 1) * 100
        px = px.rename(columns={"close": "ltp"})
    return {"market_open": open_, "session": lo, "is_today": day == now.date(), "signals": records(sig),
            "scanner": records(latest), "prices": records(px), "prices_basis": "open", "prices_updated": None}


# ---- logs --------------------------------------------------------------------------------------
@app.get("/api/logs")
def logs(limit: int = 400):
    df = logview.load({"Collector": backend.LOG, "Plan builder": data_dir() / "prep.log",
                       "Alert test": data_dir() / "alert_test.log", "Early mover test": data_dir() / "early_test.log"})
    return {"rows": records(df.head(max(1, min(limit, 3000))))}


# ---- settings / collector ---------------------------------------------------------------------
class Settings(BaseModel):
    capital: float = Field(gt=0, le=1e12)
    risk_per_trade_pct: float = Field(gt=0, le=100)
    daily_max_loss_pct: float = Field(gt=0, le=100)
    include_etfs: Optional[bool] = None
    include_sme: Optional[bool] = None
    include_bse_indices: Optional[bool] = None
    commodities: Optional[bool] = None


UNIVERSE_KEYS = ("include_etfs", "include_sme", "include_bse_indices", "commodities")


@app.post("/api/settings")
def save_settings(s: Settings):
    saved = cfg()
    before = universe_view(saved)
    toggles = {k: getattr(s, k) for k in UNIVERSE_KEYS if getattr(s, k) is not None}
    vals = {"capital": s.capital, "risk_per_trade_pct": s.risk_per_trade_pct, "daily_max_loss_pct": s.daily_max_loss_pct,
            **toggles}
    lock = rule_lock.save(saved, vals, now_ist())   # mid-day: a bigger risk waits for the close
    after = universe_view(cfg())
    added = [k for k in UNIVERSE_KEYS if after[k] and not before[k]]
    restarted = False
    if cfg() != saved and backend.running_pid():   # live alerts and the F&O list read them at start
        backend.stop()
        backend.start()
        restarted = True
    c = cfg()
    return {"saved": True, "restarted": restarted, "settings": settings_view(c),
            "universe_changed": before != after, "needs_rebuild": bool(added), "applied": lock["applied"],
            "held": lock["held"], "pending": rule_lock.view(c)}


@app.post("/api/settings/pending/cancel")
def cancel_pending():
    """Drop the rule changes that are waiting for the market to close."""
    return {"cancelled": rule_lock.cancel(), "pending": None}


@app.post("/api/collector/{action}")
def collector(action: str):
    if action not in ("start", "stop", "restart"):
        raise HTTPException(400, "action must be start, stop or restart")
    if action in ("stop", "restart"):
        backend.stop()
    if action in ("start", "restart"):
        backend.start()
    return {"running": bool(backend.running_pid())}


# ---- 📱 phone access (webapp/phone.py): managed on this computer only ---------------------------
def _this_computer(request: Request) -> None:
    """Refuse phones, other computers and other websites open in this computer's browser."""
    local = ("localhost", "127.0.0.1", "::1")
    origin = request.headers.get("origin")
    if request.scope.get("phone") or request.url.hostname not in local or (origin and urlsplit(origin).hostname not in local):
        raise HTTPException(403, "Phone access is managed on the computer AlgoTrade runs on, at http://localhost.")


class PhoneSwitch(BaseModel):
    on: bool


@app.get("/api/phone", dependencies=[Depends(_this_computer)])
def phone_view():
    return phone.view()


@app.post("/api/phone", dependencies=[Depends(_this_computer)])
def phone_switch(s: PhoneSwitch):
    return phone.switch(app, s.on)


@app.post("/api/phone/code", dependencies=[Depends(_this_computer)])
def phone_code():
    phone.new_code()
    return phone.view()


@app.post("/api/phone/remove/{device_id}", dependencies=[Depends(_this_computer)])
def phone_remove(device_id: str):
    phone.remove(device_id)
    return phone.view()


# ---- health check --------------------------------------------------------------------------------
def _run_health(groww=None):
    from algotrade.health import run_checks

    try:
        _health["results"] = run_checks(groww)
    except Exception as e:
        _health["results"] = [{"name": "Health check", "status": "fail", "detail": f"{type(e).__name__}: {e}", "fix": ""}]
    _health["finished"] = now_ist().isoformat()
    _health["running"] = False


@app.post("/api/health")
def start_health():
    if not _health["running"]:
        _health.update(running=True, results=[])
        threading.Thread(target=_run_health, daemon=True).start()
    return _health


@app.get("/api/health")
def get_health():
    return _health


@app.get("/api/diagnose")
def diagnose(live: bool = True):
    from algotrade.diagnose import report

    return {"text": report(store=store(), cfg=cfg(), live=live)}


@app.get("/api/glossary")
def glossary():
    from webapp.glossary import GLOSSARY, GRADE_TEXT

    return {"glossary": GLOSSARY, "grades": GRADE_TEXT}


@app.exception_handler(Exception)
def _errors(request, exc):   # plain message instead of a stack trace in the browser
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)
