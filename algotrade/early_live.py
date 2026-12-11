"""Live Early mover scanner (READ-ONLY: never places orders). Runs inside the collector.

Every 5 minutes, just after a 5-minute candle closes (9:20 to 3:30 PM), it scores every F&O stock that is at least
0.6% away from yesterday's close with algotrade.early.score, from the day's 5-minute candles (with volume) fetched
from Groww, NIFTY's candles, sector peers' live moves and, for the leading candidates, futures open interest
(near + next month). Before the open (from 8:50) it loads each stock's last sessions once, for its usual volume
pace. It has its own share of the rate limit, so live prices and alerts always have room.

Results go into data/live_prices.json (the "early" field of each row) for the dashboard's Live prices panel. The
first time a stock becomes an Early mover in a day, it is logged as EARLY MOVER.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime

import numpy as np
import pandas as pd

from . import early
from .candles import historical_to_frame
from .ratelimit import RateLimiter
from .timeutil import IST, is_trading_day, now_ist, prev_trading_day

log = logging.getLogger("algotrade.early")

SCAN_MIN_MOVE = 0.6        # % from yesterday's close for a stock to be scored
MAX_SCAN = 150             # most stocks scored per round (biggest movers first)
MAX_OI = 30                # leading candidates whose futures OI is fetched each round
OI_MIN_SCORE = 35
WARMUP_FROM = dtime(8, 50)
SCAN_DELAY_S = 20          # wait after a candle closes so Groww has it
SHARE = 0.5                # share of the collector's rate limit (the collector's own limiter still caps the total)
HIST_DAYS = 16             # calendar days of 5-minute candles for the usual volume pace
READY_SHARE = 0.5          # don't scan until at least this share of stocks has a live price and yesterday's close
PUBLISH_EVERY = 15         # first scan of the day: show scores while it runs, every this many stocks


class EarlyScanner:
    def __init__(self, coll, share: float = SHARE):
        self.c = coll
        rl = coll.cfg["rate_limits"]
        self.limiter = RateLimiter(max(1, int(int(rl["live_data_per_sec"]) * share)),
                                   max(1, int(int(rl["live_data_per_min"]) * share)))
        self.lock = threading.Lock()
        self.day: date | None = None
        self.ctx: dict[str, early.Context | None] = {}
        self.results: dict[str, dict] = {}
        self.flagged: dict[str, dict] = {}       # symbol -> the first time it became an Early mover today
        self.updated: str | None = None
        self.scanned = 0
        self.status = "starting"
        self.warmed = False
        self.last_bar: datetime | None = None
        self.failures = 0

    # ---- Groww ------------------------------------------------------------------------------------
    def _candles(self, sym: str, gsym: str, segment: str, start: datetime, end: datetime, interval="5minute") -> pd.DataFrame:
        self.limiter.acquire()
        self.c.limiter.acquire()
        resp = self.c.groww.get_historical_candles(
            exchange=self.c.info.get(sym, {}).get("exchange", "NSE"), segment=segment, groww_symbol=gsym,
            start_time=start.strftime("%Y-%m-%d %H:%M:%S"), end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
            candle_interval=interval)
        return historical_to_frame(resp or {}, need_open=True)     # as in its backtest (backtest_early)

    def _gsym(self, sym: str) -> str:
        info = self.c.info.get(sym, {})
        return info.get("groww_symbol") or f"{info.get('exchange', 'NSE')}-{sym}"

    def stocks(self) -> list[str]:
        return [s for s, i in self.c.info.items() if not i.get("is_index")]

    # ---- before the session: daily chart + usual volume pace -------------------------------------
    def _build_context(self, sym: str, today: date, hist: pd.DataFrame) -> early.Context | None:
        """Context from the last sessions' 5-minute candles (before today) and the saved daily chart."""
        if not hist.empty:
            hist = hist[hist["time"].dt.date < today]
        daily = self.c.store.load_daily(sym, need_open=False)    # only highs, lows and closes are used
        if not daily.empty:
            daily = daily[daily["time"].dt.date < today]
        daily = early.daily_from_5m(daily, hist)
        det = self.c.detectors.get(sym)
        pc = det.prev_close if det is not None and det.prev_close else None
        return early.day_context(daily, hist, prev_close=pc)

    def _load(self, sym: str, now: datetime) -> tuple[early.Context | None, pd.DataFrame]:
        """A stock's context and today's completed 5-minute candles. A stock seen for the first time today (the
        collector started after the open) gets both from ONE request, so the first scan is twice as fast."""
        today = now.date()
        gsym = self._gsym(sym)
        if sym in self.ctx:
            ctx = self.ctx[sym]
            return ctx, (self._today_bars(sym, gsym, "CASH", now) if ctx is not None else pd.DataFrame())
        df = self._candles(sym, gsym, "CASH", datetime.combine(today - timedelta(days=HIST_DAYS), dtime(9, 15), IST), now)
        if df.empty:
            ctx = self._build_context(sym, today, df)
            self.ctx[sym] = ctx
            return ctx, df
        d = df["time"].dt.date
        ctx = self._build_context(sym, today, df[d < today])
        self.ctx[sym] = ctx
        bars = df[(d == today) & (df["time"] + pd.Timedelta(minutes=5) <= now)].reset_index(drop=True)
        return ctx, bars

    def context(self, sym: str, today: date) -> early.Context | None:
        if sym in self.ctx:
            return self.ctx[sym]
        ctx = None
        try:
            prev = prev_trading_day(today, self.c.cfg)
            start = datetime.combine(today - timedelta(days=HIST_DAYS), dtime(9, 15), IST)
            hist = self._candles(sym, self._gsym(sym), "CASH", start, datetime.combine(prev, dtime(15, 30), IST))
            ctx = self._build_context(sym, today, hist)
        except Exception as e:
            if not self.c.gate.hit("historical", e):
                log.debug("early mover context %s: %s", sym, e)
            return None          # not cached: tried again next round
        self.ctx[sym] = ctx
        return ctx

    def warm_up(self, now: datetime) -> int:
        """Load every stock's context before the open (one request each), stopping at 9:15."""
        today = now.date()
        deadline = time.monotonic() + (datetime.combine(today, dtime(9, 15), IST) - now).total_seconds()
        n = 0
        for sym in self.stocks():
            if self.c.stop.is_set() or time.monotonic() >= deadline or not self.c.gate.ok("historical"):
                break
            if sym not in self.ctx:
                self.context(sym, today)
                n += 1
        return n

    # ---- one round ------------------------------------------------------------------------------
    def _today_bars(self, sym: str, gsym: str, segment: str, now: datetime) -> pd.DataFrame:
        o = datetime.combine(now.date(), dtime(9, 15), IST)
        df = self._candles(sym, gsym, segment, o, now)
        if df.empty:
            return df
        df = df[(df["time"].dt.date == now.date()) & (df["time"] + pd.Timedelta(minutes=5) <= now)]
        return df.reset_index(drop=True)

    def _oi(self, sym: str, now: datetime) -> float | None:
        info = self.c.info.get(sym, {})
        gs = [g for g in (info.get("fut_groww_symbol"), info.get("fut2_groww_symbol")) if g]
        if not gs:
            return None
        prev = prev_trading_day(now.date(), self.c.cfg)
        start = datetime.combine(prev, dtime(15, 0), IST)
        frames = []
        for g in gs:
            try:
                frames.append(self._candles(sym, g, "FNO", start, now))
            except Exception as e:
                if self.c.gate.hit("historical", e):
                    return None
                log.debug("futures OI %s %s: %s", sym, g, e)
        return early.oi_change(frames, prev, pd.Timestamp(now), minutes=5)

    def _iv_note(self, sym: str, today: date) -> str | None:
        """ATM implied volatility now vs yesterday's last reading, from the option chains the collector saves.
        Shown as a note; not part of the score (there is no past IV to test it on)."""
        try:
            q = self.c.store.query(
                "SELECT ts, strike, side, ltp, iv FROM chain_rows WHERE underlying=? AND ts >= ? AND iv > 0 "
                "ORDER BY ts", (sym, (today - timedelta(days=5)).isoformat()))
            if q.empty:
                return None
            q["d"] = q["ts"].str[:10]
            now_rows = q[q["d"] == today.isoformat()]
            old = q[q["d"] < today.isoformat()]
            if now_rows.empty or old.empty:
                return None
            px = self.c.last_price.get(sym)

            def atm_iv(rows):
                rows = rows[rows["ts"] == rows["ts"].max()]
                ref = px or float(rows["strike"].median())
                k = rows.iloc[(rows["strike"] - ref).abs().argsort()]["strike"].iloc[0]
                return float(rows[rows["strike"] == k]["iv"].mean())

            a, b = atm_iv(now_rows), atm_iv(old)
            if not (a > 0 and b > 0):
                return None
            ch = (a / b - 1) * 100
            return f"option IV {ch:+.0f}% since yesterday ({b:.0f} → {a:.0f}; not scored)" if abs(ch) >= 5 else None
        except Exception:
            return None

    def scan_once(self, now: datetime | None = None) -> int | None:
        """Score the moving stocks now. Returns how many were scored, or None if live prices aren't in yet (just
        after the collector started); then the round is tried again a few seconds later."""
        now = now or now_ist()
        today = now.date()
        if self.day != today:
            self.day, self.ctx, self.results, self.flagged, self.warmed = today, {}, {}, {}, False
            self.updated, self.scanned = None, 0
        if not self.c.gate.ok("historical"):
            self.status = "paused: Groww refused historical candles (see Health check)"
            return 0
        with self.c.lock:
            changes = {}
            for sym in self.stocks():
                det, px = self.c.detectors.get(sym), self.c.last_price.get(sym)
                if det is not None and det.prev_close and px:
                    changes[sym] = (px / det.prev_close - 1) * 100
            nifty_det, nifty_px = self.c.detectors.get("NIFTY"), self.c.last_price.get("NIFTY")
        n_stocks = len(self.stocks())
        if n_stocks and len(changes) < READY_SHARE * n_stocks:
            self.status = f"waiting for live prices ({len(changes)} of {n_stocks} stocks so far)"
            return None
        keep = {s for s, r in self.results.items() if r.get("score", 0) >= early.SHOW_SCORE} | set(self.flagged)
        cands = sorted((s for s, ch in changes.items() if abs(ch) >= SCAN_MIN_MOVE or s in keep),
                       key=lambda s: -abs(changes[s]))[:MAX_SCAN]
        nifty_chg = None
        try:
            if "NIFTY" in self.c.info and nifty_det is not None and nifty_det.prev_close:
                nb = self._today_bars("NIFTY", self._gsym("NIFTY"), "CASH", now)
                if not nb.empty:
                    nifty_chg = (float(nb["close"].iloc[-1]) / nifty_det.prev_close - 1) * 100
                elif nifty_px:
                    nifty_chg = (nifty_px / nifty_det.prev_close - 1) * 100
        except Exception as e:
            if self.c.gate.hit("historical", e):
                return 0
        sect = early.sector_moves(changes)
        prelim: dict[str, tuple] = {}
        first = self.updated is None            # nothing shown yet today: show scores while this round runs
        for i, sym in enumerate(cands, 1):
            if self.c.stop.is_set():
                break
            if i % 5 == 1:
                self.status = (f"{'first scan since the collector started' if first else 'scanning'}: "
                               f"{i - 1} of {len(cands)} moving stocks done")
            if first and prelim and i % PUBLISH_EVERY == 1:
                with self.lock:
                    self.results = {s: dict(p[2], at=now.isoformat()) for s, p in prelim.items()}
            try:
                ctx, bars = self._load(sym, now)
            except Exception as e:
                if self.c.gate.hit("historical", e):
                    break
                log.debug("early mover candles %s: %s", sym, e)
                continue
            if ctx is None or bars.empty:
                continue
            sc, npeer, sname = sect.get(sym, (None, 0, None))
            args = (ctx, bars["open"], bars["high"], bars["low"], bars["close"], bars["volume"],
                    early.bar_index(bars["time"]), nifty_chg)
            prelim[sym] = (args, (sc, npeer, sname), early.score(*args, None, sc, npeer, sname))
        lead = sorted((s for s, p in prelim.items() if p[2]["score"] >= OI_MIN_SCORE), key=lambda s: -prelim[s][2]["score"])
        results = {}
        for sym, (args, (sc, npeer, sname), r) in prelim.items():
            if sym in lead[:MAX_OI] and not self.c.stop.is_set():
                oi = self._oi(sym, now)
                if oi is not None:
                    r = early.score(*args, oi, sc, npeer, sname)
                    r["oi_chg"] = oi
            r["at"] = now.isoformat()
            if r["score"] >= early.SHOW_SCORE:
                note = self._iv_note(sym, today)
                if note:
                    r["why"] = r["why"] + [note]
            results[sym] = r
        new = []
        with self.lock:
            self.results = results
            self.scanned = len(results)
            self.updated = now.isoformat()
            for sym, r in results.items():
                if early.is_flag(r) and sym not in self.flagged:
                    self.flagged[sym] = {"symbol": sym, "time": now.isoformat(), "score": r["score"], "dir": r["dir"],
                                         "chg": r["chg"], "why": r["why"][:3]}
                    new.append((sym, r))
            self.status = (f"scored {len(results)} moving stocks at {now.strftime('%H:%M')}" if results else
                           f"no stock is {SCAN_MIN_MOVE}% away from yesterday's close yet")
        for sym, r in new:
            log.warning("EARLY MOVER: %s %s %+.1f%% (now %.2f), score %d. %s.", sym,
                        "up" if r["dir"] == "UP" else "down", r["chg"], float(args_close(prelim[sym])), r["score"],
                        "; ".join(r["why"][:4]))
        return len(results)

    # ---- for the live prices file ----------------------------------------------------------------
    def row(self, sym: str) -> dict | None:
        r = self.results.get(sym)
        if not r:
            return None
        return {"score": r["score"], "dir": r["dir"], "flag": early.is_flag(r), "why": r["why"][:6],
                "rvol": r.get("rvol"), "oi_chg": r.get("oi_chg"), "vwap": r.get("vwap"), "vwap_side": r.get("vwap_side"),
                "at": r.get("at"),
                "flagged_at": (self.flagged.get(sym) or {}).get("time"), "parts": r.get("parts")}

    def summary(self) -> dict:
        with self.lock:
            return {"updated": self.updated, "session": self.day.isoformat() if self.day else None,
                    "scanned": self.scanned, "status": self.status, "flag_score": early.FLAG_SCORE,
                    "flag_move": [early.FLAG_MIN_MOVE, early.FLAG_MAX_MOVE], "show_score": early.SHOW_SCORE,
                    "flagged": sorted(self.flagged.values(), key=lambda x: x["time"])}

    # ---- the loop ----------------------------------------------------------------------------------
    def loop(self) -> None:
        while not self.c.stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self.failures += 1
                log.warning("Early mover scan error: %s: %s", type(e).__name__, e)
            self.c.stop.wait(5)

    def tick(self, now: datetime | None = None) -> bool:
        """Run a round if one is due. Returns True if it ran."""
        now = now or now_ist()
        today = now.date()
        if not is_trading_day(today, self.c.cfg):
            return False
        t = now.time()
        if WARMUP_FROM <= t < dtime(9, 15) and not self.warmed:
            if self.day != today:
                self.day, self.ctx, self.results, self.flagged = today, {}, {}, {}
                self.updated, self.scanned = None, 0
            n = self.warm_up(now)
            self.warmed = True
            if n:
                log.info("Early mover: loaded the usual volume pace of %d stocks before the open.", n)
            return False
        if not (dtime(9, 20) <= t <= dtime(15, 30, 30)):
            return False
        bar = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
        if self.last_bar == bar or (now - bar).total_seconds() < SCAN_DELAY_S:
            return False
        t0 = time.time()
        n = self.scan_once(now)
        if n is None:                      # live prices not in yet: try this round again shortly
            return False
        self.last_bar = bar
        log.info("Early mover round at %s: %d stocks scored in %.0f s.", bar.strftime("%H:%M"), n, time.time() - t0)
        return True


def args_close(p) -> float:
    """The latest close in a prelim entry (args, sector, result)."""
    try:
        return float(pd.Series(p[0][4]).iloc[-1])
    except Exception:
        return math.nan
