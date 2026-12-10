"""A realistic stand-in for the Groww API used by end-to-end tests.

Covers: instruments file (NSE stocks + ETFs + penny stock, NSE/BSE indices, India VIX, NSE/BSE index options,
stock options, futures, MCX futures and options), LTP, daily/intraday historical candles (respecting the requested
time window, with OI for F&O), option chains with Greeks/OI, and failure modes (403 plan, 429 bursts, missing data).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from algotrade.timeutil import IST


class Forbidden(Exception):
    code = "403"


class RateLimited(Exception):
    code = "429"


class NotFound(Exception):
    code = "404"


STOCKS = {  # symbol: (start price, daily drift, in F&O, lot size)
    "RELIANCE": (1300, 0.002, True, 500), "TCS": (3500, -0.002, True, 175), "HDFCBANK": (1700, 0.0015, True, 550),
    "INFY": (1500, 0.0, True, 400), "SBIN": (800, 0.0025, True, 750), "TATASTEEL": (150, -0.0025, True, 5500),
    "ITC": (420, 0.001, True, 1600), "BEL": (300, 0.003, True, 1425), "MRF": (130000, 0.001, True, 10),
    "ETERNAL": (250, 0.002, True, 2425),
    "SMALLCO": (450, 0.003, False, 1), "MIDCO": (900, -0.003, False, 1), "NEWLIST": (120, 0.004, False, 1),
    "ILLIQUID": (300, 0.002, False, 1), "PENNY": (4, 0.0, False, 1),
    "NIFTYBEES": (270, 0.001, False, 1), "GOLDBEES": (75, 0.002, False, 1), "BANKBETA": (66, 0.002, False, 1),
}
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
                 rate_limit_every=0, mcx=True, zero_candles=False):
        self.today = today or datetime.now(IST)
        self.forbid_market_data = forbid_market_data
        self.forbid_chain = forbid_chain
        self.rate_limit_every = rate_limit_every
        self.mcx = mcx
        self.zero_candles = zero_candles   # Groww-style placeholder candles with 0 prices for stocks
        self.calls = {"hist": 0, "chain": 0, "ltp": 0}
        days = pd.bdate_range(end=self.today.date(), periods=420)
        self.days = [pd.Timestamp(d).tz_localize(IST) + pd.Timedelta(hours=9, minutes=15) for d in days]
        self.series: dict[str, pd.DataFrame] = {}
        seed = 1
        for sym, (p, d, *_r) in STOCKS.items():
            n = 70 if sym == "NEWLIST" else len(self.days)
            self.series[sym] = self._frame(_walk(p, d, n, seed), self.days[-n:])
            if sym == "ILLIQUID":
                self.series[sym]["volume"] = 100.0          # tiny traded value
            seed += 1
        for sym, (_ex, p, d, _lot, _tok) in INDICES.items():
            self.series[sym] = self._frame(_walk(p, d, len(self.days), seed, 0.009), self.days).assign(volume=np.nan)
            seed += 1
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
        for sym, (p, _d, fno, lot) in STOCKS.items():
            tok += 1
            name = f"{sym} LIMITED" if not sym.endswith(("BEES", "BETA")) else f"{sym} EXCHANGE TRADED FUND"
            add(exchange_token=str(tok), trading_symbol=sym, groww_symbol=f"NSE-{sym}", name=name)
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
        df = self.series[key]
        st, en = (pd.Timestamp(x).tz_localize(IST) for x in (start_time, end_time))
        if candle_interval != "1day":   # intraday backfill: a few 5-min candles for today
            return {"candles": []}
        d = df[(df["time"] >= st.normalize()) & (df["time"] <= en)]
        fut = groww_symbol.endswith("FUT")
        if self.zero_candles and segment == "CASH" and key in STOCKS:
            rows = [[int(r.time.timestamp()), r.open, r.high, r.low, r.close, r.volume, None] for r in d.itertuples()]
            if len(rows) > 30:
                rows[-12] = [rows[-12][0], 0, 0, 0, 0, 0, None]     # a zero candle inside the history
            rows.append([int((d["time"].iloc[-1] + pd.Timedelta(days=1)).timestamp()), 0.0, 0.0, 0.0, 0.0, 0, None])
            return {"candles": rows}
        return {"candles": [[int(r.time.timestamp()), r.open * (1.003 if fut else 1), r.high, r.low,
                             r.close * (1.003 if fut else 1), r.volume] + ([r.oi] if (fut or segment != "CASH") else [])
                            for r in d.itertuples()]}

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
