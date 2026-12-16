"""Build a demo data folder from the fake Groww (for screenshots and UI tests).
Usage:  python tests/demo_home.py /tmp/demo   then   ALGOTRADE_HOME=/tmp/demo ALGOTRADE_NO_AUTOSTART=1 python -m webapp
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


ALL_ON = dict(include_etfs=True, include_sme=True, include_bse_indices=True, commodities=True)


def demo_session(now):
    """The moment the demo pretends it is: inside the latest NSE session with at least 3 hours of trading
    (today after 12:15 PM, else the previous trading day at 3:00 PM), so the Live page always has data."""
    from algotrade.timeutil import is_trading_day, prev_trading_day

    d = now.date()
    if is_trading_day(d) and now.time() >= now.replace(hour=12, minute=15).time():
        return min(now, now.replace(hour=15, minute=0, second=0, microsecond=0))
    d = prev_trading_day(d)
    return now.replace(year=d.year, month=d.month, day=d.day, hour=15, minute=0, second=0, microsecond=0)


def early_demo(store, cfg, now, rows: list[dict], trend=None, test_days: int = 0) -> None:
    """Score the fake market's F&O stocks the live way (every 15 minutes from 9:20 to `now`, with BEL in play),
    put the prices and scores into `rows` like the collector's live prices file, and optionally test the score
    on past days (Track record tab)."""
    import threading
    import types

    from algotrade.access import ForbiddenGate
    from algotrade.early_live import EarlyScanner
    from algotrade.instruments import fno_universe
    from algotrade.ratelimit import RateLimiter
    from mockgroww import MockGroww

    trend = {"BEL": 0.05, "TATASTEEL": -0.045} if trend is None else trend
    g = MockGroww(intraday=True, today=now, trend_today=trend)
    uni = fno_universe(g.get_all_instruments(), cfg, today=now.date())
    c = types.SimpleNamespace(cfg=cfg, limiter=RateLimiter(10**6, 10**7), groww=g, store=store,
                              info=uni.set_index("underlying").to_dict("index"), detectors={}, last_price={},
                              lock=threading.RLock(), gate=ForbiddenGate(), stop=threading.Event())
    for sym in uni["underlying"]:
        d = g.series[sym]
        c.detectors[sym] = types.SimpleNamespace(prev_close=float(d[d["time"].dt.date < now.date()]["close"].iloc[-1]))
    sc = EarlyScanner(c)
    sc.limiter = c.limiter                                   # the fake Groww has no rate limit
    t = now.replace(hour=9, minute=20, second=30, microsecond=0)
    while t <= now:
        for sym in uni["underlying"]:
            done = [p for p in (g._day_path(sym, now.date()) or []) if p[0] + timedelta(minutes=5) <= t]
            if done:
                c.last_price[sym] = float(done[-1][4])
        sc.scan_once(t)
        t += timedelta(minutes=15)
    have = {r["symbol"] for r in rows}
    for sym in uni["underlying"]:
        bars = [p for p in (g._day_path(sym, now.date()) or []) if p[0] + timedelta(minutes=5) <= now]
        if not bars or (sym in have and sym in ("NIFTY", "BANKNIFTY", "SENSEX")):
            continue
        pc, ltp = c.detectors[sym].prev_close, float(bars[-1][4])
        row = {"symbol": sym, "ltp": round(ltp, 2), "prev_close": pc, "change_pct": round((ltp / pc - 1) * 100, 2),
               "open": float(bars[0][1]), "high": max(float(b[2]) for b in bars), "low": min(float(b[3]) for b in bars),
               "is_index": bool(c.info[sym].get("is_index")), "age_s": 0.6, "early": sc.row(sym)}
        rows[:] = [r for r in rows if r["symbol"] != sym] + [row]
    rows.append({"_early_summary": sc.summary()})
    if test_days:
        from algotrade import backtest_early
        backtest_early.run(MockGroww(intraday=True), store, cfg, RateLimiter(10**6, 10**7), days=test_days, stocks=0)


def paper_demo(store, cfg, now, g) -> None:
    """Paper trades made by the real paper trader (algotrade/paper.py) on demo alerts: three earlier sessions with
    wins and losses, and today a loss, an open trade past +1R (stop at break-even) and skipped alerts."""
    from algotrade.breakout import Breakout, make_card
    from algotrade.optionchain import chain_to_frame
    from algotrade.paper import PaperTrader
    from algotrade.timeutil import prev_trading_day

    pt = PaperTrader(store, cfg)
    pt.edge = {}            # the fake market's alert test loses on every level, which would skip every demo alert
    lots = {"NIFTY": 65, "BANKNIFTY": 30, "SBIN": 750, "RELIANCE": 500, "TCS": 175}

    def card(sym, up, kind, at, move_pct=0.0007):
        spot, ch = chain_to_frame(g.get_option_chain("NSE", sym, g.expiry.isoformat()))
        lvl = spot * (0.9995 if up else 1.0005)
        b = Breakout(at, sym, "UP" if up else "DOWN", kind, lvl, spot, spot * 0.002,
                     spot * (1 - move_pct) if up else spot * (1 + move_pct))
        return make_card(b, ch, lots[sym], cfg).as_dict()

    def trade(c, at, moves):
        """Offer the card at `at`, then feed option prices (in R from the entry) a few minutes apart."""
        p = pt.on_card(c, expiry=g.expiry.isoformat(), now=at)
        if p is None:
            return
        r = p.entry - p.stop0
        for i, m in enumerate(moves, 1):
            pt.on_price(p.option, round(p.entry + m * r, 2), now=at + timedelta(minutes=4 * i))

    d = now.date()
    days = []
    for _ in range(3):
        d = prev_trading_day(d)
        days.append(d)
    at = lambda day, hh, mm: now.replace(year=day.year, month=day.month, day=day.day, hour=hh, minute=mm)  # noqa: E731
    d3, d2, d1 = days[::-1]
    trade(card("NIFTY", True, "ORB", at(d3, 9, 40)), at(d3, 9, 41), [0.4, 0.9, 1.2, 1.6, 2.1])           # target
    trade(card("RELIANCE", False, "PDL", at(d3, 11, 5)), at(d3, 11, 6), [0.3, -0.4, 1.1, 0.7, 0.45, 0.38])  # break-even
    trade(card("BANKNIFTY", False, "ORB", at(d2, 9, 50)), at(d2, 9, 51), [-0.3, -0.7, -1.05])            # stop-loss
    trade(card("TCS", True, "MOVE", at(d2, 10, 30)), at(d2, 10, 31), [])                                 # skipped
    trade(card("SBIN", True, "RANGE", at(d2, 12, 15)), at(d2, 12, 16), [0.5, 1.2, 1.9, 1.4, 0.6])        # trailing
    trade(card("NIFTY", False, "PDL", at(d1, 10, 10)), at(d1, 10, 11), [0.2, -0.5, -1.1])                # stop-loss
    trade(card("BANKNIFTY", True, "PDH", at(d1, 10, 40)), at(d1, 10, 41), [0.6, 1.1, 0.4])              # 2 losses: off
    trade(card("TCS", False, "ORB", at(d1, 13, 0)), at(d1, 13, 1), [])                                  # skipped
    for p in pt.book.open():
        pt.on_price(p.option, p.last_price, now=at(d1, 15, 10))                       # 3:10 PM exit
    today = now.date()
    trade(card("SBIN", True, "ORB", at(today, 9, 35)), at(today, 9, 36), [-0.2, -0.6, -1.02])           # stop-loss
    trade(card("NIFTY", True, "PDH", at(today, 11, 5)), at(today, 11, 6), [0.3, 0.8, 1.15, 1.4, 1.25])  # open
    trade(card("BANKNIFTY", True, "RANGE", at(today, 12, 20)), at(today, 12, 21), [])                   # one open
    for s in store.query("SELECT * FROM signals WHERE time >= ? ORDER BY time", (today.isoformat(),)).to_dict("records"):
        pt.on_card(s, now=datetime.fromisoformat(s["time"]) + timedelta(minutes=5))   # today's live alert cards
    for p in pt._day(now).open():
        pt.on_price(p.option, p.last_price, now=now)                                 # priced just now


def build(home: Path, fast: bool = True, extras: bool = False, extra_stocks: int = 0, extra_fno: int = 0,
          fast_move: bool = False,
          alert_test: bool = False, early: bool = False, paper: bool = False):
    """Returns the demo's 'now' (see demo_session). extras=True switches on ETFs, SME, BSE indices and MCX;
    extra_stocks/extra_fno add a generated market of that size (stress tests); alert_test=True also tests the
    live alerts on 40 past days (Track record tab); early=True adds live early mover scores (BEL and TATASTEEL
    in play) and tests the score on 20 past days."""
    import os

    os.environ["ALGOTRADE_HOME"] = str(home)
    home.mkdir(parents=True, exist_ok=True)
    import algotrade.config as config

    config.ROOT = home
    text = (config.CODE / "config.yaml").read_text()
    if fast:
        text = re.sub(r"backtest_symbols: *\d+", "backtest_symbols: 6", text)
        text = re.sub(r"backtest_days: *\d+", "backtest_days: 30", text)
    (home / "config.yaml").write_text(text)
    from algotrade import prep
    from algotrade.breakout import Breakout, make_card
    from algotrade.candles import Candle
    from algotrade.optionchain import chain_to_frame, summary, window
    from algotrade.ratelimit import RateLimiter
    from algotrade.storage import Store
    from algotrade.timeutil import now_ist
    from mockgroww import MockGroww

    prep.RETRY_BASE_SLEEP = prep.RETRY_PAUSE = 0
    if extras:
        config.save_settings(**ALL_ON)
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    g = MockGroww(extra_stocks=extra_stocks, extra_fno=extra_fno)
    prep.run(g, store, cfg, RateLimiter(10**6, 10**7))
    # a live session: chain snapshots, 1-minute candles and two alerts
    now = demo_session(now_ist())
    t0 = now.replace(hour=9, minute=15, second=0, microsecond=0)
    import numpy as np
    rng = np.random.default_rng(3)
    live = [("NIFTY", "NSE"), ("BANKNIFTY", "NSE"), ("RELIANCE", "NSE"), ("SBIN", "NSE"), ("TCS", "NSE"), ("BEL", "NSE")]
    if extras:
        live.insert(2, ("SENSEX", "BSE"))
    for sym, ex in live:
        spot, df = chain_to_frame(g.get_option_chain(ex, sym, g.expiry.isoformat()))
        df = window(df, spot, 10)
        store.chain(now.isoformat(), sym, g.expiry.isoformat(), summary(df, spot), df)
        p = spot * (1 - 0.004)
        for i in range(180):
            o = p
            p = p * (1 + rng.normal(0.00004 if sym != "TCS" else -0.00006, 0.0007))
            store.candle(sym, Candle(t0 + timedelta(minutes=i), o, max(o, p) * 1.0003, min(o, p) * 0.9997, p))
    for sym, up, mins in [("NIFTY", True, 25), ("TCS", False, 70)]:
        spot, ch = chain_to_frame(g.get_option_chain("NSE", sym, g.expiry.isoformat()))
        t = now - timedelta(minutes=mins)
        lvl = spot * (0.9995 if up else 1.0005)
        b = Breakout(t, sym, "UP" if up else "DOWN", "ORB", lvl, spot, spot * 0.002, lvl - (1 if up else -1) * spot * 0.0004)
        store.signal(make_card(b, ch, 65 if sym == "NIFTY" else 175, cfg).as_dict())
    # what the collector's live prices file holds: latest price and change from yesterday's close
    import json
    rows = []
    for sym, ex in live:
        m1 = store.query("SELECT open, high, low, close FROM candles_1m WHERE symbol=? ORDER BY start", (sym,))
        daily = store.load_daily(sym)
        prev = daily[daily["time"].dt.date < now.date()]
        pc = float(prev["close"].iloc[-1]) if not prev.empty else float(m1["open"].iloc[0])
        ltp = float(m1["close"].iloc[-1])
        if fast_move and sym == "BEL":
            ltp = pc * 1.0412
        rows.append({"symbol": sym, "ltp": round(ltp, 2), "prev_close": pc, "change_pct": round((ltp / pc - 1) * 100, 2),
                     "open": float(m1["open"].iloc[0]), "high": max(float(m1["high"].max()), ltp),
                     "low": float(m1["low"].min()), "is_index": sym in ("NIFTY", "BANKNIFTY", "SENSEX"), "age_s": 0.8})
        if fast_move and sym == "BEL":
            spot, ch = chain_to_frame(g.get_option_chain("NSE", sym, g.expiry.isoformat()))
            ch = ch.assign(strike=ch["strike"] * ltp / spot)             # the demo chain, moved to the new price
            b = Breakout(now - timedelta(minutes=4), sym, "UP", "MOVE", pc * 1.03, ltp, ltp * 0.003, ltp * 0.994,
                         pct=(ltp / pc - 1) * 100, ref=pc)
            store.signal(make_card(b, ch, 1425, cfg).as_dict())
    summary = None
    if early:
        early_demo(store, cfg, now, rows, test_days=20)
        summary = rows.pop()["_early_summary"]
    (home / "data" / "live_prices.json").write_text(json.dumps(
        {"updated": now.isoformat(), "session": now.date().isoformat(), "rows": rows, "early": summary}, default=str))
    (home / "data" / "collector.log").write_text(
        f"{now:%Y-%m-%d} 09:14:02,120 INFO Starting the collector. Logging in to Groww ...\n"
        f"{now:%Y-%m-%d} 09:14:04,511 INFO Loaded the F&O list: 13 symbols with options (3 indices, 10 stocks).\n"
        f"{now:%Y-%m-%d} 09:14:05,002 INFO Live price feed connected: 3 indices and 10 stocks.\n"
        f"{now:%Y-%m-%d} 09:20:05,002 INFO Live prices: 4210 updates for 13 symbols in the last 5 minutes.\n"
        f"{now:%Y-%m-%d} 09:31:00,410 INFO Option chains refreshed (round 12): 13 symbols in 4 s.\n")
    if alert_test:
        from algotrade import backtest_alerts
        backtest_alerts.run(MockGroww(intraday=True), store, cfg, RateLimiter(10**6, 10**7), days=40, stocks=6)
    if paper:
        paper_demo(store, cfg, now, g)
    return now


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("home", nargs="?", default="/tmp/algotrade-demo")
    ap.add_argument("--extras", action="store_true", help="switch on ETFs, SME, BSE indices and MCX")
    ap.add_argument("--stocks", type=int, default=0, help="add a generated market of this many stocks")
    ap.add_argument("--fno", type=int, default=0, help="how many of the generated stocks have options")
    ap.add_argument("--full", action="store_true", help="full-length track record (slower)")
    ap.add_argument("--alert-test", action="store_true", help="also test the live alerts on 40 past days")
    ap.add_argument("--fast-move", action="store_true", help="add a fast-move alert (BEL up 4%)")
    ap.add_argument("--early", action="store_true", help="add live early mover scores and their past-days test")
    ap.add_argument("--paper", action="store_true", help="add paper trades (3 past sessions and today)")
    a = ap.parse_args()
    print("demo ready, session at", build(Path(a.home), fast=not a.full, extras=a.extras, extra_stocks=a.stocks,
                                         extra_fno=a.fno, alert_test=a.alert_test, fast_move=a.fast_move,
                                         early=a.early, paper=a.paper))
