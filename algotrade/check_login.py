"""Quick connectivity check: logs in, prints profile name, NIFTY LTP and F&O universe size.
Run:  python -m algotrade.check_login"""
from .auth import get_client
from .config import load_config
from .instruments import download as download_instruments
from .instruments import fno_universe


def main() -> None:
    g = get_client()
    prof = g.get_user_profile()
    print("Logged in. Profile keys:", sorted(prof.keys()) if isinstance(prof, dict) else type(prof))
    print("NIFTY LTP:", g.get_ltp(segment=g.SEGMENT_CASH, exchange_trading_symbols=("NSE_NIFTY",)))
    uni = fno_universe(download_instruments(g), load_config())
    print(f"F&O underlyings with options: {len(uni)}")
    print(uni.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
