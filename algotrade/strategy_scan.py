"""The 23 classic indicator strategies (the algo-strategies/ package) run on the plan's daily candles.

After each plan build, every strategy is run on each symbol's stored daily candles (no extra Groww calls). For each
symbol and strategy this records the signal at the last close (buy, sell or nothing), whether the strategy is in a
long position and since when, and how it did on that symbol's own history: trades, win rate and return after
costs, next to simply holding the stock. A per-strategy summary says which strategies have worked across the
symbols lately.

Guidance only, like the rest of the tool: nothing here places orders. The strategies are long-only (a sell means
exit / stay out, not short) and the backtest buys at the open after a signal, which is when you could act on a
signal seen after the close. The history is short (the plan keeps about 6-12 months of daily candles), so the
results are a rough guide, not proof.
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("strategies")

PKG_SRC = Path(__file__).resolve().parent.parent / "algo-strategies" / "src"
TABLES = ("plan_strategy_signals", "plan_strategy_summary", "plan_strategy_meta")
DEFAULTS = {
    "enabled": True,
    "universe": "fno",       # fno = F&O stocks and indices (~40 s); all = every rated symbol (several minutes)
    "commission_bps": 15,    # per side: brokerage, STT, exchange fees, stamp duty and GST on delivery, roughly
    "slippage_bps": 5,       # per side: a slightly worse fill than the open
    "warmup_bars": 60,       # days used only to warm up the indicators before the test starts
    "min_bars": 100,         # symbols with less daily history are left out
}


def settings(cfg: dict | None) -> dict:
    return {**DEFAULTS, **((cfg or {}).get("strategies") or {})}


def package():
    """The algo_strategies package: installed (pip install -e algo-strategies) or straight from the repo folder."""
    try:
        import algo_strategies  # noqa: F401
    except ImportError:
        if str(PKG_SRC) not in sys.path:
            sys.path.insert(0, str(PKG_SRC))
    from algo_strategies import backtest as bt
    from algo_strategies import strategies as st

    return st, bt


def to_frame(daily: pd.DataFrame) -> pd.DataFrame:
    """Store.load_daily() output -> the package's shape: a tz-naive date index and float OHLCV columns."""
    df = daily.copy()
    t = pd.to_datetime(df["time"])
    if getattr(t.dt, "tz", None) is not None:
        t = t.dt.tz_localize(None)
    df.index = pd.DatetimeIndex(t.dt.normalize(), name="datetime")
    cols = ["open", "high", "low", "close", "volume"]
    out = df.reindex(columns=cols).astype(float)
    out["open_est"] = df["open_est"].fillna(False).astype(bool) if "open_est" in df else False
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out.dropna(subset=["high", "low", "close"])


def _f(v) -> float | None:
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)


def scan_symbol(symbol: str, daily: pd.DataFrame, cfg: dict | None = None) -> list[dict]:
    """One row per strategy for one symbol (empty if the history is too short)."""
    s = settings(cfg)
    st, bt = package()
    df = to_frame(daily)
    if len(df) < max(int(s["min_bars"]), int(s["warmup_bars"]) + 20):
        return []
    start = df.index[int(s["warmup_bars"])]
    test = df.loc[start:]
    est_share = float(test["open_est"].mean()) if len(test) else 0.0
    bcfg = bt.BacktestConfig(commission_bps=float(s["commission_bps"]), slippage_bps=float(s["slippage_bps"]),
                             execution="next_open")
    prices = df[["open", "high", "low", "close", "volume"]]
    close = prices["close"]
    rows = []
    for number, name in enumerate(st.names(), 1):
        strat = st.create(name)
        if "open" in strat.required_columns and est_share > 0.2:
            continue        # RVI needs real opening prices; Groww sent too few for this symbol
        out = strat.run(prices, start)
        sig = out.signals.astype(int)
        res = bt.backtest(prices.loc[sig.index], sig, bcfg)
        m, b = res.metrics["strategy"], res.metrics["buy_and_hold"]
        fired = sig[sig != 0]
        last_sig = int(fired.iloc[-1]) if len(fired) else 0
        last_day = fired.index[-1] if len(fired) else None
        position = 1 if last_sig == 1 else 0
        open_trade = res.trades[-1] if res.trades and res.trades[-1].open else None
        rows.append({
            "symbol": symbol, "strategy": name, "number": number,
            "title": strat.title, "category": strat.category,
            "signal": int(sig.iloc[-1]), "position": position,
            "last_signal": last_sig,
            "last_signal_date": last_day.strftime("%Y-%m-%d") if last_day is not None else None,
            "last_signal_close": _f(close.loc[last_day]) if last_day is not None else None,
            "bars_since": int(len(sig) - 1 - sig.index.get_loc(last_day)) if last_day is not None else None,
            "open_trade_return": _f(open_trade.net_return) if open_trade else None,
            "date": sig.index[-1].strftime("%Y-%m-%d"), "close": _f(close.iloc[-1]),
            "trades": int(m["trades"]), "win_rate": _f(m["win_rate"]), "total_return": _f(m["total_return"]),
            "bh_return": _f(b["total_return"]), "max_drawdown": _f(m["max_drawdown"]),
            "exposure": _f(m["exposure"]), "avg_trade": _f(m["avg_trade"]),
            "bars": len(sig), "from_date": sig.index[0].strftime("%Y-%m-%d"),
        })
    return rows


def summarise(signals: pd.DataFrame) -> pd.DataFrame:
    """Per strategy, across all scanned symbols: how often it beat holding the stock, typical return, win rate."""
    if signals.empty:
        return pd.DataFrame()
    out = []
    for (num, name), g in signals.groupby(["number", "strategy"], sort=True):
        traded = g[g["trades"] > 0]
        n_tr = int(g["trades"].sum())
        win = (float((traded["win_rate"] * traded["trades"]).sum() / n_tr) if n_tr else None)
        out.append({
            "number": int(num), "strategy": name, "title": g["title"].iloc[0], "category": g["category"].iloc[0],
            "symbols": len(g), "trades": n_tr, "win_rate": win,
            "median_return": float(g["total_return"].median()), "avg_return": float(g["total_return"].mean()),
            "median_bh_return": float(g["bh_return"].median()),
            "beat_bh": float((g["total_return"] > g["bh_return"]).mean()),
            "positive": float((g["total_return"] > 0).mean()),
            "exposure": float(g["exposure"].mean()),
            "long_now": int(g["position"].sum()),
            "buys_today": int((g["signal"] == 1).sum()), "sells_today": int((g["signal"] == -1).sum()),
        })
    return pd.DataFrame(out)


def scan(daily: dict[str, pd.DataFrame], cfg: dict | None = None) -> dict[str, pd.DataFrame]:
    """Run every strategy on every symbol in ``daily``. Returns the plan tables to save (see TABLES)."""
    s = settings(cfg)
    t0 = time.time()
    rows: list[dict] = []
    short, failed = [], []
    for sym, df in daily.items():
        if df is None or df.empty:
            continue
        try:
            got = scan_symbol(sym, df, cfg)
        except Exception as e:     # one bad symbol must never stop the plan
            failed.append(sym)
            log.warning("%s: strategies skipped (%s: %s).", sym, type(e).__name__, e)
            continue
        if got:
            rows.extend(got)
        else:
            short.append(sym)
    sig = pd.DataFrame(rows)
    summ = summarise(sig)
    meta = {"symbols": int(sig["symbol"].nunique()) if not sig.empty else 0,
            "short_history": len(short), "failed": len(failed),
            "from_date": str(sig["from_date"].min()) if not sig.empty else None,
            "to_date": str(sig["date"].max()) if not sig.empty else None,
            "median_bars": int(sig["bars"].median()) if not sig.empty else 0,
            "commission_bps": float(s["commission_bps"]), "slippage_bps": float(s["slippage_bps"]),
            "warmup_bars": int(s["warmup_bars"]), "universe": s["universe"],
            "seconds": round(time.time() - t0, 1)}
    log.info("Classic strategies: 23 strategies on %d symbols in %.0f s (%d with too little history%s).",
             meta["symbols"], meta["seconds"], len(short), f", {len(failed)} failed" if failed else "")
    return {"plan_strategy_signals": sig, "plan_strategy_summary": summ,
            "plan_strategy_meta": pd.DataFrame([meta])}


def pick_symbols(analysed: set | list, fno_syms: set, cfg: dict | None) -> list[str]:
    """Which plan symbols to scan: F&O underlyings (indices included) by default, or every rated symbol."""
    s = settings(cfg)
    syms = sorted(analysed)
    return syms if s["universe"] == "all" else [x for x in syms if x in fno_syms]
