"""Build a demo data folder from the fake Groww (for screenshots and UI tests).
Usage:  python tests/demo_home.py /tmp/demo   then   ALGOTRADE_HOME=/tmp/demo ALGOTRADE_NO_AUTOSTART=1 python -m webapp
"""
from __future__ import annotations

import re
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def build(home: Path, fast: bool = True) -> None:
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
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    g = MockGroww()
    prep.run(g, store, cfg, RateLimiter(10**6, 10**7))
    # a live session: chain snapshots, 1-minute candles and two alerts
    now = now_ist()
    t0 = now.replace(hour=9, minute=15, second=0, microsecond=0)
    import numpy as np
    rng = np.random.default_rng(3)
    for sym, ex in [("NIFTY", "NSE"), ("BANKNIFTY", "NSE"), ("SENSEX", "BSE"), ("RELIANCE", "NSE"), ("SBIN", "NSE"), ("TCS", "NSE"), ("BEL", "NSE")]:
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
    (home / "data" / "collector.log").write_text(
        f"{now:%Y-%m-%d} 09:14:02,120 INFO Starting the collector. Logging in to Groww ...\n"
        f"{now:%Y-%m-%d} 09:14:04,511 INFO Loaded the F&O list: 13 symbols with options (3 indices, 10 stocks).\n"
        f"{now:%Y-%m-%d} 09:14:05,002 INFO Live price feed connected: 3 indices and 10 stocks.\n"
        f"{now:%Y-%m-%d} 09:20:05,002 INFO Live prices: 4210 updates for 13 symbols in the last 5 minutes.\n"
        f"{now:%Y-%m-%d} 09:31:00,410 INFO Option chains refreshed (round 12): 13 symbols in 4 s.\n")


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/algotrade-demo"))
    print("demo ready")
