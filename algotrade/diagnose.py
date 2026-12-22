"""Plain-text diagnostic report about the plan and the data behind it. Contains no keys or account details, so it
is safe to copy and share.   Run:  python -m algotrade.diagnose   (or the button on the dashboard's Health tab)."""
from __future__ import annotations

import platform
import traceback
from datetime import timedelta

import pandas as pd

PROBES = ("NIFTY", "RELIANCE", "HDFCBANK", "TCS", "SBIN", "NIFTYBEES")


def _fmt_df(df: pd.DataFrame, n: int = 8) -> str:
    if df is None or df.empty:
        return "  (none)"
    with pd.option_context("display.width", 200, "display.max_columns", 20, "display.max_colwidth", 60):
        return "\n".join("  " + l for l in df.head(n).to_string(index=False).splitlines())


def report(groww=None, store=None, cfg=None, live: bool = True) -> str:
    from .config import ROOT, load_config
    from .storage import Store
    from .timeutil import now_ist

    cfg = cfg or load_config()
    store = store or Store(ROOT / cfg["storage"]["sqlite_path"])
    out: list[str] = []
    w = out.append
    now = now_ist()
    w(f"AlgoTrade diagnostic report · {now:%Y-%m-%d %H:%M} IST · Python {platform.python_version()} · pandas {pd.__version__}")
    sh, un = cfg["shares"], cfg["universe"]
    w(f"Settings: capital {cfg['capital']:,.0f}, risk {cfg['risk']['risk_per_trade_pct']}% · flags: low liquidity "
      f"under {sh['min_turnover_cr']} cr/day, penny under ₹{sh.get('min_price', 20)} · scope {un.get('exchange', 'NSE')} "
      f"stocks + F&O; ETFs {'on' if sh.get('include_etfs') else 'off'}, SME {'on' if sh.get('include_sme') else 'off'}, "
      f"BSE indices {'on' if un.get('include_bse_indices') else 'off'}, MCX {'on' if un.get('commodities') else 'off'}")

    # ---- the last plan ------------------------------------------------------------------
    pdate, built, fno, shares, track = store.latest_plan()
    mood = store.latest_mood()
    st = mood.get("stats", {})
    w(f"\n== Last plan: {pdate} (built {built})")
    w("  " + ", ".join(f"{k}={v}" for k, v in st.items() if k != "skips_by_reason"))
    w(f"  F&O rows: {len(fno)} ({', '.join(fno['underlying'].head(12)) if not fno.empty else '-'})")
    if not shares.empty and "type" in shares:
        w(f"  Share rows: {len(shares)} ({int((shares['type'] == 'Stock').sum())} stocks, {int((shares['type'] == 'ETF').sum())} ETFs)")
    w("\n== Why symbols are missing (grouped)")
    for g in st.get("skips_by_reason", [])[:15]:
        w(f"  {g['count']:>5} [{g['stage']}] {g['reason']}  (F&O: {g['fno']}; e.g. {', '.join(g['examples'])})")
    sk = store.plan_table("plan_skips")
    if not sk.empty:
        f = sk[sk["in_fno"] == 1]
        w(f"\n  F&O symbols skipped: {len(f)}")
        w(_fmt_df(f[["symbol", "stage", "reason"]], 12))

    # ---- cache ---------------------------------------------------------------------------
    w("\n== Cached daily history")
    cnt = store.query("SELECT symbol, COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last FROM daily_candles GROUP BY symbol")
    if not cnt.empty:
        bins = pd.cut(cnt["n"], [0, 20, 59, 99, 199, 10_000], labels=["1-20", "21-59", "60-99", "100-199", "200+"])
        w("  symbols by number of days: " + ", ".join(f"{k}: {v}" for k, v in bins.value_counts().sort_index().items()))
        w(f"  last dates: {cnt['last'].value_counts().head(4).to_dict()}")
        bl = store.query("SELECT COUNT(*) AS n, SUM(open IS NULL) AS blank FROM daily_candles")
        w(f"  candles without an opening price from Groww: {int(bl['blank'].iloc[0] or 0):,} of {int(bl['n'].iloc[0]):,} "
          "(estimated from the previous close)")
        w(_fmt_df(cnt[cnt["symbol"].isin(PROBES)], 10))
        sample = store.query("SELECT * FROM daily_candles WHERE symbol='RELIANCE' ORDER BY date DESC LIMIT 4")
        w("  RELIANCE latest cached rows:")
        w(_fmt_df(sample, 4))

    # ---- track record --------------------------------------------------------------------
    tr = store.plan_table("plan_trades")
    if not tr.empty:
        w("\n== Track record trades")
        w(f"  {len(tr)} triggered; mean R {tr['r'].mean():.2f}, median R {tr['r'].median():.2f}; worst:")
        w(_fmt_df(tr.sort_values("r").head(8)[["symbol", "date", "side", "grade", "r"]], 8))

    # ---- instruments + live probes ----------------------------------------------------------
    if live:
        try:
            if groww is None:
                from .auth import get_client

                groww = get_client()
            from .instruments import download as download_instruments

            inst = download_instruments(groww)
            w(f"\n== Instruments: {len(inst):,} rows; dtypes exchange_token={inst['exchange_token'].dtype}, "
              f"underlying_exchange_token={inst['underlying_exchange_token'].dtype}")
            grp = inst.groupby(["exchange", "segment", "instrument_type"]).size().sort_values(ascending=False).head(12)
            w("  " + "; ".join(f"{'/'.join(map(str, k))}: {v}" for k, v in grp.items()))
            cols = [c for c in ("exchange", "exchange_token", "trading_symbol", "groww_symbol", "instrument_type", "segment",
                                "series", "underlying_symbol", "underlying_exchange_token", "lot_size", "expiry_date",
                                "strike_price") if c in inst.columns]
            for label, m in [("RELIANCE cash", (inst["trading_symbol"] == "RELIANCE") & (inst["segment"] == "CASH")),
                             ("RELIANCE options", (inst["underlying_symbol"] == "RELIANCE") & inst["instrument_type"].isin(["CE", "PE"])),
                             ("RELIANCE futures", (inst["underlying_symbol"] == "RELIANCE") & (inst["instrument_type"] == "FUT")),
                             ("NIFTY cash", (inst["trading_symbol"] == "NIFTY") & (inst["segment"] == "CASH"))]:
                w(f"  {label}:")
                w(_fmt_df(inst.loc[m, cols], 2))
            from .instruments import fno_universe

            u = fno_universe(inst, cfg)
            w(f"\n== F&O universe: {len(u)} underlyings ({int(u['is_index'].sum()) if not u.empty else 0} indices)")
            w(_fmt_df(u[u["underlying"].isin(PROBES)][["underlying", "exchange", "underlying_exchange_token", "groww_symbol",
                                                        "nearest_expiry", "lot_size", "fut_groww_symbol"]], 8))
            w("\n== Live candle probes (last 30 days)")
            from .analysis import analyse
            from .candles import historical_to_frame

            for sym in PROBES:
                gs = u.set_index("underlying")["groww_symbol"].get(sym) if not u.empty else None
                gs = gs or f"NSE-{sym}"
                try:
                    r = groww.get_historical_candles(exchange="NSE", segment="CASH", groww_symbol=gs,
                                                     start_time=(now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"),
                                                     end_time=now.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day")
                    c = (r or {}).get("candles") or []
                    first = c[0] if c else None
                    df = historical_to_frame(r)
                    w(f"  {sym} ({gs}): {len(c)} candles; first raw {first!r} types {[type(x).__name__ for x in (first or [])]}; "
                      f"parsed dates {df['time'].min() if not df.empty else '-'} .. {df['time'].max() if not df.empty else '-'}")
                except Exception as e:
                    w(f"  {sym} ({gs}): ERROR {type(e).__name__}: {str(e)[:150]}")
                cached = store.load_daily(sym)
                try:
                    a = analyse(cached, store.load_daily("NIFTY") if sym != "NIFTY" else None)
                    w(f"     cached {len(cached)} days -> " + ("not enough history" if not a else
                      f"score {a['score']}, turnover {a['turnover_cr']} cr, atr {a['atr_pct']:.2f}%"))
                except Exception:
                    w("     analysis error: " + traceback.format_exc().strip().splitlines()[-1])
        except Exception as e:
            w(f"\n(Live checks skipped: {type(e).__name__}: {str(e)[:200]})")

    # ---- recent warnings ---------------------------------------------------------------------------
    for name in ("prep.log", "collector.log"):
        try:
            lines = (ROOT / "data" / name).read_text(errors="ignore").splitlines()[-20000:]
        except OSError:
            continue
        bad = [l for l in lines if " WARNING " in l or " ERROR " in l][-15:]
        w(f"\n== Last warnings in {name}")
        w("\n".join("  " + l[:220] for l in bad) or "  (none)")
    return "\n".join(out)


def main() -> None:
    print(report())


if __name__ == "__main__":
    main()
