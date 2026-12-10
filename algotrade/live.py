"""Phase 1 live collector (READ-ONLY: this module never places orders).

- Streams index values and F&O stock prices through GrowwFeed, builds 1-min candles.
- Polls option chains for the whole F&O universe round-robin, within rate limits.
- Stores everything in SQLite for the dashboard and, later, the signal engine.

Run:  python -m algotrade.live
"""
from __future__ import annotations

import logging
import threading
import time

from datetime import timedelta

import pandas as pd

from .access import ForbiddenGate
from .auth import get_client
from .breakout import BreakoutDetector, make_card
from .candles import CandleBuilder, ts_from_millis
from .config import ROOT, load_config
from .instruments import fno_universe
from .optionchain import chain_to_frame, summary, window
from .ratelimit import RateLimiter
from .storage import Store
from .timeutil import is_market_open, now_ist

log = logging.getLogger("algotrade.live")
FEED_LIMIT = 1000


class Collector:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.groww = get_client()
        self.store = Store(ROOT / cfg["storage"]["sqlite_path"])
        rl = cfg["rate_limits"]
        self.limiter = RateLimiter(rl["live_data_per_sec"], rl["live_data_per_min"])
        instruments = self.groww.get_all_instruments()
        self.universe = fno_universe(instruments, cfg)
        log.info("F&O universe: %d underlyings (%d indices)", len(self.universe), int(self.universe["is_index"].sum()))
        self.token_to_symbol = dict(zip(self.universe["underlying_exchange_token"].astype(str), self.universe["underlying"]))
        self.builders: dict[str, CandleBuilder] = {}
        self.builders5: dict[str, CandleBuilder] = {}
        self.detectors: dict[str, BreakoutDetector] = {}
        self.info = self.universe.set_index("underlying").to_dict("index")
        self.stop = threading.Event()
        self.gate = ForbiddenGate()

    # ---- streaming prices -------------------------------------------------
    def _on_price(self, symbol: str, ts_ms, price) -> None:
        if price is None:
            return
        ts = ts_from_millis(ts_ms) if ts_ms else now_ist()
        b = self.builders.setdefault(symbol, CandleBuilder(1))
        closed = b.add(ts, float(price))
        if closed:
            self.store.candle(symbol, closed)
        b5 = self.builders5.get(symbol)
        if b5 is None:
            b5 = self.builders5[symbol] = CandleBuilder(5)
            self._backfill(symbol, b5)
        if b5.add(ts, float(price)):
            threading.Thread(target=self._check_breakout, args=(symbol,), daemon=True).start()

    # ---- breakout signals (guidance only) --------------------------------
    def _hist(self, symbol: str, start, end, interval: str) -> pd.DataFrame:
        from .candles import historical_to_frame

        self.limiter.acquire()
        resp = self.groww.get_historical_candles(
            exchange=self.cfg["universe"]["exchange"], segment="CASH", groww_symbol=self.info.get(symbol, {}).get("groww_symbol") or f"NSE-{symbol}",
            start_time=start.strftime("%Y-%m-%d %H:%M:%S"), end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
            candle_interval=interval)
        return historical_to_frame(resp)

    def _backfill(self, symbol: str, b5: CandleBuilder) -> None:
        """Load previous-day high/low and today's earlier 5-min candles (for ORB after a restart)."""
        from .candles import Candle

        det = self.detectors.setdefault(symbol, BreakoutDetector(symbol))
        now = now_ist()
        if not self.gate.ok("historical"):
            return
        try:
            daily = self._hist(symbol, now - timedelta(days=10), now, "1day")
            daily = daily[daily["time"].dt.date < now.date()]
            if not daily.empty:
                det.prev_day_high, det.prev_day_low = float(daily["high"].iloc[-1]), float(daily["low"].iloc[-1])
            intraday = self._hist(symbol, now.replace(hour=9, minute=15, second=0, microsecond=0), now, "5minute")
            for r in intraday.itertuples():
                if r.time.to_pydatetime() + timedelta(minutes=5) <= now:
                    b5.done.append(Candle(r.time.to_pydatetime(), r.open, r.high, r.low, r.close))
        except Exception as e:
            if not self.gate.hit("historical", e):
                log.warning("backfill %s failed: %s", symbol, e)

    def _check_breakout(self, symbol: str) -> None:
        det = self.detectors.setdefault(symbol, BreakoutDetector(symbol))
        candles = pd.DataFrame([c.__dict__ for c in self.builders5[symbol].done]).rename(columns={"start": "time"})
        if not self.gate.ok("option chain"):
            for b in det.check(candles):   # still tell the user about the breakout itself
                log.warning("BREAKOUT %s %s %s at %.2f (level %.2f). Option details unavailable: no option-chain access.",
                            b.underlying, b.direction, b.kind, b.close, b.level)
            return
        for b in det.check(candles):
            try:
                info = self.info[symbol]
                self.limiter.acquire()
                resp = self.groww.get_option_chain(exchange=self.cfg["universe"]["exchange"], underlying=symbol,
                                                   expiry_date=info["nearest_expiry"].isoformat())
                spot, chain = chain_to_frame(resp)
                card = make_card(b, chain, int(info["lot_size"]), self.cfg)
                if card:
                    self.store.signal(card.as_dict())
                    log.warning("SIGNAL %s %s %s entry %.2f SL %.2f target %.2f lots %d [%s] %s",
                                card.underlying, card.action, card.trading_symbol, card.entry, card.stop_loss,
                                card.target, card.lots, card.status, card.reason)
            except Exception as e:
                if not self.gate.hit("option chain", e):
                    log.warning("breakout card %s failed: %s", symbol, e)

    def _walk(self, data: dict, value_key: str) -> None:
        for _exch, segs in (data or {}).items():
            for _seg, toks in (segs or {}).items():
                for tok, d in (toks or {}).items():
                    sym = self.token_to_symbol.get(str(tok))
                    if sym and d:
                        self._on_price(sym, d.get("tsInMillis"), d.get(value_key))

    def start_feed(self) -> None:
        from growwapi import GrowwFeed

        feed = GrowwFeed(self.groww)
        ex = self.cfg["universe"]["exchange"]
        idx = self.universe[self.universe["is_index"]]
        stk = self.universe[~self.universe["is_index"]].head(FEED_LIMIT - len(idx))
        idx_list = [{"exchange": ex, "segment": "CASH", "exchange_token": str(t)} for t in idx["underlying_exchange_token"]]
        stk_list = [{"exchange": ex, "segment": "CASH", "exchange_token": str(t)} for t in stk["underlying_exchange_token"]]
        if idx_list:
            feed.subscribe_index_value(idx_list, on_data_received=lambda meta: self._walk(feed.get_index_value(), "value"))
        if stk_list:
            feed.subscribe_ltp(stk_list, on_data_received=lambda meta: self._walk(feed.get_ltp(), "ltp"))
        threading.Thread(target=feed.consume, daemon=True).start()
        log.info("Feed subscribed: %d indices, %d stocks", len(idx_list), len(stk_list))

    # ---- option chains ----------------------------------------------------
    def poll_chain(self, underlying: str, expiry) -> None:
        self.limiter.acquire()
        resp = self.groww.get_option_chain(exchange=self.cfg["universe"]["exchange"], underlying=underlying,
                                           expiry_date=expiry.isoformat())
        spot, df = chain_to_frame(resp)
        df = window(df, spot, self.cfg["universe"]["strikes_around_atm"])
        self.store.chain(now_ist().isoformat(), underlying, expiry.isoformat(), summary(df, spot), df)

    def chain_loop(self) -> None:
        rows = list(self.universe[["underlying", "nearest_expiry", "is_index"]].itertuples(index=False))
        while not self.stop.is_set():
            if not is_market_open(self.cfg):
                self.maybe_build_plan()
                time.sleep(30)
                continue
            if not self.gate.ok("option chain"):
                time.sleep(60)   # no access: don't hammer the API; restart after fixing the plan
                continue
            for r in rows:
                if self.stop.is_set() or not self.gate.ok("option chain"):
                    break
                try:
                    self.poll_chain(r.underlying, r.nearest_expiry)
                except Exception as e:  # keep going on single failures
                    if not self.gate.hit("option chain", e):
                        log.warning("chain %s failed: %s", r.underlying, e)

    def maybe_build_plan(self) -> None:
        """After the close (from 15:35 IST, or any time on a non-trading day), build tomorrow's plan once."""
        from datetime import time as dtime

        from .prep import plan_date_for, run as build

        now = now_ist()
        if now.weekday() < 5 and dtime(9, 0) <= now.time() < dtime(15, 35):
            return
        pdate = plan_date_for(now).isoformat()
        if getattr(self, "_plan_tried", None) == pdate:
            return
        self._plan_tried = pdate
        have = self.store.query("SELECT 1 FROM plan_meta WHERE plan_date=?", (pdate,))
        if not have.empty:
            return
        log.info("Building next-day plan for %s ...", pdate)
        try:
            build(self.groww, self.store, self.cfg, self.limiter)
        except Exception as e:
            log.error("Next-day plan failed: %s", e)

    def run(self) -> None:
        self.start_feed()
        self.chain_loop()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from .config import SecretError

    try:
        Collector(load_config()).run()
    except SecretError as e:
        log.error("Setup problem in .env: %s", e)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
