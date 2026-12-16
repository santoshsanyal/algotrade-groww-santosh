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
  status TEXT, kind TEXT, level REAL);
CREATE TABLE IF NOT EXISTS plan_meta (plan_date TEXT PRIMARY KEY, built_at TEXT);
CREATE TABLE IF NOT EXISTS daily_candles (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
  volume REAL, PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS iv_history (underlying TEXT, date TEXT, atm_iv REAL, PRIMARY KEY(underlying, date));
CREATE TABLE IF NOT EXISTS daily_fetch (symbol TEXT PRIMARY KEY, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS daily_version (symbol TEXT PRIMARY KEY, version INT);
CREATE INDEX IF NOT EXISTS ix_cs_ts ON chain_summary(ts);
CREATE INDEX IF NOT EXISTS ix_cr_ts ON chain_rows(ts);
CREATE INDEX IF NOT EXISTS ix_c1_start ON candles_1m(start);
CREATE INDEX IF NOT EXISTS ix_sig_time ON signals(time);
CREATE TABLE IF NOT EXISTS paper_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, time TEXT, underlying TEXT,
  kind TEXT, action TEXT, option TEXT, status TEXT, reason TEXT, pnl REAL, data TEXT);
CREATE INDEX IF NOT EXISTS ix_paper_day ON paper_trades(day);
"""


class Store:
    """One SQLite file shared by the dashboard, the collector and the plan builder (separate processes).
    WAL mode lets the dashboard read while the collector writes; the busy timeout waits out short locks
    instead of failing with 'database is locked'."""

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.lock = threading.RLock()
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass   # e.g. a network drive without WAL support: the default mode still works
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(signals)")}
        for col, typ in (("kind", "TEXT"), ("level", "REAL")):    # databases made before fast-move alerts
            if col not in cols:
                try:
                    self.conn.execute(f"ALTER TABLE signals ADD COLUMN {col} {typ}")
                    self.conn.commit()
                except sqlite3.OperationalError:
                    pass                            # another process added it first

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

    def chain(self, ts: str, underlying: str, expiry: str, summary: dict, rows: pd.DataFrame,
              save_rows: bool = True) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO chain_summary VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, underlying, expiry, summary.get("spot"), summary.get("atm"), summary.get("pcr"),
                 summary.get("max_pain"), summary.get("support"), summary.get("resistance")),
            )
            if save_rows and not rows.empty:
                r = rows.assign(ts=ts, underlying=underlying, expiry=expiry)[
                    ["ts", "underlying", "expiry", "strike", "side", "trading_symbol", "ltp", "oi", "volume",
                     "delta", "gamma", "theta", "vega", "rho", "iv"]]
                self.conn.executemany("INSERT INTO chain_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                      r.itertuples(index=False, name=None))
            self.conn.commit()

    def signal(self, card: dict) -> None:
        cols = ["time", "underlying", "action", "trading_symbol", "strike", "entry", "stop_loss", "target",
                "exit_by", "lots", "lot_size", "risk_rupees", "reason", "status", "kind", "level"]
        with self.lock:
            self.conn.execute(f"INSERT INTO signals ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              [card.get(c) for c in cols])
            self.conn.commit()

    # ---- paper trades (simulated: see algotrade/paper.py) ----------------------
    PAPER_COLS = ("day", "time", "underlying", "kind", "action", "option", "status", "reason", "pnl", "data")

    def paper_add(self, row: dict) -> int:
        with self.lock:
            cur = self.conn.execute(f"INSERT INTO paper_trades ({','.join(self.PAPER_COLS)}) VALUES "
                                    f"({','.join('?' * len(self.PAPER_COLS))})", [row.get(c) for c in self.PAPER_COLS])
            self.conn.commit()
            return int(cur.lastrowid)

    def paper_update(self, id_: int, row: dict) -> None:
        with self.lock:
            self.conn.execute(f"UPDATE paper_trades SET {', '.join(c + '=?' for c in self.PAPER_COLS)} WHERE id=?",
                              [row.get(c) for c in self.PAPER_COLS] + [int(id_)])
            self.conn.commit()

    def paper_rows(self, day: str | None = None, statuses: tuple | None = None) -> pd.DataFrame:
        """Paper trades and skipped alerts, oldest first."""
        sql, args = "SELECT * FROM paper_trades WHERE 1=1", []
        if day:
            sql += " AND day=?"
            args.append(day)
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            args += list(statuses)
        return self.query(sql + " ORDER BY id", tuple(args))

    # ---- daily candle cache -------------------------------------------------
    def save_daily(self, symbol: str, df: pd.DataFrame) -> None:
        """Insert or update daily candles. An estimated open (open_est) is stored as NULL, and a NULL open never
        overwrites a real one saved earlier (Groww's newer endpoint sends the open only for the current day)."""
        if df.empty:
            return
        d = pd.to_datetime(df["time"]).dt.strftime("%Y-%m-%d")
        op = df["open"].where(~df["open_est"].fillna(False).astype(bool)) if "open_est" in df else df["open"]
        vol = df["volume"] if "volume" in df else pd.Series(None, index=df.index, dtype=float)

        def num(x):
            return None if x is None or pd.isna(x) else float(x)

        rows = [(symbol, dt, num(o), num(h), num(l), num(c), num(v))
                for dt, o, h, l, c, v in zip(d, op, df["high"], df["low"], df["close"], vol)]
        with self.lock:
            self.conn.executemany(
                "INSERT INTO daily_candles VALUES (?,?,?,?,?,?,?) ON CONFLICT(symbol, date) DO UPDATE SET "
                "open=COALESCE(excluded.open, daily_candles.open), high=COALESCE(excluded.high, daily_candles.high), "
                "low=COALESCE(excluded.low, daily_candles.low), close=COALESCE(excluded.close, daily_candles.close), "
                "volume=COALESCE(excluded.volume, daily_candles.volume)", rows)
            self.conn.commit()

    def delete_daily(self, symbol: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM daily_candles WHERE symbol=?", (symbol,))
            self.conn.execute("DELETE FROM daily_fetch WHERE symbol=?", (symbol,))
            self.conn.execute("DELETE FROM daily_version WHERE symbol=?", (symbol,))
            self.conn.commit()

    def daily_version(self, symbol: str) -> int:
        """Format version of a symbol's cached daily history (see prep.DAILY_CACHE_VERSION); 0 if never set."""
        r = self.query("SELECT version FROM daily_version WHERE symbol=?", (symbol,))
        return int(r["version"].iloc[0]) if not r.empty and pd.notna(r["version"].iloc[0]) else 0

    def set_daily_version(self, symbol: str, version: int) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO daily_version VALUES (?,?)", (symbol, version))
            self.conn.commit()

    def mark_fetched(self, symbol: str, when: str) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO daily_fetch VALUES (?,?)", (symbol, when))
            self.conn.commit()

    def fetched_at(self, symbol: str) -> str | None:
        r = self.query("SELECT fetched_at FROM daily_fetch WHERE symbol=?", (symbol,))
        return r["fetched_at"].iloc[0] if not r.empty else None

    def daily_count(self, symbol: str) -> int:
        r = self.query("SELECT COUNT(*) AS n FROM daily_candles WHERE symbol=?", (symbol,))
        return int(r["n"].iloc[0]) if not r.empty else 0

    def load_daily(self, symbol: str, need_open: bool = False) -> pd.DataFrame:
        """Cached daily candles, oldest first. Missing opens are estimated (column open_est), see clean_ohlc;
        need_open=True leaves out the days saved without an open."""
        df = self.query("SELECT date AS time, open, high, low, close, volume FROM daily_candles WHERE symbol=? ORDER BY date",
                        (symbol,))
        if not df.empty:
            from .candles import clean_ohlc

            df["time"] = pd.to_datetime(df["time"], errors="coerce")
            today = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
            df = df[(df["time"] >= "2000-01-01") & (df["time"] <= today + pd.Timedelta(days=1))]
            df = clean_ohlc(df, need_open=need_open)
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

    def save_tables(self, tables: dict) -> None:
        """Replace whole tables (results that are rebuilt each run)."""
        with self.lock:
            for name, df in tables.items():
                self.conn.execute(f"DROP TABLE IF EXISTS {name}")
                if df is not None and not df.empty:
                    df.to_sql(name, self.conn, index=False)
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

    def prune(self, today: str) -> dict:
        """Keep the database small: option-chain rows for 3 days, chain summaries and 1-minute candles for
        30 days (the dashboard and the plan only use recent data). Returns rows deleted per table."""
        import datetime as _dt

        d = _dt.date.fromisoformat(today)
        cut = {"chain_rows": ("ts", d - _dt.timedelta(days=3)), "chain_summary": ("ts", d - _dt.timedelta(days=30)),
               "candles_1m": ("start", d - _dt.timedelta(days=30)), "ticks": ("ts", d - _dt.timedelta(days=3))}
        out = {}
        with self.lock:
            for table, (col, day) in cut.items():
                cur = self.conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (day.isoformat(),))
                out[table] = cur.rowcount
            self.conn.commit()
        return out
