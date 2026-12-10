"""Check which Groww API features your token can use.
Run:  python -m algotrade.check_access"""
from __future__ import annotations

from datetime import timedelta

from .access import PLAN_HELP, is_forbidden
from .auth import get_client
from .timeutil import now_ist


def main() -> None:
    g = get_client()
    now = now_ist()
    try:
        inst = g.get_all_instruments()
        m = inst[(inst["exchange"] == "NSE") & (inst["segment"] == "CASH") & (inst["trading_symbol"] == "NIFTY")]
        nifty_gs = m["groww_symbol"].iloc[0] if not m.empty else "NSE-NIFTY"
    except Exception:
        nifty_gs = "NSE-NIFTY"
    checks = {
        "Login / profile": lambda: g.get_user_profile(),
        "Margin (account data)": lambda: g.get_available_margin_details(),
        "Live price (LTP)": lambda: g.get_ltp(segment=g.SEGMENT_CASH, exchange_trading_symbols=("NSE_NIFTY",)),
        "Historical candles": lambda: g.get_historical_candles(
            exchange="NSE", segment="CASH", groww_symbol=nifty_gs,
            start_time=(now - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S"),
            end_time=now.strftime("%Y-%m-%d %H:%M:%S"), candle_interval="1day"),
        "Expiries (backtesting)": lambda: g.get_expiries(exchange="NSE", underlying_symbol="NIFTY"),
    }
    results = {}
    for name, fn in checks.items():
        try:
            fn()
            results[name] = "OK"
        except Exception as e:
            results[name] = "BLOCKED (plan/permission)" if is_forbidden(e) else f"ERROR: {e}"
    # option chain needs an expiry date
    try:
        from .instruments import expiries_for

        exps = expiries_for(g.get_all_instruments(), "NIFTY")
        g.get_option_chain(exchange="NSE", underlying="NIFTY", expiry_date=exps[0].isoformat())
        results["Option chain"] = "OK"
    except Exception as e:
        results["Option chain"] = "BLOCKED (plan/permission)" if is_forbidden(e) else f"ERROR: {e}"

    width = max(map(len, results))
    for k, v in results.items():
        print(f"{k:<{width}}  {v}")
    if any(v.startswith("BLOCKED") for v in results.values()):
        print("\n" + PLAN_HELP)
    else:
        print("\nAll good. You can run: python -m algotrade.live")


if __name__ == "__main__":
    main()
