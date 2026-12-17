"""``algo-bt``: run one strategy or all of them on a symbol. Research only: it never places orders.

    algo-bt list
    algo-bt run rsi --symbol AAPL --start 2020-01-01 --plot
    algo-bt run keltner --legacy --commission-bps 5 --slippage-bps 5
    algo-bt run stoch_macd -p normalize=true -p threshold=1.0
    algo-bt batch --symbol AAPL --start 2020-01-01 --sort sharpe
    algo-bt legacy --symbol AAPL --start 2020-01-01 --markdown
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections.abc import Sequence
from pathlib import Path

import pandas as pd

from . import __version__
from .backtest import METRICS, BacktestConfig, compare, format_metrics, legacy_vs_corrected, run_strategy
from .data import SOURCES, DataError, get_prices
from .strategies import REGISTRY, get, names, parse_params


def _data_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--start", default="2020-01-01", help="first day of the backtest (default 2020-01-01)")
    p.add_argument("--end", default=None, help="last day (default: latest)")
    p.add_argument("--source", default="auto", choices=SOURCES,
                   help="auto: Twelve Data if TWELVE_DATA_API_KEY is set, else yfinance if installed")
    p.add_argument("--csv", default=None, help="read prices from this CSV file instead of an API")
    p.add_argument("--refresh", action="store_true", help="ignore the local price cache")
    p.add_argument("--legacy", action="store_true",
                   help="reproduce the original scripts (their quirks and look-ahead), for comparison only")
    p.add_argument("--commission-bps", type=float, default=0.0)
    p.add_argument("--slippage-bps", type=float, default=0.0)
    p.add_argument("--allow-short", action="store_true", help="go short on sell signals instead of flat")
    p.add_argument("--execution", default="close", choices=("close", "next_open"),
                   help="fill at the signal day's close (default, as the originals) or at the next day's open")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="algo-bt", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version=f"algo_strategies {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the strategies")
    run = sub.add_parser("run", help="backtest one strategy")
    run.add_argument("strategy", help="name (see `algo-bt list`) or original file name, e.g. RSI.py")
    run.add_argument("--symbol", default=None, help="ticker (default: the strategy's original, usually AAPL)")
    _data_args(run)
    run.add_argument("-p", "--param", action="append", default=[], metavar="KEY=VALUE", help="strategy parameter")
    run.add_argument("--trades", action="store_true", help="print every trade")
    run.add_argument("--plot", action="store_true", help="save the signal and equity charts as PNG")
    run.add_argument("--show", action="store_true", help="also open the charts in a window")
    run.add_argument("--outdir", default="plots", help="where --plot saves charts (default ./plots)")
    batch = sub.add_parser("batch", help="backtest every strategy on one symbol and rank them")
    batch.add_argument("--symbol", default="AAPL")
    _data_args(batch)
    batch.add_argument("--sort", default="sharpe", choices=list(METRICS), help="ranking column (default sharpe)")
    leg = sub.add_parser("legacy", help="every strategy as the original scripts ran it next to the corrected version")
    leg.add_argument("--symbol", default="AAPL")
    _data_args(leg)
    leg.add_argument("--markdown", action="store_true", help="print a Markdown table (for the README)")
    leg.add_argument("--save-csv", default=None, metavar="FILE", help="also save the raw numbers as CSV")
    return ap


def _load(args: argparse.Namespace, symbol: str, warmup_days: int) -> pd.DataFrame:
    fetch_from = pd.Timestamp(args.start) - pd.Timedelta(days=warmup_days)
    df = get_prices(symbol, start=fetch_from, end=args.end, source="csv" if args.csv else args.source,
                    path=args.csv, refresh=args.refresh)
    if df.empty or df.index.max() < pd.Timestamp(args.start):
        raise DataError(f"No prices for {symbol} from {args.start}")
    return df


def _config(args: argparse.Namespace) -> BacktestConfig:
    return BacktestConfig(commission_bps=args.commission_bps, slippage_bps=args.slippage_bps,
                          allow_short=args.allow_short, legacy=args.legacy, execution=args.execution)


def _cmd_list() -> int:
    width = max(len(n) for n in names())
    for n in names():
        cls = REGISTRY[n]
        print(f"{n:<{width}}  {cls.category:<10}  {cls.title:<40}  {cls.original_file}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    cls = get(args.strategy)
    params = parse_params(cls, args.param)
    if args.legacy:
        params = dataclasses.replace(params, legacy=True)
    strat = cls(params)
    symbol = args.symbol or cls.default_symbol
    prices = _load(args, symbol, cls.legacy_warmup_days if strat.legacy else cls.warmup_days)
    res = run_strategy(strat, prices, start=args.start, config=_config(args))
    first, last = res.close.index[0].date(), res.close.index[-1].date()
    print(f"{cls.title} ({cls.name}) on {symbol}, {first} to {last}, {len(res.close)} bars. "
          f"Costs {args.commission_bps + args.slippage_bps:g} bps a trade"
          f"{', LEGACY mode (original quirks and look-ahead)' if strat.legacy else ''}.")
    print(f"Parameters: {strat.params}\n")
    print(res.summary())
    if args.trades and res.trades:
        print("\n" + res.trades_frame().to_string(index=False))
    if args.plot or args.show:
        import matplotlib

        if not args.show:
            matplotlib.use("Agg")
        from . import plotting

        sig_fig, eq_fig = plotting.plot_result(res, symbol)
        tag = f"{symbol}_{cls.name}{'_legacy' if strat.legacy else ''}".replace("/", "_")
        if args.show:
            import matplotlib.pyplot as plt

            plt.show()
        for fig, kind in ((sig_fig, "signals"), (eq_fig, "equity")):
            print("Saved", plotting.save(fig, Path(args.outdir) / f"{tag}_{kind}.png"))
    print("\nResearch output on past prices, not advice. No orders are placed.")
    return 0


def _cmd_batch(args: argparse.Namespace) -> int:
    warmup = max((REGISTRY[n].legacy_warmup_days if args.legacy else REGISTRY[n].warmup_days) for n in names())
    prices = _load(args, args.symbol, warmup)
    table = compare(prices, start=args.start, config=_config(args), legacy=args.legacy, sort_by=args.sort)
    shown = format_metrics(table.T).T
    shown.insert(0, "strategy", [REGISTRY[n].title if n in REGISTRY else "Buy and hold" for n in table.index])
    shown.index = [str(n) for n in table.index]
    first = prices.index[prices.index >= pd.Timestamp(args.start)]
    print(f"{len(names())} strategies on {args.symbol}, {first[0].date()} to {first[-1].date()}, ranked by "
          f"{METRICS[args.sort][0]}. Costs {args.commission_bps + args.slippage_bps:g} bps a trade"
          f"{', LEGACY mode' if args.legacy else ''}.\n")
    with pd.option_context("display.width", 250, "display.max_columns", 20):
        print(shown.to_string())
    print("\nResearch output on past prices, not advice. No orders are placed.")
    return 0


def _pct(v: float) -> str:
    return "-" if v != v else f"{v:+.1%}"


def _cmd_legacy(args: argparse.Namespace) -> int:
    warmup = max(max(REGISTRY[n].legacy_warmup_days, REGISTRY[n].warmup_days) for n in names())
    prices = _load(args, args.symbol, warmup)
    cfg = dataclasses.replace(_config(args), legacy=False)
    table = legacy_vs_corrected(prices, start=args.start, config=cfg)
    if args.save_csv:
        table.to_csv(args.save_csv, index_label="strategy")
    window = prices.index[prices.index >= pd.Timestamp(args.start)]
    costs = args.commission_bps + args.slippage_bps
    rows, order = [], names()
    for n, r in table.iterrows():
        cls = REGISTRY.get(n)
        label = f"{order.index(n) + 1}. {cls.title}" if cls else "Buy and hold"
        rows.append([label, _pct(r["legacy_total_return"]), _pct(r["corrected_total_return"]),
                     f"{r['legacy_sharpe']:.2f}", f"{r['corrected_sharpe']:.2f}",
                     f"{int(r['legacy_trades'])}", f"{int(r['corrected_trades'])}"])
    head = ["Strategy", "Legacy return", "Corrected return", "Legacy Sharpe", "Corrected Sharpe", "Legacy trades",
            "Corrected trades"]
    print(f"{args.symbol}, {window[0].date()} to {window[-1].date()}. Legacy = the original scripts (start invested, "
          f"same-bar returns, no costs). Corrected = flat start, next-bar returns, {costs:g} bps a trade.\n")
    if args.markdown:
        print("| " + " | ".join(head) + " |")
        print("|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|")
        for row in rows:
            print("| " + " | ".join(row) + " |")
    else:
        print(pd.DataFrame(rows, columns=head).to_string(index=False))
    print("\nResearch output on past prices, not advice. No orders are placed.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "list":
            return _cmd_list()
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "legacy":
            return _cmd_legacy(args)
        return _cmd_batch(args)
    except (DataError, KeyError, ValueError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
