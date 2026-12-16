"""Charts (headless) and the algo-bt command line, on a CSV file: no network."""

from __future__ import annotations

import matplotlib.pyplot as plt
import pandas as pd
import pytest

from algo_strategies import plotting
from algo_strategies import strategies as st
from algo_strategies.backtest import run_strategy
from algo_strategies.cli import main
from conftest import make_ohlcv


@pytest.fixture(scope="module")
def prices() -> pd.DataFrame:
    return make_ohlcv(n=1600, seed=3, start="2016-01-01")


@pytest.fixture
def csv_file(tmp_path, prices):
    path = tmp_path / "prices.csv"
    prices.to_csv(path)
    return path


def _markers(ax, marker: str) -> int:
    return sum(int(pd.Series(line.get_ydata()).notna().sum()) for line in ax.lines if line.get_marker() == marker)


@pytest.mark.parametrize("name", st.names())
def test_every_strategy_plots_with_the_right_title(prices, name):
    res = run_strategy(st.create(name), prices, start="2019-01-01")
    sig_fig, eq_fig = plotting.plot_result(res, "msft")
    ax = sig_fig.axes[0]
    assert ax.get_title().startswith("MSFT ") and "FACEBOOK" not in ax.get_title()
    assert _markers(ax, "^") == int((res.signals == 1).sum())
    assert _markers(ax, "v") == int((res.signals == -1).sum())
    assert len(sig_fig.axes) == 1 + len(st.create(name).plot_spec().panels)
    assert tuple(sig_fig.get_size_inches()) == (20, 10)
    assert "BUY AND HOLD" in eq_fig.axes[0].get_title()
    plt.close("all")


def test_macd_histogram_colours(prices):
    res = run_strategy(st.create("macd"), prices, start="2019-01-01")
    fig, _ = plotting.plot_result(res, "AAPL")
    bars = fig.axes[1].patches
    hist = res.indicators["hist"].dropna()
    assert len(bars) == len(hist)
    colours = {plotting.UP if v >= 0 else plotting.DOWN for v in hist}
    assert {plt.matplotlib.colors.to_hex(b.get_facecolor()) for b in bars} == colours
    plt.close("all")


def test_save(tmp_path, prices):
    res = run_strategy(st.create("sma"), prices, start="2019-01-01")
    fig, _ = plotting.plot_result(res, "AAPL")
    out = plotting.save(fig, tmp_path / "x" / "sma.png")
    assert out.exists() and out.stat().st_size > 10_000
    plt.close("all")


def test_cli_list(capsys):
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 23 and "Williams%R_MACD.py" in out


def test_cli_run_with_plots(capsys, csv_file, tmp_path):
    code = main(["run", "rsi", "--csv", str(csv_file), "--symbol", "AAPL", "--start", "2019-01-01",
                 "--commission-bps", "5", "--trades", "--plot", "--outdir", str(tmp_path / "plots")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Relative Strength Index (rsi) on AAPL" in out and "Sharpe" in out and "buy and hold" in out
    assert (tmp_path / "plots" / "AAPL_rsi_signals.png").exists()
    assert (tmp_path / "plots" / "AAPL_rsi_equity.png").exists()
    plt.close("all")


def test_cli_run_legacy_and_params(capsys, csv_file):
    assert main(["run", "Stochastics_MACD.py", "--csv", str(csv_file), "--legacy", "-p", "normalize=true",
                 "-p", "threshold=0.5"]) == 0
    out = capsys.readouterr().out
    assert "LEGACY" in out and "normalize=True" in out and "legacy=True" in out


def test_cli_batch_ranks_every_strategy(capsys, csv_file):
    assert main(["batch", "--csv", str(csv_file), "--start", "2019-01-01", "--sort", "total_return"]) == 0
    out = capsys.readouterr().out
    assert "ranked by Total return" in out
    for name in st.names():
        assert f"\n{name} " in out
    assert "buy_and_hold" in out


def test_cli_errors(capsys, csv_file):
    assert main(["run", "nope", "--csv", str(csv_file)]) == 2
    assert "Unknown strategy" in capsys.readouterr().err
    assert main(["run", "rsi", "--csv", str(csv_file), "-p", "colour=blue"]) == 2
    assert "no parameter" in capsys.readouterr().err
    assert main(["run", "rsi", "--csv", str(csv_file), "--start", "2030-01-01"]) == 2


def test_cli_legacy_vs_corrected_markdown(capsys, csv_file, tmp_path):
    out_csv = tmp_path / "legacy.csv"
    assert main(["legacy", "--csv", str(csv_file), "--start", "2019-01-01", "--markdown",
                 "--save-csv", str(out_csv)]) == 0
    out = capsys.readouterr().out
    assert "| Strategy | Legacy return | Corrected return |" in out
    assert "| 1. Awesome Oscillator |" in out and "| 23. Williams %R + MACD |" in out
    assert "| Buy and hold |" in out
    saved = pd.read_csv(out_csv, index_col="strategy")
    assert len(saved) == 24 and "legacy_total_return" in saved.columns
