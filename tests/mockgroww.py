"""A realistic stand-in for the Groww API used by end-to-end tests.

Covers: instruments file (NSE stocks + ETFs + penny stock, NSE/BSE indices, India VIX, NSE/BSE index options,
stock options, futures, MCX futures and options), LTP, daily/intraday historical candles (respecting the requested
time window, with OI for F&O), option chains with Greeks/OI, and failure modes (403 plan, 429 bursts, missing data).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from datetime import time as dtime

import numpy as np
import pandas as pd

from algotrade.timeutil import IST, is_trading_day, prev_trading_day


class Forbidden(Exception):
    code = "403"


class RateLimited(Exception):
    code = "429"


class NotFound(Exception):
    code = "404"


class BadRequest(Exception):
    code = "400"


STOCKS = {  # symbol: (start price, daily drift, in F&O, lot size)
    "RELIANCE": (1300, 0.002, True, 500), "TCS": (3500, -0.002, True, 175), "HDFCBANK": (1700, 0.0015, True, 550),
    "INFY": (1500, 0.0, True, 400), "SBIN": (800, 0.0025, True, 750), "TATASTEEL": (150, -0.0025, True, 5500),
    "ITC": (420, 0.001, True, 1600), "BEL": (300, 0.003, True, 1425), "MRF": (130000, 0.001, True, 10),
    "ETERNAL": (250, 0.002, True, 2425),
    "SMALLCO": (450, 0.003, False, 1), "MIDCO": (900, -0.003, False, 1), "NEWLIST": (120, 0.004, False, 1),
    "ILLIQUID": (300, 0.002, False, 1), "PENNY": (4, 0.0, False, 1),
    "BRANDNEW": (500, 0.003, False, 1), "SUSPENDED": (80, -0.002, False, 1), "TTFSTOCK": (60, -0.004, False, 1),
    "SMEONE": (110, 0.003, False, 1200), "EMBASSY": (380, 0.0005, False, 1),
    "NIFTYBEES": (270, 0.001, False, 1), "GOLDBEES": (75, 0.002, False, 1), "BANKBETA": (66, 0.002, False, 1),
}
SERIES = {"TTFSTOCK": "BE", "SMEONE": "SM", "EMBASSY": "RR"}       # trade-for-trade, NSE Emerge SME, a REIT
HISTORY = {"NEWLIST": 70, "BRANDNEW": 30}                          # recent listings (trading days of data)
STOPPED_DAYS_AGO = {"SUSPENDED": 30}                               # no trades for the last 30 sessions
INDICES = {"NIFTY": ("NSE", 24500, 0.0008, 65, "26000"), "BANKNIFTY": ("NSE", 52000, 0.001, 30, "26009"),
           "SENSEX": ("BSE", 81000, 0.0008, 20, "1")}
MCX = {"CRUDEOIL": (6000, 0.002, 100, True), "GOLD": (76000, 0.001, 1, True), "SILVERMIC": (90000, -0.002, 1, False)}


def _walk(start, drift, n, seed, vol=0.013):
    rng = np.random.default_rng(seed)
    c = start * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    o = np.r_[start, c[:-1]] * (1 + rng.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.01, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.01, n))
    v = rng.integers(200_000, 2_000_000, n).astype(float)
    oi = np.cumsum(rng.normal(1000, 5000, n)) + 1_000_000
    return o, h, l, c, v, oi


class MockGroww:
    SEGMENT_CASH, SEGMENT_FNO = "CASH", "FNO"

    def __init__(self, today: datetime | None = None, forbid_market_data=False, forbid_chain=False,
                 rate_limit_every=0, mcx=True, zero_candles=False, extra_stocks=0, extra_fno=0, bad_ltp=(),
                 intraday=False, no_option_history=(), trend_today=None):
        self.today = today or datetime.now(IST)
        self.forbid_market_data = forbid_market_data
        self.forbid_chain = forbid_chain
        self.rate_limit_every = rate_limit_every
        self.mcx = mcx
        self.zero_candles = zero_candles   # Groww-style placeholder candles with 0 prices for stocks
        self.bad_ltp = set(bad_ltp)        # symbols whose LTP request Groww rejects (400)
        self.intraday = intraday           # past 5-minute candles for underlyings and option contracts (backtests)
        self.no_option_history = set(no_option_history)   # underlyings whose option candles Groww doesn't have
        self.calls = {"hist": 0, "chain": 0, "ltp": 0}
        # like the real market: NSE trading days only (no weekends or holidays), ending with the latest session
        # that has opened (so a build just after midnight does not see a candle for a session still to come)
        d = self.today.date()
        if not (is_trading_day(d) and self.today.time() >= dtime(9, 15)):
            d = prev_trading_day(d)
        days = [d]
        while len(days) < 420:
            days.append(prev_trading_day(days[-1]))
        self.days = [pd.Timestamp(x).tz_localize(IST) + pd.Timedelta(hours=9, minutes=15) for x in reversed(days)]
        self.series: dict[str, pd.DataFrame] = {}
        self.stocks = dict(STOCKS)
        self.series_of = dict(SERIES)
        rng = np.random.default_rng(42)
        for i in range(extra_stocks):       # a whole market for stress tests: STK0001 ... with realistic variety
            sym = f"STK{i + 1:04d}"
            price = float(rng.choice([8, 15, 45, 120, 350, 900, 2400, 6000]) * rng.uniform(0.6, 1.6))
            fno = i < extra_fno
            self.stocks[sym] = (price, float(rng.normal(0, 0.002)), fno, int(rng.choice([250, 500, 1000, 1500])) if fno else 1)
            if i % 37 == 5:
                self.series_of[sym] = "BE"
        seed = 1
        for sym, (p, d, *_r) in self.stocks.items():
            n = HISTORY.get(sym, len(self.days))
            stop = STOPPED_DAYS_AGO.get(sym, 0)
            days_ = self.days[-n:] if not stop else self.days[-n:-stop]
            self.series[sym] = self._frame(_walk(p, d, len(days_), seed), days_)
            if sym == "ILLIQUID" or (sym.startswith("STK") and seed % 3 == 0):
                self.series[sym]["volume"] = self.series[sym]["volume"] / (1000 if sym == "ILLIQUID" else 400)   # thin
            seed += 1
        for sym, (_ex, p, d, _lot, _tok) in INDICES.items():
            self.series[sym] = self._frame(_walk(p, d, len(self.days), seed, 0.009), self.days).assign(volume=np.nan)
            seed += 1
        for sym, x in (trend_today or {}).items():   # a stock in play today: gap, steady trend, 3x volume
            df = self.series[sym]
            i, pc = df.index[-1], float(df["close"].iloc[-2])
            o, c = pc * (1 + 0.25 * x), pc * (1 + x)
            df.loc[i, ["open", "close", "high", "low"]] = [o, c, max(o, c) * 1.003, min(o, c) * 0.997]
            df.loc[i, "volume"] = float(df["volume"].iloc[-11:-1].mean()) * 3
        self.series["INDIAVIX"] = self._frame(_walk(14, 0.0, len(self.days), 99, 0.04), self.days)
        for sym, (p, d, _lot, _o) in MCX.items():
            self.series["MCX:" + sym] = self._frame(_walk(p, d, len(self.days), seed), self.days)
            seed += 1
        self.expiry = (self.today + timedelta(days=(1 - self.today.weekday()) % 7 or 7)).date()

    @staticmethod
    def _frame(arr, days):
        o, h, l, c, v, oi = arr
        return pd.DataFrame({"time": days, "open": o, "high": h, "low": l, "close": c, "volume": v, "oi": oi})

    # ---- instruments -------------------------------------------------------
    def get_all_instruments(self) -> pd.DataFrame:
        rows = []
        exp = self.expiry.isoformat()
        fut_exp = (self.today + timedelta(days=20)).date().isoformat()

        def add(**k):
            base = dict(exchange="NSE", exchange_token="", trading_symbol="", groww_symbol="", name="",
                        instrument_type="EQ", segment="CASH", series="EQ", isin="", underlying_symbol=None,
                        underlying_exchange_token=None, lot_size="1", expiry_date=None, strike_price=None,
                        tick_size="0.05", freeze_quantity="", is_reserved="0", buy_allowed="1", sell_allowed="1")
            base.update(k)
            rows.append(base)

        tok = 1000
        for sym, (p, _d, fno, lot) in self.stocks.items():
            tok += 1
            name = f"{sym} LIMITED" if not sym.endswith(("BEES", "BETA")) else f"{sym} EXCHANGE TRADED FUND"
            add(exchange_token=str(tok), trading_symbol=sym, groww_symbol=f"NSE-{sym}", name=name,
                series=self.series_of.get(sym, "EQ"), lot_size=str(lot if self.series_of.get(sym) == "SM" else 1))
            if fno:
                for k in (-2, -1, 0, 1, 2):
                    strike = round(p * (1 + 0.02 * k))
                    for side in ("CE", "PE"):
                        add(exchange_token=str(tok * 100 + k + 3), trading_symbol=f"{sym}{strike}{side}",
                            groww_symbol=f"NSE-{sym}-{exp}-{strike}-{side}", instrument_type=side, segment="FNO",
                            series=None, underlying_symbol=sym, underlying_exchange_token=str(tok),
                            lot_size=str(lot), expiry_date=exp, strike_price=str(strike))
                add(exchange_token=str(tok * 100 + 50), trading_symbol=f"{sym}FUT", groww_symbol=f"NSE-{sym}-FUT",
                    instrument_type="FUT", segment="FNO", series=None, underlying_symbol=sym,
                    underlying_exchange_token=str(tok), lot_size=str(lot), expiry_date=fut_exp)
        for sym, (ex, p, _d, lot, itok) in INDICES.items():
            add(exchange=ex, exchange_token=itok, trading_symbol=sym, groww_symbol=f"{ex}-{sym}", name=sym,
                instrument_type="IDX", series=None)
            for k in range(-3, 4):
                strike = round(p / 100) * 100 + 100 * k
                for side in ("CE", "PE"):
                    add(exchange=ex, exchange_token=f"{itok}{k + 5}{side}", trading_symbol=f"{sym}{strike}{side}",
                        groww_symbol=f"{ex}-{sym}-{exp}-{strike}-{side}", instrument_type=side, segment="FNO",
                        series=None, underlying_symbol=sym, underlying_exchange_token=itok, lot_size=str(lot),
                        expiry_date=exp, strike_price=str(strike))
            add(exchange=ex, exchange_token=f"{itok}F", trading_symbol=f"{sym}FUT", groww_symbol=f"{ex}-{sym}-FUT",
                instrument_type="FUT", segment="FNO", series=None, underlying_symbol=sym,
                underlying_exchange_token=itok, lot_size=str(lot), expiry_date=fut_exp)
        add(exchange_token="26017", trading_symbol="INDIA VIX", groww_symbol="NSE-INDIAVIX", instrument_type="IDX",
            series=None)
        add(exchange_token="9001", trading_symbol="GOI2033", groww_symbol="NSE-GOI2033", name="GOVT BOND", series="GS")
        if self.mcx:
            for sym, (_p, _d, lot, has_opt) in MCX.items():
                add(exchange="MCX", exchange_token=f"M{sym}", trading_symbol=f"{sym}FUT", groww_symbol=f"MCX-{sym}-FUT",
                    instrument_type="FUT", segment="COMMODITY", series=None, underlying_symbol=sym,
                    lot_size=str(lot), expiry_date=fut_exp)
                if has_opt:
                    add(exchange="MCX", exchange_token=f"M{sym}C", trading_symbol=f"{sym}CE", groww_symbol=f"MCX-{sym}-CE",
                        instrument_type="CE", segment="COMMODITY", series=None, underlying_symbol=sym,
                        lot_size=str(lot), expiry_date=fut_exp, strike_price="1")
        return pd.DataFrame(rows)

    # ---- market data -------------------------------------------------------
    def _guard(self, kind):
        self.calls[kind] += 1
        if self.forbid_market_data:
            raise Forbidden("Access Forbidden. Your API token does not have the required roles or is invalid.")
        if self.rate_limit_every and self.calls[kind] % self.rate_limit_every == 0:
            raise RateLimited("rate limit exceeded")

    def get_ltp(self, segment, exchange_trading_symbols, timeout=None):
        self._guard("ltp")
        if self.bad_ltp & set(exchange_trading_symbols):
            raise BadRequest("invalid symbol in request")
        out = {}
        for s in exchange_trading_symbols:
            sym = s.split("_", 1)[1]
            if sym in self.series and sym != "SMALLCO":            # SMALLCO missing from the reply on purpose
                out[s] = float(self.series[sym]["close"].iloc[-1])
        return out

    def get_historical_candles(self, exchange, segment, groww_symbol, start_time, end_time, candle_interval,
                               timeout=None):
        self._guard("hist")
        parts = groww_symbol.split("-")
        if exchange == "MCX":
            key = "MCX:" + parts[1]
        else:
            key = parts[1]
        if key not in self.series:
            raise NotFound("not found")
        st, en = (pd.Timestamp(x).tz_localize(IST) for x in (start_time, end_time))
        if candle_interval != "1day":
            if not (self.intraday and candle_interval in ("5minute", "15minute")):
                return {"candles": []}  # intraday backfill: nothing (the collector builds today from ticks)
            if segment == "FNO" and groww_symbol.endswith(("CE", "PE")):
                return {"candles": self._option_5m(groww_symbol, st, en)}
            if segment == "FNO" and groww_symbol.endswith("FUT"):
                return {"candles": self._future_bars(key, groww_symbol, st, en, 15 if candle_interval == "15minute" else 5)}
            if candle_interval != "5minute":
                return {"candles": []}
            return {"candles": [[t.strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c, v, None]
                                for t, o, h, l, c, v in self._underlying_5m(key, st, en)]}
        df = self.series[key]
        d = df[(df["time"] >= st.normalize()) & (df["time"] <= en)]
        fut = groww_symbol.endswith("FUT")
        if d.empty:
            return {"candles": []}
        if self.zero_candles and segment == "CASH" and key in self.stocks:
            rows = [[int(r.time.timestamp()), r.open, r.high, r.low, r.close, r.volume, None] for r in d.itertuples()]
            if len(rows) > 30:
                rows[-12] = [rows[-12][0], 0, 0, 0, 0, 0, None]     # a zero candle inside the history
            rows.append([int((d["time"].iloc[-1] + pd.Timedelta(days=1)).timestamp()), 0.0, 0.0, 0.0, 0.0, 0, None])
            return {"candles": rows}
        return {"candles": [[int(r.time.timestamp()), r.open * (1.003 if fut else 1), r.high, r.low,
                             r.close * (1.003 if fut else 1), r.volume] + ([r.oi] if (fut or segment != "CASH") else [])
                            for r in d.itertuples()]}

    # ---- backtesting data: past 5-minute candles, expiries and contracts (expired ones too) ----------------
    def _day_path(self, key: str, day) -> list | None:
        """75 five-minute candles for one past session, from that day's open to its close (deterministic)."""
        import zlib
        cache = self.__dict__.setdefault("_paths", {})
        if (key, day) in cache:
            return cache[(key, day)]
        df = self.series[key]
        row = df[df["time"].dt.date == day]
        if row.empty:
            cache[(key, day)] = None
            return None
        o, c = float(row["open"].iloc[0]), float(row["close"].iloc[0])
        rng = np.random.default_rng(zlib.crc32(f"{key}{day}".encode()))
        n = 75
        sig = abs(c) * (0.009 if key in INDICES else 0.014) / np.sqrt(n)
        steps = rng.normal(0, sig, n)
        if rng.random() < 0.35:                     # some trending days, so breakouts happen
            steps[6:] += rng.choice([-1, 1]) * sig * 0.6
        path = o + np.cumsum(steps)
        path += np.linspace(0, 1, n) * (c - path[-1])  # end at the day's close
        t0 = pd.Timestamp(day).tz_localize(IST) + pd.Timedelta(hours=9, minutes=15)
        # volume: the day's volume spread in the usual U shape, heavier on candles that move more (own RNG, so
        # the price path is the same as before volume was added)
        vr = np.random.default_rng(zlib.crc32(f"vol{key}{day}".encode()))
        dv = float(row["volume"].iloc[0]) if pd.notna(row["volume"].iloc[0]) else 0.0
        shape = np.r_[3.0, 2.0, 1.7, 1.5, 1.4, 1.3, np.full(n - 12, 1.0), 1.3, 1.5, 1.8, 2.2, 2.8, 3.2]
        moves = np.abs(np.diff(np.r_[o, path])) / max(sig, 1e-9)
        w = shape * (0.6 + 0.4 * moves) * vr.uniform(0.7, 1.3, n)
        vols = dv * w / w.sum() if dv > 0 else np.full(n, 1000.0)
        out, prev = [], o
        for i, px in enumerate(path):
            hi = max(prev, px) + abs(rng.normal(0, sig * 0.4))
            lo = min(prev, px) - abs(rng.normal(0, sig * 0.4))
            out.append((t0 + pd.Timedelta(minutes=5 * i), prev, hi, lo, float(px), round(float(vols[i]))))
            prev = float(px)
        cache[(key, day)] = out
        return out

    def _underlying_5m(self, key, st, en) -> list:
        rows = []
        for d in sorted({t.date() for t in self.series[key]["time"] if st.normalize() <= t <= en + pd.Timedelta(days=1)}):
            for r in self._day_path(key, d) or []:
                if st <= r[0] <= en:
                    rows.append(r)
        return rows

    def _future_bars(self, key, gsym, st, en, minutes: int) -> list:
        """Futures candles (5 or 15 minutes) with open interest. A contract has data only while it is listed
        (from about three months before its expiry); OI drifts with the price on trending days."""
        import zlib
        p = gsym.split("-")
        exp = None
        if len(p) >= 4:
            try:
                exp = datetime.strptime(p[-2], "%d%b%y").date()
            except ValueError:
                return []
        rows, oi = [], 1_000_000.0 + (zlib.crc32(gsym.encode()) % 500_000)
        for d in sorted({t.date() for t in self.series[key]["time"] if st.normalize() <= t <= en + pd.Timedelta(days=1)}):
            if exp is not None and not (exp - timedelta(days=95) <= d <= exp):
                continue
            path = self._day_path(key, d) or []
            if not path:
                continue
            rng = np.random.default_rng(zlib.crc32(f"oi{gsym}{d}".encode()))
            trend = np.sign(path[-1][4] - path[0][1])
            for i in range(0, len(path), minutes // 5):
                chunk = path[i:i + minutes // 5]
                t = chunk[0][0]
                ret = chunk[-1][4] / chunk[0][1] - 1
                oi *= 1 + 0.004 * trend * abs(ret) * 100 + rng.normal(0, 0.002)
                if st <= t <= en:
                    rows.append([t.strftime("%Y-%m-%d %H:%M:%S"), chunk[0][1] * 1.003, max(c[2] for c in chunk) * 1.003,
                                 min(c[3] for c in chunk) * 1.003, chunk[-1][4] * 1.003, sum(c[5] for c in chunk) / 3,
                                 round(oi)])
        return rows

    @staticmethod
    def _bs(spot, strike, years, vol, call) -> float:
        from math import erf, exp, log, sqrt
        if years <= 0:
            return max(0.05, (spot - strike) if call else (strike - spot))
        d1 = (log(spot / strike) + 0.5 * vol * vol * years) / (vol * sqrt(years))
        d2 = d1 - vol * sqrt(years)
        N = lambda x: 0.5 * (1 + erf(x / sqrt(2)))  # noqa: E731
        v = spot * N(d1) - strike * N(d2) if call else strike * N(-d2) - spot * N(-d1)
        return max(0.05, round(v, 2))

    def _option_5m(self, gsym, st, en) -> list:
        p = gsym.split("-")
        under, strike, side = "-".join(p[1:-3]), float(p[-2]), p[-1]
        if under in self.no_option_history or under not in self.series:
            return []
        exp = datetime.strptime(p[-3], "%d%b%y").date()
        vol = 0.14 if under in INDICES else 0.30
        exp_t = pd.Timestamp(exp).tz_localize(IST) + pd.Timedelta(hours=15, minutes=30)
        rows = []
        for t, o, h, l, c, _v in self._underlying_5m(under, st, en):
            yrs = lambda x: max(0.0, (exp_t - x).total_seconds()) / (365 * 86400)  # noqa: E731
            px = [self._bs(x, strike, yrs(t + pd.Timedelta(minutes=5)), vol, side == "CE") for x in (o, h, l, c)]
            rows.append([t.strftime("%Y-%m-%d %H:%M:%S"), px[0], max(px), min(px), px[3], 500, 100000])
        return rows

    def get_expiries(self, exchange, underlying_symbol, year=None, month=None, timeout=None):
        """Index options expire every Tuesday, stock options on the last Tuesday of the month (NSE since 2025)."""
        self._guard("hist")
        y = year or self.today.year
        days = pd.date_range(f"{y}-{month or 1:02d}-01", periods=(31 if month else 366), freq="D")
        tue = [d.date() for d in days if d.weekday() == 1 and d.year == y and (not month or d.month == month)]
        if underlying_symbol not in INDICES:
            last = {}
            for d in tue:
                last[(d.year, d.month)] = d
            tue = sorted(last.values())
        return {"expiries": [d.isoformat() for d in tue]}

    def get_contracts(self, exchange, underlying_symbol, expiry_date, timeout=None):
        self._guard("hist")
        key = underlying_symbol
        if key not in self.series:
            return {"contracts": []}
        exp = date.fromisoformat(expiry_date)
        px = self.series[key]
        life = px[(px["time"].dt.date <= exp) & (px["time"].dt.date >= exp - timedelta(days=100))]
        life = life if not life.empty else px.tail(60)
        lo, hi = float(life["low"].min()) * 0.95, float(life["high"].max()) * 1.05   # every strike it ever had
        spot = float(life["close"].iloc[-1])
        step = 100 if spot > 20000 else (50 if spot > 5000 else max(1, round(spot * 0.01)))
        tag = f"{exp.day:02d}{exp.strftime('%b')}{exp.strftime('%y')}"
        fmt = lambda x: str(int(x)) if float(x).is_integer() else str(x)  # noqa: E731
        ks = np.arange(np.floor(lo / step) * step, hi + step, step)
        out = [f"{exchange}-{key}-{tag}-{fmt(k)}-{s}" for k in ks for s in ("CE", "PE")]
        return {"contracts": out}

    def get_option_chain(self, exchange, underlying, expiry_date, timeout=None):
        self._guard("chain")
        if self.forbid_chain:
            raise Forbidden("Access Forbidden")
        spot = float(self.series[underlying]["close"].iloc[-1])
        step = 100 if spot > 20000 else max(1, round(spot * 0.01))
        atm = round(spot / step) * step
        strikes = {}
        for k in range(-12, 13):
            stk = atm + k * step
            ce_ltp = max(0.5, spot - stk) + step * 0.8 * np.exp(-abs(k) / 4)
            pe_ltp = max(0.5, stk - spot) + step * 0.8 * np.exp(-abs(k) / 4)
            d = float(np.clip(0.5 - k * 0.07, 0.02, 0.98))
            strikes[str(stk)] = {
                "CE": {"trading_symbol": f"{underlying}{stk}CE", "ltp": round(ce_ltp, 2),
                       "open_interest": 50000 + 4000 * max(0, k) + (30000 if k == 4 else 0), "volume": 1000,
                       "greeks": {"delta": d, "gamma": 0.001, "theta": -5, "vega": 3, "rho": 0.1, "iv": 13 + abs(k) * 0.3}},
                "PE": {"trading_symbol": f"{underlying}{stk}PE", "ltp": round(pe_ltp, 2),
                       "open_interest": 52000 + 4000 * max(0, -k) + (35000 if k == -3 else 0), "volume": 1000,
                       "greeks": {"delta": d - 1, "gamma": 0.001, "theta": -5, "vega": 3, "rho": -0.1, "iv": 14 + abs(k) * 0.3}},
            }
        return {"underlying_ltp": spot, "strikes": strikes}

    def get_user_profile(self, timeout=None):
        return {"ucc": "TEST"}

    def get_available_margin_details(self, timeout=None):
        return {"clear_cash": 10000}


class FakeFeed:
    """Stand-in for growwapi.GrowwFeed: tests push ticks with push_index()/push_ltp()."""
    last = None
    fail = False

    def __init__(self, groww):
        if FakeFeed.fail:
            raise ConnectionError("feed server unreachable")
        self.subs = {"index": [], "ltp": []}
        self.cb = {}
        self.data = {"index": {}, "ltp": {}}
        FakeFeed.last = self

    def subscribe_index_value(self, instruments, on_data_received=None):
        self.subs["index"] += instruments
        self.cb["index"] = on_data_received

    def subscribe_ltp(self, instruments, on_data_received=None):
        self.subs["ltp"] += instruments
        self.cb["ltp"] = on_data_received

    def get_index_value(self):
        return self.data["index"]

    def get_ltp(self):
        return self.data["ltp"]

    def _push(self, kind, exchange, token, ts_ms, value, key):
        inner = {exchange: {"CASH": {str(token): {"tsInMillis": ts_ms, key: value}}}}
        # shapes as documented by Groww: get_ltp() is wrapped in {"ltp": ...}, get_index_value() is not
        self.data[kind] = {"ltp": inner} if kind == "ltp" else inner
        self.cb[kind]({"exchange": exchange, "segment": "CASH", "feed_key": str(token)})

    def push_index(self, exchange, token, ts_ms, value):
        self._push("index", exchange, token, ts_ms, value, "value")

    def push_ltp(self, exchange, token, ts_ms, value):
        self._push("ltp", exchange, token, ts_ms, value, "ltp")

    def consume(self):
        return None


class GrowwLike(MockGroww):
    """MockGroww with the daily-candle quirks seen on a real account (Dec 2026):

    - get_historical_candles ("1day") leaves the open blank (null) on every past candle; only the current session's
      candle has one. For indices the "open" is just the previous day's close. Timestamps are "YYYY-MM-DDT00:00:00".
    - get_historical_candle_data (the older endpoint, interval 1440) sends real opens, as 6-field candles stamped
      with epoch seconds at 00:00 IST, so a start time after midnight leaves out that first day.

    legacy: "ok" | "removed" (every older-endpoint call fails) | "no_index" (it doesn't know indices)."""

    def __init__(self, *a, legacy: str = "ok", **kw):
        super().__init__(*a, **kw)
        self.legacy = legacy
        self.calls["legacy"] = 0
        self.legacy_windows: list = []     # (trading_symbol, start, end) of every older-endpoint call

    def _session_open(self, key) -> pd.Timestamp:
        return self.series[key]["time"].iloc[-1].normalize()

    def get_historical_candles(self, exchange, segment, groww_symbol, start_time, end_time, candle_interval,
                               timeout=None):
        resp = super().get_historical_candles(exchange, segment, groww_symbol, start_time, end_time, candle_interval,
                                              timeout)
        if candle_interval != "1day":
            return resp
        parts = groww_symbol.split("-")
        key = "MCX:" + parts[1] if exchange == "MCX" else parts[1]
        is_index = key in INDICES or key == "INDIAVIX"
        latest = self._session_open(key)
        out, prev_close = [], None
        for c in resp.get("candles") or []:
            c = list(c)
            day = pd.Timestamp(c[0], unit="s", tz="UTC").tz_convert(IST).normalize() if isinstance(c[0], (int, float)) \
                else pd.Timestamp(c[0]).normalize()
            if is_index:
                c[1] = prev_close if prev_close is not None else c[1]
            elif day.tz_localize(None) != latest.tz_localize(None):
                c[1] = None
            prev_close = c[4]
            c[0] = day.strftime("%Y-%m-%dT00:00:00")
            out.append(c)
        return {"candles": out, "closing_price": out[-1][4] if out else None}

    def get_historical_candle_data(self, trading_symbol, exchange, segment, start_time, end_time,
                                   interval_in_minutes=None, timeout=None):
        self._guard("legacy")
        key = trading_symbol.replace(" ", "").upper()
        if self.legacy == "removed":
            raise NotFound("Not Found")
        if key not in self.series or (self.legacy == "no_index" and (key in INDICES or key == "INDIAVIX")):
            raise BadRequest("Invalid trading symbol")
        if interval_in_minutes != 1440:
            return {"candles": []}
        st, en = (pd.Timestamp(x).tz_localize(IST) for x in (start_time, end_time))
        self.legacy_windows.append((trading_symbol, st, en))
        df = self.series[key]
        day = df["time"].dt.normalize()
        d = df[(day >= st) & (day <= en)]
        return {"candles": [[int(t.timestamp()), r.open, r.high, r.low, r.close, r.volume]
                            for t, r in zip(day[d.index], d.itertuples())],
                "start_time": st.strftime("%Y-%m-%dT%H:%M:%S"), "end_time": en.strftime("%Y-%m-%dT%H:%M:%S"),
                "interval_in_minutes": 1440}
