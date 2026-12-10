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

    def save_plan(self, plan_date: str, built_at: str, options: pd.DataFrame, equity: pd.DataFrame) -> None:
        with self.lock:
            for name, df in (("plan_options", options), ("plan_equity", equity)):
                try:
                    self.conn.execute(f"DELETE FROM {name} WHERE plan_date=?", (plan_date,))
                except sqlite3.OperationalError:
                    pass  # table not created yet
                if not df.empty:
                    df.assign(plan_date=plan_date).to_sql(name, self.conn, if_exists="append", index=False)
            self.conn.execute("INSERT OR REPLACE INTO plan_meta VALUES (?,?)", (plan_date, built_at))
            self.conn.commit()

    def latest_plan(self) -> tuple[str | None, str | None, pd.DataFrame, pd.DataFrame]:
        meta = self.query("SELECT * FROM plan_meta ORDER BY plan_date DESC LIMIT 1")
        if meta.empty:
            return None, None, pd.DataFrame(), pd.DataFrame()
        d, b = meta["plan_date"].iloc[0], meta["built_at"].iloc[0]
        out = []
        for name in ("plan_options", "plan_equity"):
            try:
                out.append(self.query(f"SELECT * FROM {name} WHERE plan_date=?", (d,)).drop(columns=["plan_date"]))
            except Exception:
                out.append(pd.DataFrame())
        return d, b, out[0], out[1]

    def query(self, sql: str, params: tuple = ()) -> pd.DataFrame:
        with self.lock:
            return pd.read_sql_query(sql, self.conn, params=params)
