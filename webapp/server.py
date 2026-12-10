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
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from algotrade import backend, config, logview
from algotrade.instruments import INDEX_NAMES
from algotrade.storage import Store
from algotrade.timeutil import is_market_open, now_ist

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app):
    if not os.environ.get("ALGOTRADE_NO_AUTOSTART"):
        backend.start()   # opening the dashboard starts the collector (live prices, alerts, next-day plan)
    yield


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
    if isinstance(v, (pd.Timestamp, datetime)):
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


def settings_view(c: dict) -> dict:
    r = c["risk"]
    return {"capital": c["capital"], "risk_per_trade_pct": r["risk_per_trade_pct"],
            "daily_max_loss_pct": r["daily_max_loss_pct"],
            "risk_per_trade": round(c["capital"] * r["risk_per_trade_pct"] / 100),
            "daily_max_loss": round(c["capital"] * r["daily_max_loss_pct"] / 100)}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


# ---- status ----------------------------------------------------------------------------
@app.get("/api/status")
def status():
    c = cfg()
    s = store()
    meta = s.query("SELECT * FROM plan_meta ORDER BY plan_date DESC LIMIT 1")
    pid = backend.running_pid()
    cstate = read_json(data_dir() / "collector_state.json") if pid else {}
    last = logview.load({"Collector": backend.LOG}, max_lines=60)
    return clean({
        "now": now_ist().isoformat(), "market_open": is_market_open(c),
        "collector": {"running": bool(pid), "pid": pid, **cstate},
        "plan": {**prep_status(), "plan_date": meta["plan_date"].iloc[0] if not meta.empty else None,
                 "built_at": meta["built_at"].iloc[0] if not meta.empty else None},
        "settings": settings_view(c),
        "last_log": last.iloc[0].to_dict() if not last.empty else None,
    })


# ---- next-day plan -------------------------------------------------------------------------
def _sparks(s: Store, symbols: list[str], n: int = 40) -> dict[str, list[float]]:
    if not symbols:
        return {}
    df = s.query("SELECT symbol, date, close FROM daily_candles WHERE date >= date('now', '-90 days') ORDER BY date")
    df = df[df["symbol"].isin(set(symbols))]
    return {k: [round(float(x), 2) for x in g["close"].tail(n)] for k, g in df.groupby("symbol")}


@app.get("/api/plan")
def plan():
    from algotrade.prep import resize_plan

    c = cfg()
    s = store()
    pdate, built, fno, shares, track = s.latest_plan()
    fno, shares = resize_plan(fno, shares, c)
    com = s.plan_table("plan_commodities")
    mood = s.latest_mood()
    syms = list(fno.get("underlying", [])) + list(shares.get("symbol", []))
    sp = _sparks(s, syms)
    f = records(fno)
    for r in f:
        r["spark"] = sp.get(r["underlying"], [])
        r["is_index"] = r["underlying"] in INDEX_NAMES
    sh = records(shares)
    for r in sh:
        r["spark"] = sp.get(r["symbol"], [])
    return {"plan_date": pdate, "built_at": built, "mood": clean(mood), "fno": f, "shares": sh,
            "commodities": records(com), "track": records(track), "settings": settings_view(c),
            "backtest_days": c["shares"]["backtest_days"]}


@app.post("/api/plan/build")
def build_plan():
    st = prep_status()
    if st.get("running"):
        return {"started": False, "message": "A plan build is already running."}
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.prep"], cwd=str(config.CODE),
                         stdout=open(d / "prep.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
    (d / "prep_status.json").write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid,
                                                    "updated": now_ist().isoformat()}))
    return {"started": True, "pid": p.pid}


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
    today = now_ist().date().isoformat()
    m1 = s.query("SELECT start, open, high, low, close FROM candles_1m WHERE symbol=? AND substr(start,1,10)=? "
                 "ORDER BY start", (sym, today))
    out["intraday"] = records(m1)
    sig = s.query("SELECT * FROM signals WHERE underlying=? ORDER BY time DESC LIMIT 20", (sym,))
    out["signals"] = records(sig)
    if not (out["daily"] or out.get("fno") or out.get("share") or out.get("commodity") or out["chain"]):
        raise HTTPException(404, f"No data for {sym} yet.")
    return clean(out)


# ---- live market ----------------------------------------------------------------------------
@app.get("/api/live")
def live():
    s = store()
    today = now_ist().date().isoformat()
    sig = s.query("SELECT * FROM signals WHERE substr(time,1,10)=? ORDER BY time DESC", (today,))
    latest = s.query("SELECT * FROM chain_summary WHERE rowid IN "
                     "(SELECT MAX(rowid) FROM chain_summary WHERE substr(ts,1,10)=? GROUP BY underlying)", (today,))
    last_px = s.query("SELECT symbol, close, start FROM candles_1m WHERE rowid IN "
                      "(SELECT MAX(rowid) FROM candles_1m WHERE substr(start,1,10)=? GROUP BY symbol)", (today,))
    first_px = s.query("SELECT symbol, open FROM candles_1m WHERE rowid IN "
                       "(SELECT MIN(rowid) FROM candles_1m WHERE substr(start,1,10)=? GROUP BY symbol)", (today,))
    px = last_px.merge(first_px, on="symbol", how="left") if not last_px.empty else last_px
    if not px.empty:
        px["change_pct"] = (px["close"] / px["open"] - 1) * 100
    return {"market_open": is_market_open(cfg()), "signals": records(sig), "scanner": records(latest),
            "prices": records(px)}


# ---- logs --------------------------------------------------------------------------------------
@app.get("/api/logs")
def logs(limit: int = 400):
    df = logview.load({"Collector": backend.LOG, "Plan builder": data_dir() / "prep.log"})
    return {"rows": records(df.head(max(1, min(limit, 3000))))}


# ---- settings / collector ---------------------------------------------------------------------
class Settings(BaseModel):
    capital: float = Field(gt=0)
    risk_per_trade_pct: float = Field(gt=0, le=100)
    daily_max_loss_pct: float = Field(gt=0, le=100)


@app.post("/api/settings")
def save_settings(s: Settings):
    config.save_settings(s.capital, s.risk_per_trade_pct, s.daily_max_loss_pct)
    restarted = False
    if backend.running_pid():   # live alerts read the settings at start
        backend.stop()
        backend.start()
        restarted = True
    return {"saved": True, "restarted": restarted, "settings": settings_view(cfg())}


@app.post("/api/collector/{action}")
def collector(action: str):
    if action not in ("start", "stop", "restart"):
        raise HTTPException(400, "action must be start, stop or restart")
    if action in ("stop", "restart"):
        backend.stop()
    if action in ("start", "restart"):
        backend.start()
    return {"running": bool(backend.running_pid())}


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
