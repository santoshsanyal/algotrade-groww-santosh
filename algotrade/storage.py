"""SQLite storage for ticks, candles and option-chain snapshots."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (ts TEXT, symbol TEXT, price REAL);
CREATE INDEX IF NOT EXISTS ix_ticks ON ticks(symbol, ts);
CREATE TABLE IF NOT EXISTS candles_1m (start TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL, ticks INT,
  PRIMARY KEY(symbol, start));
CREATE TABLE IF NOT EXISTS chain_summary (ts TEXT, underlying TEXT, expiry TEXT, spot REAL, atm REAL, pcr REAL,
  max_pain REAL, support REAL, resistance REAL);
CREATE INDEX IF NOT EXISTS ix_cs ON chain_summary(underlying, ts);
CREATE TABLE IF NOT EXISTS chain_rows (ts TEXT, underlying TEXT, expiry TEXT, strike REAL, side TEXT,
  trading_symbol TEXT, ltp REAL, oi REAL, volume REAL, delta REAL, gamma REAL, theta REAL, vega REAL, rho REAL, iv REAL);
CREATE INDEX IF NOT EXISTS ix_cr ON chain_rows(underlying, ts);
CREATE TABLE IF NOT EXISTS signals (time TEXT, underlying TEXT, action TEXT, trading_symbol TEXT, strike REAL,
  entry REAL, stop_loss REAL, target REAL, exit_by TEXT, lots INT, lot_size INT, risk_rupees REAL, reason TEXT,
  status TEXT);
CREATE TABLE IF NOT EXISTS plan_meta (plan_date TEXT PRIMARY KEY, built_at TEXT);
CREATE TABLE IF NOT EXISTS daily_candles (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
  volume REAL, PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS iv_history (underlying TEXT, date TEXT, atm_iv REAL, PRIMARY KEY(underlying, date));
"""


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.executescript(SCHEMA)
        self.lock = threading.Lock()

    def tick(self, ts: str, symbol: str, price: float) -> None:
        with self.lock:
            self.conn.execute("INSERT INTO ticks VALUES (?,?,?)", (ts, symbol, price))
            self.conn.commit()

    def candle(self, symbol: str, c) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO candles_1m VALUES (?,?,?,?,?,?,?)",
                (c.start.isoformat(), symbol, c.open, c.high, c.low, c.close, c.ticks),
            )
            self.conn.commit()

    def chain(self, ts: str, underlying: str, expiry: str, summary: dict, rows: pd.DataFrame) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO chain_summary VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, underlying, expiry, summary.get("spot"), summary.get("atm"), summary.get("pcr"),
                 summary.get("max_pain"), summary.get("support"), summary.get("resistance")),
            )
            if not rows.empty:
                r = rows.assign(ts=ts, underlying=underlying, expiry=expiry)[
                    ["ts", "underlying", "expiry", "strike", "side", "trading_symbol", "ltp", "oi", "volume",
                     "delta", "gamma", "theta", "vega", "rho", "iv"]]
                self.conn.executemany("INSERT INTO chain_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                      r.itertuples(index=False, name=None))
            self.conn.commit()

    def signal(self, card: dict) -> None:
        cols = ["time", "underlying", "action", "trading_symbol", "strike", "entry", "stop_loss", "target",
                "exit_by", "lots", "lot_size", "risk_rupees", "reason", "status"]
        with self.lock:
            self.conn.execute(f"INSERT INTO signals VALUES ({','.join('?' * len(cols))})", [card[c] for c in cols])
            self.conn.commit()

    # ---- daily candle cache -------------------------------------------------
    def save_daily(self, symbol: str, df: pd.DataFrame) -> None:
        if df.empty:
            return
        d = pd.to_datetime(df["time"]).dt.strftime("%Y-%m-%d")
        rows = list(zip([symbol] * len(df), d, df["open"], df["high"], df["low"], df["close"], df.get("volume", [None] * len(df))))
        with self.lock:
            self.conn.executemany("INSERT OR REPLACE INTO daily_candles VALUES (?,?,?,?,?,?,?)", rows)
            self.conn.commit()

    def load_daily(self, symbol: str) -> pd.DataFrame:
        df = self.query("SELECT date AS time, open, high, low, close, volume FROM daily_candles WHERE symbol=? ORDER BY date",
                        (symbol,))
        if not df.empty:
            from .candles import clean_ohlc

            df["time"] = pd.to_datetime(df["time"], errors="coerce")
            today = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
            df = df[(df["time"] >= "2000-01-01") & (df["time"] <= today + pd.Timedelta(days=1))]
            df = clean_ohlc(df)
            if not df.empty:
                df["time"] = df["time"].dt.tz_localize("Asia/Kolkata")
        return df

    def last_daily_date(self, symbol: str) -> str | None:
        r = self.query("SELECT MAX(date) AS d FROM daily_candles WHERE symbol=?", (symbol,))
        return r["d"].iloc[0] if not r.empty else None

    def save_iv(self, underlying: str, date: str, iv: float) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO iv_history VALUES (?,?,?)", (underlying, date, iv))
            self.conn.commit()

    # ---- next-day plan -----------------------------------------------------
    PLAN_TABLES = ("plan_fno", "plan_shares", "plan_track")

    def save_plan(self, plan_date: str, built_at: str, fno: pd.DataFrame, shares: pd.DataFrame,
                  track: pd.DataFrame | None = None, mood: dict | None = None,
                  extra: dict | None = None) -> None:
        import json

        with self.lock:
            self.conn.execute("CREATE TABLE IF NOT EXISTS plan_mood (json TEXT)")
            self.conn.execute("DELETE FROM plan_mood")
            if mood:
                self.conn.execute("INSERT INTO plan_mood VALUES (?)", (json.dumps(mood),))
            tables = dict(zip(self.PLAN_TABLES, (fno, shares, track if track is not None else pd.DataFrame())))
            tables.update(extra or {})
            for name, df in tables.items():
                self.conn.execute(f"DROP TABLE IF EXISTS {name}")
                if not df.empty:
                    df.to_sql(name, self.conn, index=False)
            self.conn.execute("DELETE FROM plan_meta")
            self.conn.execute("INSERT INTO plan_meta VALUES (?,?)", (plan_date, built_at))
            self.conn.commit()

    def plan_table(self, name: str) -> pd.DataFrame:
        try:
            return self.query(f"SELECT * FROM {name}")
        except Exception:
            return pd.DataFrame()

    def latest_mood(self) -> dict:
        import json

        try:
            r = self.query("SELECT json FROM plan_mood")
            return json.loads(r["json"].iloc[0]) if not r.empty else {}
        except Exception:
            return {}

    def latest_plan(self) -> tuple:
        """(plan_date, built_at, fno, shares, track)."""
        meta = self.query("SELECT * FROM plan_meta ORDER BY plan_date DESC LIMIT 1")
        if meta.empty:
            return None, None, pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        out = []
        for name in self.PLAN_TABLES:
            try:
                out.append(self.query(f"SELECT * FROM {name}"))
            except Exception:
                out.append(pd.DataFrame())
        return (meta["plan_date"].iloc[0], meta["built_at"].iloc[0], *out)

    def query(self, sql: str, params: tuple = ()) -> pd.DataFrame:
        with self.lock:
            return pd.read_sql_query(sql, self.conn, params=params)
