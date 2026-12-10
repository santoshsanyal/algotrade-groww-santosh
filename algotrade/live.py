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

from .auth import get_client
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
        self.stop = threading.Event()

    # ---- streaming prices -------------------------------------------------
    def _on_price(self, symbol: str, ts_ms, price) -> None:
        if price is None:
            return
        ts = ts_from_millis(ts_ms) if ts_ms else now_ist()
        b = self.builders.setdefault(symbol, CandleBuilder(1))
        closed = b.add(ts, float(price))
        if closed:
            self.store.candle(symbol, closed)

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
                time.sleep(30)
                continue
            for r in rows:
                if self.stop.is_set():
                    break
                try:
                    self.poll_chain(r.underlying, r.nearest_expiry)
                except Exception as e:  # keep going on single failures
                    log.warning("chain %s failed: %s", r.underlying, e)

    def run(self) -> None:
        self.start_feed()
        self.chain_loop()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    Collector(load_config()).run()


if __name__ == "__main__":
    main()
