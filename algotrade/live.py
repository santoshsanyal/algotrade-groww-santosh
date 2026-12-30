"""Live collector (READ-ONLY: this module never places orders).

- Streams index values and F&O stock prices through GrowwFeed, and polls the REST API for any symbol the feed
  hasn't updated recently, so prices keep flowing even if the feed is quiet. Builds 1-minute and 5-minute
  candles and turns breakouts into BUY CE / BUY PE cards (guidance only).
- Checks every price as it arrives for fast moves (a set % away from yesterday's close) and alerts at once,
  without waiting for a candle to close.
- Writes every watched symbol's latest price and change from yesterday's close to data/live_prices.json every
  2 seconds, for the dashboard's live prices panel, with each moving stock's 🚀 Early mover score (rescored every
  5 minutes by algotrade.early_live).
- Refreshes option chains for the whole F&O universe round-robin, within its own share of the rate limit, so
  prices and alerts always have room.
- Builds the next-day plan after the close.
- Starts afresh every morning at 06:05 IST: Groww tokens expire at 06:00, and the fresh start also loads the new
  day's instrument list and option expiries. A plan build still running then gets 30 minutes to finish, never more.
- Starts afresh, with a new Groww login, when no live price at all has come in for 10 minutes of market hours (an
  expired feed login, or a computer that slept and woke up).

Run:  python -m algotrade.live
"""
from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime

import pandas as pd

from .access import ForbiddenGate
from .auth import get_client
from .breakout import BreakoutDetector, make_card, move_steps
from .candles import Candle, CandleBuilder, ts_from_millis
from .config import ROOT, load_config
from .instruments import download as download_instruments
from .instruments import fno_universe
from .optionchain import chain_to_frame, summary, window
from .ratelimit import RateLimiter
from .storage import Store
from .timeutil import IST, is_market_open, is_trading_day, now_ist, parse_hhmm, prev_trading_day

log = logging.getLogger("algotrade.live")
FEED_LIMIT = 1000
RESTART_AT = dtime(6, 5)       # daily fresh start (Groww tokens expire at 06:00 IST)
RESTART_WAIT = timedelta(minutes=30)   # how long the daily fresh start waits for a plan build still running
QUIET_RESTART_S = 600          # no live price at all for this long in market hours: start afresh (new Groww login) ...
QUIET_CONFIRM_S = 120          # ... if it is still so this much later (a feed that reconnects by itself gets the time)
ROWS_EVERY_S = 900             # full option-chain rows stored at most every 15 min per underlying (summary every poll)
STALE_AFTER_S = 4.0            # poll a symbol's price when the feed hasn't updated it for this long (every ~5 s)
PRICES_EVERY_S = 2.0           # data/live_prices.json refresh
LOG_ROTATE_BYTES = 5_000_000


def next_restart(after: datetime) -> datetime:
    t = after.replace(hour=RESTART_AT.hour, minute=RESTART_AT.minute, second=0, microsecond=0)
    return t if t > after else t + timedelta(days=1)


def rotate_log_if_big(limit: int = LOG_ROTATE_BYTES) -> bool:
    """If this process writes to data/collector.log (started from the dashboard) and it has grown past `limit`,
    move it to collector.log.1 and continue in a fresh file."""
    from .backend import LOG

    try:
        out, cur = os.fstat(1), os.stat(LOG)
        if (out.st_ino, out.st_dev) != (cur.st_ino, cur.st_dev) or cur.st_size < limit:
            return False
        os.replace(LOG, LOG.parent / (LOG.name + ".1"))
        fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
        return True
    except OSError:
        return False


class Collector:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.started = now_ist()
        log.info("Starting the collector. Logging in to Groww ...")
        self.groww = get_client()
        log.info("Logged in to Groww.")
        self.store = Store(ROOT / cfg["storage"]["sqlite_path"])
        try:
            gone = self.store.prune(self.started.date().isoformat())
            if any(gone.values()):
                log.info("Tidied the database: removed %d old option-chain and candle rows.", sum(gone.values()))
        except Exception as e:
            log.warning("Could not tidy the database (%s); carrying on.", e)
        rl = cfg["rate_limits"]
        per_s, per_m = int(rl["live_data_per_sec"]), int(rl["live_data_per_min"])
        share = min(90, max(10, float(rl.get("chain_share_pct", 45)))) / 100
        self.limiter = RateLimiter(per_s, per_m)                          # everything goes through this one
        self.chain_limiter = RateLimiter(max(1, int(per_s * share)), max(1, int(per_m * share)))   # + this for chains
        log.info("Downloading Groww's instrument list ...")
        instruments = download_instruments(self.groww)
        self.universe = fno_universe(instruments, cfg, today=self.started.date())
        if self.universe.empty:
            raise RuntimeError("Groww's instrument list had no option contracts (download problem?)")
        log.info("Loaded the F&O list: %d symbols with options (%d indices, %d stocks).", len(self.universe),
                 int(self.universe["is_index"].sum()), int((~self.universe["is_index"]).sum()))
        self.token_to_symbol: dict[tuple[str, str], str] = {}
        for e, t, u in zip(self.universe["exchange"], self.universe["underlying_exchange_token"], self.universe["underlying"]):
            self.token_to_symbol[(str(e), str(t))] = u
            self.token_to_symbol[(str(e), str(u))] = u          # NSE indices stream under their name ("NIFTY")
        self.info = self.universe.set_index("underlying").to_dict("index")
        self.lock = threading.RLock()       # candle builders and detectors are used by several threads
        self.stop = threading.Event()
        self.gate = ForbiddenGate()
        self.last_tick: dict[str, float] = {}     # symbol -> time.time() of its last price (feed or polling)
        self.last_price: dict[str, float] = {}    # symbol -> latest price
        self.move_steps = {False: move_steps(cfg, False), True: move_steps(cfg, True)}
        self.last_ts: dict[str, object] = {}      # symbol -> feed timestamp already processed (skips repeats)
        self.feed_last = 0.0                      # time.time() of the last price that came from the feed
        self.feed_started = False
        self.feed = None
        self.feed_dirty = threading.Event()
        self.polled = 0
        self.ltp_misses: dict[str, int] = {}
        self.bad_ltp: set[str] = set()
        self.ticks = 0
        self.tick_symbols: set[str] = set()
        self.builders: dict[str, CandleBuilder] = {}
        self.builders5: dict[str, CandleBuilder] = {}
        self.detectors: dict[str, BreakoutDetector] = {}
        self.backfill_queued: set[str] = set()
        self.jobs: queue.Queue = queue.Queue()    # ("backfill" | "check", symbol), one worker, in order
        self.rows_saved: dict[str, float] = {}
        self.building = False
        self.quiet_since: float | None = None     # time.time() when "no live prices" was first noticed
        self.restart_at = next_restart(self.started)
        self._exec = os.execv
        from .early_live import EarlyScanner

        self.early = EarlyScanner(self)           # 🚀 Early mover score, every 5 minutes in market hours
        self.paper = None                         # 🧾 paper trading on the alerts (simulated: never sends an order)
        try:
            from .paper import PaperTrader

            self.paper = PaperTrader(self.store, cfg, self.groww, self.limiter, self.gate)
        except Exception as e:
            log.warning("Paper trading is off for this session: %s: %s", type(e).__name__, e)

    # ---- prices --------------------------------------------------------------------------------
    def _session_bounds(self, d: date) -> tuple[datetime, datetime]:
        s = self.cfg["session"]
        return (datetime.combine(d, parse_hhmm(s["market_open"]), IST),
                datetime.combine(d, parse_hhmm(s["market_close"]), IST) + timedelta(seconds=59))

    def _on_price(self, symbol: str, ts_ms, price, from_feed: bool = False) -> None:
        try:
            price = float(price)
        except (TypeError, ValueError):
            return
        if not price > 0:
            return
        closed = closed5 = move = None
        backfill = False
        with self.lock:
            if ts_ms:
                if self.last_ts.get(symbol) == ts_ms:
                    return          # the feed snapshot repeats symbols that haven't traded since
                self.last_ts[symbol] = ts_ms
                try:
                    ts = ts_from_millis(float(ts_ms))
                except (TypeError, ValueError, OverflowError, OSError):
                    ts = now_ist()
            else:
                ts = now_ist()
            t = time.time()
            self.ticks += 1
            self.tick_symbols.add(symbol)
            self.last_tick[symbol] = t
            self.last_price[symbol] = price
            if from_feed:
                self.feed_last = t
            o, c = self._session_bounds(ts.date())
            if not (o <= ts <= c) or not is_trading_day(ts.date(), self.cfg):
                return              # pre-open and after-hours prices don't make session candles
            closed = self.builders.setdefault(symbol, CandleBuilder(1)).add(ts, price)
            closed5 = self.builders5.setdefault(symbol, CandleBuilder(5)).add(ts, price)
            if symbol not in self.backfill_queued:
                self.backfill_queued.add(symbol)
                backfill = True
            move = self._fast_move(symbol, ts, price)
        if backfill:
            self.jobs.put(("backfill", symbol))
        if move:
            self.jobs.put(("move", symbol, move))
        if closed:
            try:
                self.store.candle(symbol, closed)
            except Exception as e:
                log.warning("Could not save a candle for %s: %s", symbol, e)
        if closed5:
            self.jobs.put(("check", symbol))

    def _walk(self, data, value_key: str, from_feed: bool = False) -> int:
        """Parse GrowwFeed data: {exchange: {segment: {token: {"tsInMillis": .., "ltp" | "value": ..}}}}, possibly
        wrapped as {"ltp": {...}} (as in Groww's docs). Parsed defensively, so a small format change doesn't
        silence the feed. Returns the number of prices handed on."""
        if not isinstance(data, dict):
            return 0
        if data and set(data) <= {"ltp", "index_value", "value"}:     # unwrap {"ltp": {...}}
            return sum(self._walk(v, value_key, from_feed) for v in data.values())
        n = 0
        for exch, segs in data.items():
            if not isinstance(segs, dict):
                continue
            for _seg, toks in segs.items():
                if not isinstance(toks, dict):
                    continue
                for tok, d in toks.items():
                    if not isinstance(d, dict):
                        continue
                    sym = self.token_to_symbol.get((str(exch), str(tok)))
                    price = d.get(value_key, d.get("ltp", d.get("value")))
                    if sym and price is not None:
                        self._on_price(sym, d.get("tsInMillis"), price, from_feed)
                        n += 1
        return n

    def _fast_move(self, symbol: str, ts: datetime, price: float):
        """A fast-move alert if this price has just reached a new step from yesterday's close (call with the lock
        held). The previous close comes from the symbol's backfill, so nothing fires before that has run."""
        det = self.detectors.get(symbol)
        if det is None:
            return None
        hit = det.new_move_step(ts.astimezone(IST), price)
        if not hit:
            return None
        b5 = self.builders5.get(symbol)
        bars = (list(b5.done) + ([b5.current] if b5 and b5.current else [])) if b5 else []
        day = [c for c in bars if c.start.astimezone(IST).date() == ts.astimezone(IST).date()]
        hi, lo, cl = ([getattr(c, k) for c in day] for k in ("high", "low", "close"))
        return det.move_breakout(ts.astimezone(IST), price, hit[0], hit[1], hi, lo, cl)

    def feed_instruments(self) -> tuple[list[dict], list[dict]]:
        idx = self.universe[self.universe["is_index"]]
        stk = self.universe[~self.universe["is_index"]].head(FEED_LIMIT - len(idx))
        # Groww's feed docs subscribe NSE indices by name ("NIFTY") and BSE indices by token ("1" = SENSEX)
        idx_list = [{"exchange": e, "segment": "CASH", "exchange_token": (u if e == "NSE" else str(t))}
                    for e, t, u in zip(idx["exchange"], idx["underlying_exchange_token"], idx["underlying"])]
        stk_list = [{"exchange": e, "segment": "CASH", "exchange_token": str(t)}
                    for e, t in zip(stk["exchange"], stk["underlying_exchange_token"])]
        return idx_list, stk_list

    def start_feed(self) -> None:
        """Start the streaming feed. Never raises: if it fails, prices come from polling instead.
        The SDK calls back on its network thread for every update; the callback only flags 'new data', and
        pump_feed_once() reads the prices in another thread (keeps the network thread free and the CPU low)."""
        try:
            from growwapi import GrowwFeed

            feed = GrowwFeed(self.groww)
            idx_list, stk_list = self.feed_instruments()
            dirty = self.feed_dirty
            if idx_list:
                feed.subscribe_index_value(idx_list, on_data_received=lambda meta=None: dirty.set())
            if stk_list:
                feed.subscribe_ltp(stk_list, on_data_received=lambda meta=None: dirty.set())
            self.feed, self.feed_has = feed, (bool(idx_list), bool(stk_list))

            def consume():
                try:
                    feed.consume()
                except Exception as e:
                    log.warning("Live price feed stopped (%s). Prices now come from polling every few seconds.", e)

            threading.Thread(target=consume, daemon=True).start()
            threading.Thread(target=self.feed_pump, daemon=True).start()
            self.feed_started = True
            log.info("Live price feed connected: %d indices and %d stocks.", len(idx_list), len(stk_list))
        except Exception as e:
            self.feed_started = False
            log.warning("Live price feed could not start (%s: %s). Prices will come from polling every few seconds "
                        "instead, so alerts still work.", type(e).__name__, e)

    def pump_feed_once(self) -> int:
        """Hand the feed's latest prices to the candle builders (repeats of unchanged symbols are skipped)."""
        feed = self.feed
        if feed is None:
            return 0
        n = 0
        has_idx, has_stk = getattr(self, "feed_has", (True, True))
        for on, get, key in ((has_idx, "get_index_value", "value"), (has_stk, "get_ltp", "ltp")):
            if not on:
                continue
            try:
                n += self._walk(getattr(feed, get)(), key, from_feed=True)
            except Exception as e:
                log.debug("feed read failed: %s", e)
        return n

    def feed_pump(self, min_gap: float = 0.5) -> None:
        while not self.stop.is_set():
            if self.feed_dirty.wait(1.0):
                self.feed_dirty.clear()
                self.pump_feed_once()
                self.stop.wait(min_gap)

    def _ltp(self, keys: list[str]) -> dict:
        """get_ltp for a batch; if Groww rejects the batch, split it to find and skip the bad symbol(s)."""
        from .prep import classify_error

        self.limiter.acquire()
        try:
            return self.groww.get_ltp(segment="CASH", exchange_trading_symbols=tuple(keys)) or {}
        except Exception as e:
            if self.gate.hit("live prices", e):
                return {}
            kind = classify_error(e)
            if kind in ("rate_limit", "timeout", "network"):
                log.warning("Price polling: %s; trying again shortly.", kind.replace("_", " "))
                return {}
            if len(keys) == 1:
                if kind in ("bad_request", "no_data"):
                    self.bad_ltp.add(keys[0])
                    log.warning("Groww has no live price for %s; it is skipped from now on.", keys[0])
                return {}
            mid = len(keys) // 2
            return {**self._ltp(keys[:mid]), **self._ltp(keys[mid:])}

    def poll_prices_once(self, stale_after: float = STALE_AFTER_S) -> int:
        """Fetch LTPs with the REST API for every symbol the feed hasn't updated recently. Returns symbols updated."""
        now = time.time()
        with self.lock:
            last = dict(self.last_tick)
        stale = [r for r in self.universe[["underlying", "exchange"]].itertuples(index=False)
                 if now - last.get(r.underlying, 0) > stale_after and f"{r.exchange}_{r.underlying}" not in self.bad_ltp]
        got = 0
        for i in range(0, len(stale), 50):
            if self.stop.is_set():
                break
            keys = {f"{r.exchange}_{r.underlying}": r.underlying for r in stale[i:i + 50]}
            resp = self._ltp(list(keys))
            for k, sym in keys.items():
                v = resp.get(k)
                v = v.get("ltp") if isinstance(v, dict) else v
                if v is None:
                    self.ltp_misses[k] = self.ltp_misses.get(k, 0) + 1
                    if self.ltp_misses[k] == 40 and resp:
                        self.bad_ltp.add(k)
                        log.warning("Groww returns no live price for %s; it is skipped from now on.", k)
                    continue
                self.ltp_misses.pop(k, None)
                self._on_price(sym, None, v)
                got += 1
        self.polled += got
        return got

    def price_poll_loop(self, every: float = 5.0) -> None:
        announced = False
        while not self.stop.is_set():
            if is_market_open(self.cfg) and self.gate.ok("live prices"):
                try:
                    n = self.poll_prices_once()
                except Exception as e:
                    n = 0
                    log.warning("Price polling error: %s", e)
                if n and not announced:
                    log.info("Getting prices by polling for %d symbols (the streaming feed is not sending them).", n)
                    announced = True
            self.stop.wait(every)

    # ---- breakout signals (guidance only) -------------------------------------------------------
    def _hist(self, symbol: str, start, end, interval: str) -> pd.DataFrame:
        from .candles import historical_to_frame

        self.limiter.acquire()
        resp = self.groww.get_historical_candles(
            exchange=self.info.get(symbol, {}).get("exchange", "NSE"), segment="CASH",
            groww_symbol=self.info.get(symbol, {}).get("groww_symbol") or f"NSE-{symbol}",
            start_time=start.strftime("%Y-%m-%d %H:%M:%S"), end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
            candle_interval=interval)
        return historical_to_frame(resp)

    def _today_5m_from_store(self, symbol: str, d: date) -> list[Candle]:
        """Today's 5-minute candles rebuilt from the 1-minute candles this collector stored earlier today."""
        m1 = self.store.query("SELECT start, open, high, low, close FROM candles_1m WHERE symbol=? AND start >= ? "
                              "AND start < ? ORDER BY start", (symbol, d.isoformat(), (d + timedelta(days=1)).isoformat()))
        if m1.empty:
            return []
        out: dict[datetime, Candle] = {}
        for r in m1.itertuples(index=False):
            try:
                t = datetime.fromisoformat(r.start).astimezone(IST)
            except (TypeError, ValueError):
                continue
            b = t.replace(minute=t.minute // 5 * 5, second=0, microsecond=0)
            c = out.get(b)
            if c is None:
                out[b] = Candle(b, r.open, r.high, r.low, r.close)
            else:
                c.high, c.low, c.close = max(c.high, r.high), min(c.low, r.low), r.close
        return sorted(out.values(), key=lambda c: c.start)

    def _backfill(self, symbol: str) -> None:
        """Previous-day high/low and today's earlier 5-minute candles (for the opening range after a late start or
        a restart). Uses the local database when it has them (the plan build caches daily candles, this collector
        stores 1-minute candles), and asks Groww only for what is missing."""
        with self.lock:
            det = self.detectors.setdefault(symbol, BreakoutDetector(symbol))
            det.move_steps = self.move_steps[bool(self.info.get(symbol, {}).get("is_index"))]
        now = now_ist()
        today = now.date()
        try:
            daily = self.store.load_daily(symbol)
            prev = daily[daily["time"].dt.date < today] if not daily.empty else daily
            # yesterday's close must really be the previous session's (the % change and fast moves use it)
            if (prev.empty or prev["time"].iloc[-1].date() < prev_trading_day(today, self.cfg)) and self.gate.ok("historical"):
                d = self._hist(symbol, now - timedelta(days=10), now, "1day")
                prev = d[d["time"].dt.date < today] if not d.empty else d
            given = self.store.query("SELECT action, kind, level FROM signals WHERE underlying=? AND time >= ? "
                                     "AND time < ?", (symbol, today.isoformat(), (today + timedelta(days=1)).isoformat()))
            if not prev.empty:
                with self.lock:
                    det.prev_day_high, det.prev_day_low = float(prev["high"].iloc[-1]), float(prev["low"].iloc[-1])
                    det.prev_close = float(prev["close"].iloc[-1])
                    for g in given.itertuples(index=False):      # alerts given before a restart don't fire again
                        if g.kind:
                            det.remember(today, g.kind, "UP" if str(g.action).endswith("CE") else "DOWN",
                                         None if pd.isna(g.level) else float(g.level))
        except Exception as e:
            if not self.gate.hit("historical", e):
                log.warning("Previous-day levels for %s unavailable: %s", symbol, e)
        o, _c = self._session_bounds(today)
        if now < o + timedelta(minutes=5) or not is_trading_day(today, self.cfg):
            return                              # nothing earlier today to fill in
        hist = self._today_5m_from_store(symbol, today)
        if (not hist or hist[0].start > o) and self.gate.ok("historical"):
            try:
                api = self._hist(symbol, o, now, "5minute")
                hist = [Candle(r.time.to_pydatetime().astimezone(IST), r.open, r.high, r.low, r.close)
                        for r in api.itertuples()]
            except Exception as e:
                if not self.gate.hit("historical", e):
                    log.warning("Earlier 5-minute candles for %s unavailable: %s", symbol, e)
        if not hist:
            return
        with self.lock:
            b5 = self.builders5.setdefault(symbol, CandleBuilder(5))
            cur = b5.current.start if b5.current else None
            have = {c.start: c for c in b5.done}
            for c in hist:
                if (cur is not None and c.start >= cur) or c.start + timedelta(minutes=5) > now:
                    continue                    # still forming: the live builder owns it
                have[c.start] = c               # history saw the whole 5 minutes; a live one may be partial
            b5.done = sorted(have.values(), key=lambda c: c.start)

    def _expiry_for_cards(self, info: dict, today: date) -> tuple[date, str]:
        exp, nxt = info.get("nearest_expiry"), info.get("next_expiry")
        if exp == today and isinstance(nxt, date):
            return nxt, (" Uses the next expiry: today's contracts expire at 3:30 PM and lose value very fast.")
        return exp, ""

    def _check_breakout(self, symbol: str) -> None:
        with self.lock:
            det = self.detectors.setdefault(symbol, BreakoutDetector(symbol))
            done = list(self.builders5[symbol].done) if symbol in self.builders5 else []
        if len(done) < 3:
            return
        candles = pd.DataFrame([c.__dict__ for c in done]).rename(columns={"start": "time"})
        found = det.check(candles)
        if found:
            self._cards(symbol, found)

    @staticmethod
    def _describe(b) -> str:
        if b.kind == "MOVE":
            return f"{b.underlying} is {'up' if b.direction == 'UP' else 'down'} {abs(b.pct or 0):.1f}% today (now {b.close:.2f})"
        return (f"{b.underlying} broke {'above' if b.direction == 'UP' else 'below'} the {b.kind} level {b.level:.2f} "
                f"(now {b.close:.2f})")

    def _cards(self, symbol: str, found: list) -> None:
        """Turn breakouts / fast moves into BUY CE / BUY PE cards (needs the option chain for the premium)."""
        if not self.gate.ok("option chain"):
            for b in found:   # still tell the user about the move itself
                log.warning("BREAKOUT: %s. Option details unavailable: no option-chain access.", self._describe(b))
            return
        for b in found:
            try:
                info = self.info[symbol]
                exp, note = self._expiry_for_cards(info, now_ist().date())
                self.limiter.acquire()
                resp = self.groww.get_option_chain(exchange=info.get("exchange", "NSE"), underlying=symbol,
                                                   expiry_date=exp.isoformat())
                spot, chain = chain_to_frame(resp)
                card = make_card(b, chain, int(info["lot_size"]), self.cfg)
                if card is None:
                    log.warning("BREAKOUT: %s, but Groww's option chain has no %s prices for %s right now, so no card. "
                                "Check the option in the Groww app.", self._describe(b),
                                "CE" if b.direction == "UP" else "PE", exp)
                if card:
                    card.reason += note
                    self.store.signal(card.as_dict())
                    self._paper_card(card, info, exp)
                    log.warning("SIGNAL: %s %s near ₹%.2f, stop-loss ₹%.2f, target ₹%.2f, %d lot(s), exit by %s. %s %s",
                                card.action, card.trading_symbol, card.entry, card.stop_loss, card.target,
                                card.lots, card.exit_by, "" if card.status == "TAKE" else f"[{card.status}]",
                                card.reason)
            except Exception as e:
                if not self.gate.hit("option chain", e):
                    log.warning("breakout card %s failed: %s", symbol, e)

    def _paper_card(self, card, info: dict, exp) -> None:
        """Offer the alert to paper trading (a simulated trade, or the reason it is skipped). Never stops alerts."""
        if self.paper is None:
            return
        try:
            self.paper.on_card(card.as_dict(), exchange=info.get("exchange", "NSE"),
                               expiry=exp.isoformat() if hasattr(exp, "isoformat") else exp)
        except Exception as e:
            log.warning("Paper trading could not handle the %s alert: %s: %s", card.underlying, type(e).__name__, e)

    def paper_loop(self) -> None:
        if self.paper is not None:
            self.paper.loop(self.stop)

    def run_job(self, job: tuple) -> None:
        kind, symbol = job[0], job[1]
        try:
            if kind == "backfill":
                self._backfill(symbol)
            elif kind == "move":
                self._cards(symbol, [job[2]])
            else:
                self._check_breakout(symbol)
        except Exception as e:
            log.warning("%s %s failed: %s: %s", kind, symbol, type(e).__name__, e)

    def drain(self) -> int:
        """Run every queued job now (tests and shutdown)."""
        n = 0
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return n
            self.run_job(job)
            n += 1

    def worker(self) -> None:
        """Backfills and breakout checks, in arrival order (a symbol's backfill always runs before its first check)."""
        while not self.stop.is_set():
            try:
                job = self.jobs.get(timeout=1.0)
            except queue.Empty:
                continue
            self.run_job(job)

    # ---- housekeeping ------------------------------------------------------------------------
    def heartbeat(self) -> None:
        """Every 5 minutes, say in plain words what is happening."""
        while not self.stop.wait(300):
            if is_market_open(self.cfg):
                feed = "streaming feed" if time.time() - self.feed_last < 60 else "polling (feed quiet)"
                log.info("Live prices: %d updates for %d symbols in the last 5 minutes (%s).", self.ticks,
                         len(self.tick_symbols), feed)
                if self.ticks == 0:
                    log.warning("No live price updates in 5 minutes (feed and polling both quiet). "
                                "Run the Health check in the dashboard.")
            self.ticks, self.tick_symbols = 0, set()

    def state(self) -> dict:
        now = time.time()
        with self.lock:
            ticks = list(self.last_tick.values())
        feed_age = now - self.feed_last if self.feed_last else None
        return {"updated": now_ist().isoformat(), "pid": os.getpid(), "started": self.started.isoformat(),
                "feed_started": self.feed_started, "feed_ok": bool(feed_age is not None and feed_age < 60),
                "feed_age_s": round(feed_age, 1) if feed_age is not None else None,
                "symbols": int(len(self.universe)), "symbols_live": sum(1 for t in ticks if now - t < 60),
                "polled_total": self.polled, "last_price_age_s": round(now - max(ticks), 1) if ticks else None,
                "market_open": is_market_open(self.cfg), "chain_ok": self.gate.ok("option chain"),
                "building_plan": self.building, "restart_at": self.restart_at.isoformat(),
                "no_price_symbols": sorted(self.bad_ltp)[:20]}

    def state_loop(self) -> None:
        """Every 10 s write data/collector_state.json for the dashboard's status bar."""
        import json

        path = ROOT / "data" / "collector_state.json"
        while not self.stop.is_set():
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.state()))
                os.replace(tmp, path)
            except Exception as e:
                log.debug("state file: %s", e)
            self.stop.wait(10)

    def live_prices(self) -> dict:
        """Every watched symbol's latest price, the change from yesterday's close, and today's open/high/low."""
        now = time.time()
        today = now_ist().date()
        rows = []
        with self.lock:
            for sym, px in self.last_price.items():
                det = self.detectors.get(sym)
                prev = det.prev_close if det else None
                b5 = self.builders5.get(sym)
                bars = [c for c in ((list(b5.done) + ([b5.current] if b5.current else [])) if b5 else [])
                        if c.start.astimezone(IST).date() == today]
                info = self.info.get(sym, {})
                rows.append({"symbol": sym, "ltp": round(px, 2), "prev_close": prev,
                             "change_pct": round((px / prev - 1) * 100, 2) if prev else None,
                             "open": bars[0].open if bars else None,
                             "high": max(c.high for c in bars) if bars else None,
                             "low": min(c.low for c in bars) if bars else None,
                             "is_index": bool(info.get("is_index")), "age_s": round(now - self.last_tick.get(sym, now), 1),
                             "early": self.early.row(sym) if self.early.day == today else None})
        return {"updated": now_ist().isoformat(), "session": today.isoformat(), "rows": rows,
                "early": self.early.summary()}

    def prices_loop(self) -> None:
        """Every 2 s write data/live_prices.json for the dashboard's live prices panel."""
        import json

        path = ROOT / "data" / "live_prices.json"
        while not self.stop.is_set():
            try:
                if self.last_price:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(self.live_prices()))
                    os.replace(tmp, path)
            except Exception as e:
                log.debug("live prices file: %s", e)
            self.stop.wait(PRICES_EVERY_S)

    def plan_loop(self) -> None:
        """Independent of prices and option chains: builds tomorrow's plan once after the close."""
        while not self.stop.is_set():
            try:
                self.maybe_build_plan()
            except Exception as e:
                log.error("Next-day plan scheduler error: %s", e)
            self.stop.wait(60)

    def maybe_restart(self) -> bool:
        """Groww tokens expire at 06:00 IST, so start afresh once a day. A plan build still running then gets
        RESTART_WAIT to finish and no more: its Groww calls fail after 06:00 anyway, and on a computer that slept, a
        build once crawled on for days and held the fresh start back, leaving the price feed on an expired login.
        The new process builds the plan again. Also starts afresh when live prices have stopped in market hours."""
        now = now_ist()
        if now >= self.restart_at and (not self.building or now >= self.restart_at + RESTART_WAIT):
            why = "daily fresh start: new Groww login, instrument list and option expiries"
            if self.building:
                why += f" (the plan build still running after {RESTART_WAIT.seconds // 60} minutes starts again)"
            self.restart(why)
            return True
        quiet = self.prices_stopped(now)
        if quiet:
            self.restart(f"no live prices for {quiet / 60:.0f} minutes of market hours: logging in to Groww again")
            return True
        return False

    def prices_stopped(self, at: datetime) -> float:
        """Seconds without a single live price (feed or polling) during market hours, once that has lasted
        QUIET_RESTART_S and was still so QUIET_CONFIRM_S later; else 0. Counted from the latest of the last price,
        this process's start and today's open, by the wall clock, so time a computer spent asleep counts too."""
        if not is_market_open(self.cfg, at):
            self.quiet_since = None
            return 0.0
        with self.lock:
            last = max(self.last_tick.values(), default=0.0)
        now = at.timestamp()
        opened = datetime.combine(at.date(), parse_hhmm(self.cfg["session"]["market_open"]), IST).timestamp()
        quiet = now - max(last, self.started.timestamp(), opened)
        if quiet < QUIET_RESTART_S:
            self.quiet_since = None
            return 0.0
        if self.quiet_since is None:
            self.quiet_since = now
            log.warning("No live prices for %.0f minutes (a computer that slept, or an expired Groww login). If none "
                        "come in within %d minutes, the collector starts afresh with a new login.", quiet / 60,
                        QUIET_CONFIRM_S // 60)
            return 0.0
        return quiet if now - self.quiet_since >= QUIET_CONFIRM_S else 0.0

    def restart_loop(self) -> None:
        while not self.stop.wait(30):
            if self.maybe_restart():
                return

    def restart(self, why: str) -> None:
        log.info("Restarting the collector (%s) ...", why)
        self.stop.set()
        rotate_log_if_big()
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:
                pass
        sys.stdout.flush()
        sys.stderr.flush()
        self._exec(sys.executable, [sys.executable, "-u", "-m", "algotrade.live"])

    # ---- option chains ----------------------------------------------------------------------
    def poll_chain(self, underlying: str, expiry) -> None:
        self.chain_limiter.acquire()
        self.limiter.acquire()
        resp = self.groww.get_option_chain(exchange=self.info.get(underlying, {}).get("exchange", "NSE"),
                                           underlying=underlying, expiry_date=expiry.isoformat())
        spot, df = chain_to_frame(resp)
        df = window(df, spot, self.cfg["universe"]["strikes_around_atm"])
        t = time.time()
        now = now_ist()
        near_close = now.time() >= dtime(15, 20)
        save_rows = near_close or t - self.rows_saved.get(underlying, 0) >= ROWS_EVERY_S
        self.store.chain(now.isoformat(), underlying, expiry.isoformat(), summary(df, spot), df, save_rows=save_rows)
        if save_rows:
            self.rows_saved[underlying] = t

    def chain_loop(self) -> None:
        rows = list(self.universe[["underlying", "nearest_expiry", "is_index"]].itertuples(index=False))
        was_open = None
        cycle = 0
        while not self.stop.is_set():
            is_open = is_market_open(self.cfg)
            if is_open != was_open:
                log.info("Market is open. Watching prices and option chains." if is_open else
                         "Market is closed (opens 09:15 IST on trading days). Waiting; the next-day plan is built after 15:35.")
                was_open = is_open
            if not is_open:
                self.stop.wait(30)
                continue
            if not self.gate.ok("option chain"):
                self.stop.wait(60)   # no access: don't hammer the API; restart after fixing the plan
                continue
            cycle += 1
            t0, ok, failed = time.time(), 0, 0
            for r in rows:
                if self.stop.is_set() or not self.gate.ok("option chain") or not is_market_open(self.cfg):
                    break
                try:
                    self.poll_chain(r.underlying, r.nearest_expiry)
                    ok += 1
                except Exception as e:  # keep going on single failures
                    failed += 1
                    if not self.gate.hit("option chain", e):
                        log.warning("Option chain for %s failed: %s", r.underlying, e)
            if ok:
                log.info("Option chains refreshed (round %d): %d symbols in %.0f s%s.", cycle, ok, time.time() - t0,
                         f", {failed} failed" if failed else "")
            elif failed:
                self.stop.wait(30)   # everything failed (network?): pause before the next round

    def maybe_build_plan(self) -> None:
        """After the close (from 15:35 IST, or any time on a non-trading day), build the next trading day's plan.
        Retries a failed build up to 3 times, 10 minutes apart. A plan built during market hours (with
        incomplete data) is rebuilt after the close."""
        from .prep import plan_date_for, run as build

        now = now_ist()
        if is_trading_day(now.date(), self.cfg) and dtime(9, 0) <= now.time() < dtime(15, 35):
            return
        pdate = plan_date_for(now, self.cfg).isoformat()
        tries = getattr(self, "_plan_tries", {})
        self._plan_tries = tries
        n, last = tries.get(pdate, (0, 0.0))
        if n >= 3 or (n and time.time() - last < 600):
            return
        have = self.store.query("SELECT built_at FROM plan_meta WHERE plan_date=?", (pdate,))
        if not have.empty:
            try:
                built = datetime.fromisoformat(str(have["built_at"].iloc[0]))
                stale = (is_trading_day(built.date(), self.cfg) and built.time() < dtime(15, 30)
                         and built.date() == now.date())
            except Exception:
                stale = False
            if not stale:
                return
        tries[pdate] = (n + 1, time.time())
        log.info("Market closed: building the next-day plan for %s (takes a few minutes) ...", pdate)
        self.building = True
        try:
            build(self.groww, self.store, self.cfg, self.limiter)
        except Exception as e:
            log.error("Next-day plan failed (attempt %d of 3): %s", n + 1, e)
        finally:
            self.building = False

    def run(self) -> None:
        for target in (self.heartbeat, self.plan_loop, self.price_poll_loop, self.state_loop, self.prices_loop,
                       self.worker, self.restart_loop, self.early.loop, self.paper_loop):
            threading.Thread(target=target, daemon=True).start()
        self.start_feed()
        self.chain_loop()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from .config import SecretError

    wait = 30
    while True:
        try:
            Collector(load_config()).run()
            return
        except SecretError as e:
            log.error("Setup problem in .env: %s", e)
            raise SystemExit(2)
        except KeyboardInterrupt:
            return
        except Exception as e:   # login / network trouble at start-up: keep trying instead of dying
            log.error("Collector could not start (%s: %s). Trying again in %d s.", type(e).__name__, e, wait)
            time.sleep(wait)
            wait = min(wait * 2, 600)


if __name__ == "__main__":
    main()
