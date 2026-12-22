"""One-click health check: tries every Groww feature the tool needs, on the user's own account, and says in
plain words what works, what doesn't, and how to fix it.  Used by the dashboard and by
`python -m algotrade.check_access`."""
from __future__ import annotations

import threading
import time
from datetime import timedelta

from .access import PLAN_HELP, is_forbidden


def _row(name: str, ok: bool | None, detail: str, fix: str = "") -> dict:
    return {"name": name, "status": "ok" if ok else ("warn" if ok is None else "fail"), "detail": detail, "fix": fix}


def _err(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e)[:200]}"


def run_checks(groww=None, cfg: dict | None = None, feed_seconds: float = 8.0, feed_cls=None) -> list[dict]:
    from .config import SecretError, load_config
    from .instruments import download as download_instruments
    from .instruments import fno_universe
    from .timeutil import is_market_open, now_ist

    cfg = cfg or load_config()
    out: list[dict] = []
    now = now_ist()

    # 1. login
    if groww is None:
        try:
            from .auth import get_client

            groww = get_client()
            out.append(_row("Login to Groww", True, "Logged in with the API key and TOTP secret from .env."))
        except SecretError as e:
            out.append(_row("Login to Groww", False, str(e), "Fix the value in the .env file, then run the check again."))
            return out
        except Exception as e:
            out.append(_row("Login to Groww", False, _err(e),
                            "Check GROWW_API_KEY / GROWW_TOTP_SECRET in .env, delete .token_cache.json, try again."))
            return out
    else:
        out.append(_row("Login to Groww", True, "Logged in."))

    # 2. instruments + universe
    universe = None
    try:
        inst = download_instruments(groww)
        universe = fno_universe(inst, cfg)
        n_idx = int(universe["is_index"].sum()) if not universe.empty else 0
        ok = len(universe) > 0
        out.append(_row("Instrument list", ok,
                        f"{len(inst):,} instruments; {len(universe)} F&O underlyings ({n_idx} indices, "
                        f"{len(universe) - n_idx} stocks).",
                        "" if ok else "Groww's instrument file had no options; try again later."))
    except Exception as e:
        out.append(_row("Instrument list", False, _err(e), "Network problem or Groww outage; try again in a minute."))

    # 3. live prices (REST)
    try:
        r = groww.get_ltp(segment="CASH", exchange_trading_symbols=("NSE_NIFTY", "NSE_RELIANCE", "BSE_SENSEX"))
        got = {k: v for k, v in (r or {}).items() if v is not None}
        out.append(_row("Live prices (LTP)", bool(got), ", ".join(f"{k.split('_', 1)[1]} {float(v.get('ltp') if isinstance(v, dict) else v):,.2f}"
                                                                for k, v in got.items()) or "No prices returned.",
                        "" if got else "Your plan may not include live data."))
    except Exception as e:
        out.append(_row("Live prices (LTP)", False, _err(e), PLAN_HELP if is_forbidden(e) else "Try again in a minute."))

    # 4. historical candles
    try:
        r = groww.get_historical_candles(exchange="NSE", segment="CASH", groww_symbol="NSE-NIFTY",
                                         start_time=(now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
                                         end_time=now.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day")
        n = len((r or {}).get("candles") or [])
        out.append(_row("Daily candles (for the next-day plan)", n > 0, f"NIFTY: {n} daily candles for the last 10 days.",
                        "" if n else "Groww returned no candles; the plan can't be built."))
    except Exception as e:
        out.append(_row("Daily candles (for the next-day plan)", False, _err(e),
                        PLAN_HELP if is_forbidden(e) else "Try again in a minute."))

    # 5. option chain
    try:
        if universe is None or universe.empty:
            raise RuntimeError("no F&O list")
        row = universe[universe["underlying"] == "NIFTY"]
        row = row.iloc[0] if not row.empty else universe.iloc[0]
        r = groww.get_option_chain(exchange=row["exchange"], underlying=row["underlying"],
                                   expiry_date=row["nearest_expiry"].isoformat())
        n = len((r or {}).get("strikes") or {})
        out.append(_row("Option chain (OI, PCR, option prices)", n > 0,
                        f"{row['underlying']} expiry {row['nearest_expiry']}: {n} strikes, spot {r.get('underlying_ltp')}.",
                        "" if n else "Empty option chain."))
    except Exception as e:
        out.append(_row("Option chain (OI, PCR, option prices)", False, _err(e),
                        PLAN_HELP if is_forbidden(e) else "Alerts will show the breakout without option details."))

    # 6. streaming feed (the collector's own feed when it runs: a second connection could disturb it)
    from . import backend

    pid = backend.running_pid()
    if pid:
        out.append(_collector_feed(cfg))
    elif universe is not None and not universe.empty:
        out.append(_check_feed(groww, universe, feed_seconds, is_market_open(cfg), feed_cls))

    # 7. collector + plan state
    out.append(_row("Background collector", bool(pid) or None,
                    f"Running (process {pid})." if pid else "Not running.",
                    "" if pid else "Click Start in the top bar. It watches prices and builds the plan after 3:35 PM."))
    return out


def _collector_feed(cfg: dict) -> dict:
    """Feed status as the running collector reports it (data/collector_state.json)."""
    import json

    from .config import ROOT
    from .timeutil import is_market_open

    name = "Streaming price feed"
    try:
        st = json.loads((ROOT / "data" / "collector_state.json").read_text())
    except (OSError, ValueError):
        return _row(name, None, "The collector is starting; run the check again in a minute.")
    if not is_market_open(cfg):
        return _row(name, True if st.get("feed_started") else None,
                    "Connected (the collector's feed); quiet because the market is closed." if st.get("feed_started")
                    else "The collector couldn't open the feed; it will poll prices every 5 seconds instead.")
    live, total = st.get("symbols_live", 0), st.get("symbols", 0)
    if st.get("feed_ok"):
        return _row(name, True, f"Streaming: {live} of {total} symbols have prices from the last minute.")
    return _row(name, None, f"The feed is quiet; prices come from polling instead ({live} of {total} symbols fresh).",
                "Not a problem: polling every 5 seconds keeps alerts working.")


def close_feed(feed) -> None:
    """Best-effort close of a GrowwFeed connection (the SDK has no public close)."""
    try:
        import asyncio

        nc = feed._nats_client
        asyncio.run_coroutine_threadsafe(nc._socket.close(), nc._loop).result(timeout=5)
        nc._loop.call_soon_threadsafe(nc._loop.stop)
        type(feed)._nats_clients.pop(feed._client_key, None)
    except Exception:
        pass


def _check_feed(groww, universe, seconds: float, market_open: bool, feed_cls=None) -> dict:
    """Subscribe NIFTY + a few stocks for a few seconds and count updates."""
    name = "Streaming price feed"
    try:
        if feed_cls is None:
            from growwapi import GrowwFeed as feed_cls
        feed = feed_cls(groww)
        idx = universe[universe["is_index"]].head(2)
        stk = universe[~universe["is_index"]].head(3)
        got = {"n": 0}
        feed.subscribe_index_value([{"exchange": e, "segment": "CASH", "exchange_token": (u if e == "NSE" else str(t))}
                                    for e, t, u in zip(idx["exchange"], idx["underlying_exchange_token"], idx["underlying"])],
                                   on_data_received=lambda m: got.__setitem__("n", got["n"] + 1))
        feed.subscribe_ltp([{"exchange": e, "segment": "CASH", "exchange_token": str(t)}
                            for e, t in zip(stk["exchange"], stk["underlying_exchange_token"])],
                           on_data_received=lambda m: got.__setitem__("n", got["n"] + 1))
        threading.Thread(target=feed.consume, daemon=True).start()
        t0 = time.time()
        while time.time() - t0 < seconds and got["n"] == 0:
            time.sleep(0.2)
        close_feed(feed)
        if got["n"]:
            return _row(name, True, f"{got['n']} price updates in {time.time() - t0:.0f} s.")
        if not market_open:
            return _row(name, None, "Connected; no updates because the market is closed (normal).")
        return _row(name, None, f"Connected but no updates in {seconds:.0f} s.",
                    "Not a problem: the collector then polls prices every 5 seconds, so alerts still work.")
    except Exception as e:
        return _row(name, None, _err(e), "Not a problem: the collector polls prices every 5 seconds instead.")
