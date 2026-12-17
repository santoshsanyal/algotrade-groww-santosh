# algo_strategies

23 technical-indicator trading strategies as a modular, vectorized, tested backtesting library.

> **Research and teaching only.** This package reads historical prices and does arithmetic on them. It has no broker
> connection and never places orders. Past results say nothing reliable about future ones.

It re-implements Nikhil Adithyan's
[Algorithmic-Trading-with-Python](https://github.com/Nikhil-Adithyan/Algorithmic-Trading-with-Python) scripts (MIT).
Each original is a standalone notebook-style file that copies the same data loader, loop-based signal generator,
position builder and plotting code. Here those pieces are shared modules. Each strategy keeps its original rules, and
the known bugs are fixed. `legacy=True` reproduces the original behaviour wherever that was cheap, so the two can be
compared side by side.

- [Install](#install) · [Quick start](#quick-start) · [Data](#data) · [How a backtest works](#how-a-backtest-works)
- [The 23 strategies](#the-23-strategies) · [What was fixed](#what-was-fixed-in-the-original-code)
- [Legacy vs corrected results](#legacy-vs-corrected-results-aapl) · [In the AlgoTrade console](#in-the-algotrade-console)
  · [Tests](#tests) · [Credits](#credits-and-licence)

## Install

Python 3.9 or newer (3.9 so the AlgoTrade console, which supports 3.9 to 3.12, can import it). From this folder:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[yfinance,dev]"      # yfinance: free daily prices without an API key
python -m pytest                      # ~270 tests, no network needed
```

Optional reference libraries for the cross-checks in `tests/test_reference.py`: `pip install -e ".[ref]"`
(TA-Lib and pandas-ta). Those tests are skipped when the libraries are missing.

## Quick start

```bash
algo-bt list                                                    # the 23 strategies
algo-bt run rsi --symbol AAPL --start 2020-01-01 --plot         # one strategy, charts saved to ./plots
algo-bt run keltner --commission-bps 5 --slippage-bps 5 --trades
algo-bt run stoch_macd -p normalize=true -p threshold=1.0       # change parameters
algo-bt run RSI.py --legacy                                     # the original script's behaviour
algo-bt batch --symbol AAPL --start 2020-01-01 --sort sharpe    # all 23 ranked, with buy-and-hold
algo-bt legacy --symbol AAPL --start 2020-01-01 --markdown      # original vs corrected, side by side
```

Strategies can be named by their registry name (`rsi`), their original file name (`RSI.py`, `Williams%R_MACD.py`) or
their catalogue number. `--csv prices.csv` reads your own data instead of an API.

From Python:

```python
from algo_strategies.backtest import BacktestConfig, compare, run_strategy
from algo_strategies.data import get_prices
from algo_strategies.strategies import create

prices = get_prices("AAPL", start="2019-01-01")              # history before the start warms up the indicators
rsi = create("rsi", n=14, lower=30, upper=70)
signals = rsi.generate_signals(prices)                        # +1 buy, -1 sell, 0 nothing, on the price index
result = run_strategy(rsi, prices, start="2020-01-01",
                      config=BacktestConfig(commission_bps=5, slippage_bps=5))
print(result.summary())                                       # strategy next to buy-and-hold
ranking = compare(prices, start="2020-01-01", sort_by="sharpe")
```

Indicators are plain functions, for example `algo_strategies.indicators.rsi(close, 14)` or
`algo_strategies.indicators.keltner(df, 20, 2.0, 10)`. Each one takes a close `Series` or an OHLC `DataFrame`
(lower-case `open/high/low/close`) and returns a `Series` or `DataFrame` on the same index.

## Data

| Source | How | Key |
|---|---|---|
| Twelve Data | `/time_series`, daily, 5000 bars, as the originals | `TWELVE_DATA_API_KEY` |
| Alpha Vantage | `TIME_SERIES_DAILY` | `ALPHA_VANTAGE_API_KEY` |
| Yahoo Finance | `yfinance` (optional extra), split-adjusted closes like Twelve Data | none |
| CSV | `--csv file.csv`, any capitalisation of Date/Open/High/Low/Close/Volume | none |

`--source auto` (the default) uses Twelve Data when its key is set, otherwise yfinance when installed, otherwise
Alpha Vantage. Keys are read only from the environment. They are never written to the cache, printed or put in an
error message, and there are no key strings or key files in the code. Downloads are cached as CSV in
`~/.cache/algo_strategies` (or `$ALGO_STRATEGIES_CACHE`) for 12 hours; `--refresh` ignores the cache.

Every indicator is computed locally, including the three the originals fetched from APIs (Stochastic and CCI from
Alpha Vantage, Aroon from Twelve Data), so no paid API is needed. To compare with the API versions,
`data.fetch_alphavantage_indicator("AAPL", "STOCH", fastkperiod=14, slowdperiod=3)` and
`data.fetch_twelvedata_indicator("AAPL", "aroon", time_period=25)` are available.

## How a backtest works

The pipeline every original script repeated, now shared:

1. **Indicators** (`indicators/`) are pure, vectorized functions. The only loop is SuperTrend's, because its
   definition is recursive, and it runs on NumPy arrays.
2. **Rules** (`strategies/`) turn indicators into raw buy and sell conditions with `crosses_above(a, b)`,
   `crosses_below(a, b)` and `held(x, bars, ...)`, all built on `.shift()`.
3. **The state machine** (`signals.state_machine`) keeps the originals' semantics. A buy fires only on the first bar
   of a new buy state, and likewise for sells, so a direction never repeats. The buy condition is checked first.
4. **Positions** (`backtest`): +1 after a buy; after a sell 0 (long-only, the default) or −1 with `allow_short`.
5. **Returns**: the position decided at bar *t*'s close is held over bar *t+1*'s close-to-close return
   (`position.shift(1) * returns`). The book **starts flat**. Commission and slippage are charged in basis points of
   the notional traded each time the position changes. With `execution="next_open"` (`--execution next_open`) the
   decision at *t*'s close is filled at *t+1*'s **open** instead: bar *t+1* earns open to close, later bars earn
   close to close, and the exit is filled at the open after the sell. That is when someone reading signals after
   the close could act. It needs an `open` column.
6. **Metrics**, each next to buy-and-hold over the same bars: total return, CAGR, annualized volatility, Sharpe,
   Sortino, max drawdown, exposure %, number of trades, win rate and average trade.

`start` sets where trading begins. Indicators are computed on all the history loaded before it, by default one year,
or ten for the five advanced strategies, so they are warmed up on the first day. The state machine starts at `start`.
A position still open on the last bar is marked to the last close and reported as an open trade. It is not forced
closed with a fake signal.

**Legacy mode** (`legacy=True` on a strategy, `--legacy` on the CLI) reproduces the originals. It uses their indicator
quirks and rules, and only the history each script fetched. The book is fully invested before the first signal,
each bar's position earns that same bar's return (look-ahead), and there are no costs. Use it only to compare.

**Batch mode** (`compare()`, `algo-bt batch`) runs every registered strategy on one symbol and prints them ranked by
any metric, with buy-and-hold as the last row.

**Plots** (`plotting.py`, `--plot`) keep the originals' look. They use matplotlib `fivethirtyeight`, figsize (20, 10),
the price on top with green `^` buys and red `v` sells, and indicator panels below with grey dashed threshold lines.
Histogram bars are `#26a69a` for positive or rising values and `#ef5350` for negative or falling ones. A second chart
shows the equity curve against buy-and-hold. Titles name the real symbol.

## The 23 strategies

Notation: SMA*n* simple moving average; EMA*n* = `ewm(span=n, adjust=False)`; RMA*n* = Wilder's smoothing,
`ewm(alpha=1/n, adjust=False)`; TR = max(H−L, |H−C₋₁|, |L−C₋₁|); ROC*n* = 100·(C − C₋ₙ)/C₋ₙ; HH*n*/LL*n* = highest
high / lowest low over *n* bars. "Crosses below X" means x[t−1] > X and x[t] < X (strict, as in the originals).
Parameter names are the ones `-p key=value` and `create(name, key=value)` accept.

### Momentum

#### 1. Awesome Oscillator: `ao` (`Awesome_Oscillator.py`)
- **Formula**: AO = SMA5(median) − SMA34(median), median = (H + L) / 2.
- **Defaults**: `fast=5`, `slow=34`.
- **Rules**: buy when AO crosses above 0; sell when it crosses below 0. The histogram is coloured by rising/falling.
- **Deviation**: the original's "median" was `close.rolling(2).median()`, the average of the last two closes. Bill
  Williams' AO uses the bar's median price (H + L) / 2. Legacy keeps the original.

#### 2. Commodity Channel Index: `cci` (`Commodity_Channel_Index.py`)
- **Formula**: TP = (H + L + C) / 3; CCI = (TP − SMA20(TP)) / (0.015 · mean absolute deviation of TP over 20 bars).
- **Defaults**: `n=20`, `lower=-150`, `upper=150`.
- **Rules**: buy when CCI crosses below −150; sell when it crosses above +150.
- **Deviation**: computed locally instead of fetched from Alpha Vantage (same definition, period 20). The original
  passed a file object as the API key (`open('api_key.txt')`), so the request could not have worked as written.

#### 3. Coppock Curve: `coppock` (`Coppock_Curve.py`)
- **Formula**: CC = WMA10(ROC14 + ROC11), linear weights 1…10.
- **Defaults**: `roc_long=14`, `roc_short=11`, `wma_n=10`, `bars=4`.
- **Rules**: buy when CC was below 0 on each of the previous 4 bars and is above 0 now; sell on the mirror.
- **Deviation**: none in the rule. The original's `cc[i-4]` read the end of the array on the first four bars;
  `.shift()` never wraps.

#### 4. Disparity Index: `disparity` (`Disparity_Index.py`)
- **Formula**: DI = 100 · (C − SMA14) / SMA14.
- **Defaults**: `n=14`, `bars=4`.
- **Rules**: the same 4-bar turn as Coppock: 4 bars below 0, then above → buy; 4 above, then below → sell.
- **Deviation**: none, apart from the wrap-around fix.

#### 5. Know Sure Thing: `kst` (`Know_Sure_Thing.py`)
- **Formula**: RCMA1 = SMA10(ROC10), RCMA2 = SMA10(ROC15), RCMA3 = SMA10(ROC20), RCMA4 = SMA15(ROC30);
  KST = RCMA1 + 2·RCMA2 + 3·RCMA3 + 4·RCMA4; signal = SMA9(KST).
- **Defaults**: `rocs=(10,15,20,30)`, `smas=(10,10,10,15)`, `signal=9`.
- **Rules**: buy when KST crosses above its signal line; sell when it crosses below.
- **Deviation**: none. Like the original, legacy mode warms up on one year of history (the script fetched from 2019).

#### 6. MACD: `macd` (`MACD.py`)
- **Formula**: MACD = EMA12 − EMA26; signal = EMA9(MACD); histogram = MACD − signal.
- **Defaults**: `fast=12`, `slow=26`, `signal=9`.
- **Rules**: buy on the first bar MACD > signal; sell on the first bar MACD < signal (a state change, not a cross
  test).
- **Deviation**: none. The original also cut its data at 2021-04-29; pass `--end 2021-04-29` to do the same.

#### 7. Relative Strength Index: `rsi` (`RSI.py`)
- **Formula**: Wilder RSI(14): average gain and loss smoothed with `ewm(com=13, adjust=False)`;
  RSI = 100 − 100 / (1 + gain / loss).
- **Defaults**: `n=14`, `lower=30`, `upper=70`.
- **Rules**: buy when RSI crosses below 30; sell when it crosses above 70.
- **Deviation**: values are blank for the first 14 bars of warm-up. The original kept every value except the first
  four rows (one from `diff`, three from `[3:]`); legacy does the same.

#### 8. Relative Vigor Index: `rvi` (`Relative_Vigor_Index.py`)
- **Formula**: num = (C−O) + 2(C−O)₋₁ + 2(C−O)₋₂ + (C−O)₋₃, den the same with (H−L);
  RVI = Σ₁₀ num / Σ₁₀ den; signal = (RVI + 2·RVI₋₁ + 2·RVI₋₂ + RVI₋₃) / 6.
- **Defaults**: `n=10`.
- **Rules**: buy when RVI crosses above its signal line; sell when it crosses below.
- **Deviation**: the original used lags 2, 3, 4 (skipping the previous bar) and SMA10(Σ₄ num / Σ₄ den). The corrected
  version is Ehlers' standard symmetric weighting with lags 1, 2, 3 (as in pandas-ta `rvgi`). Legacy keeps the
  original, including its one-year warm-up.

#### 9. Stochastic Oscillator: `stoch` (`Stochastic_Oscillator.py`)
- **Formula**: fast %K = 100 · (C − LL14) / (HH14 − LL14); slow %K = SMA3(fast %K); %D = SMA3(slow %K).
- **Defaults**: `k=14`, `smooth_k=3`, `d=3`, `lower=20`, `upper=80`.
- **Rules**: buy when %K < 20, %D < 20 and %K < %D; sell when %K > 80, %D > 80 and %K > %D.
- **Deviation**: computed locally instead of Alpha Vantage `STOCH` (fastk 14, slowk 3, slowd 3: the same slow
  stochastic). The original's API key bug is the same as CCI's.

#### 10. True Strength Index: `tsi` (`True_Strength_Index.py`)
- **Formula**: d = C.diff(); TSI = 100 · EMA13(EMA25(d)) / EMA13(EMA25(|d|)); signal = EMA12(TSI).
- **Defaults**: `long=25`, `short=13`, `signal=12`.
- **Rules**: buy when TSI crosses above its signal line; sell when it crosses below.
- **Deviation**: none. Legacy warms up on one year, as the original did.

#### 11. Williams %R: `williams_r` (`Williams_%R.py`)
- **Formula**: %R = −100 · (HH14 − C) / (HH14 − LL14).
- **Defaults**: `n=14`, `lower=-80`, `upper=-20`.
- **Rules**: buy when %R crosses below −80; sell when it crosses above −20.
- **Deviation**: none.

### Trend

#### 12. Average Directional Index: `adx` (`ADX.py`)
- **Formula** (Wilder): up = H − H₋₁, down = L₋₁ − L; +DM = up if up > down and up > 0, else 0; −DM likewise;
  +DI = 100 · RMA14(+DM) / RMA14(TR); −DI = 100 · RMA14(−DM) / RMA14(TR); DX = 100 · |+DI − −DI| / (+DI + −DI);
  ADX = RMA14(DX).
- **Defaults**: `n=14`, `level=25`.
- **Rules**: when ADX crosses above 25, buy if +DI > −DI and sell if −DI > +DI.
- **Deviation**: the original's ADX was non-standard. It used −DM = L.diff() instead of L₋₁ − L, had no
  "larger move wins" rule, and mixed an SMA ATR with EWM smoothing of the DMs and ADX. The default is Wilder's ADX
  (checked against TA-Lib). Legacy keeps the original formula.

#### 13. Aroon: `aroon` (`Aroon.py`)
- **Formula**: Up = 100 · (25 − bars since the 25-bar highest high) / 25; Down likewise with the lowest low.
- **Defaults**: `n=25`, `strong=70`, `weak=30`.
- **Rules**: buy when Up ≥ 70 and Down ≤ 30; sell when Up ≤ 30 and Down ≥ 70.
- **Deviation**: computed locally instead of fetched from Twelve Data. Ties go to the most recent bar, as in TA-Lib.

#### 14. Choppiness Index: `choppiness` (`Choppiness_Index.py`, run on TSLA)
- **Formula**: CI = 100 · log10(Σ₁₄ TR / (HH14 − LL14)) / log10(14), together with MACD(12, 26, 9).
- **Defaults**: `n=14`, `level=38.2`, `fast=12`, `slow=26`, `signal=9`. The default symbol is TSLA.
- **Rules**: only while CI < 38.2 (a trending market): buy when MACD > signal; sell when MACD < signal.
- **Deviation**: none.

### Volatility

#### 15. Bollinger Bands: `bollinger` (`Bollinger_Bands.py`)
- **Formula**: middle = SMA20; upper/lower = middle ± 2 · std20 (sample std, `ddof=1`, as pandas and the original).
- **Defaults**: `n=20`, `k=2`, `ddof=1` (TA-Lib and most charting packages use `ddof=0`).
- **Rules**: buy when the close crosses below the lower band; sell when it crosses above the upper band.
- **Deviation**: none. The bands come back as named columns, so they cannot be unpacked in the wrong order
  (see #21).

#### 16. Keltner Channel: `keltner` (`Keltner_Channel.py`)
- **Formula**: middle = EMA20 (span 20); upper/lower = middle ± 2 · ATR10 (Wilder).
- **Defaults**: `n=20`, `k=2`, `atr_n=10`.
- **Rules**: buy on bar *t* when C[t−1] < lower[t−1] and C[t] > C[t−1]; sell on bar *t* when C[t−1] > upper[t−1]
  and C[t] < C[t−1]. The rebound is confirmed on the next bar.
- **Deviation**: the original decided bar *t* using C[t+1], tomorrow's close (look-ahead), and raised an `IndexError`
  on the last bar. Its middle line `close.ewm(20).mean()` is `com=20`, about a 41-bar EMA rather than 20. Its ATR was
  `TR.ewm(alpha=1/10)` with pandas' default `adjust=True`. Legacy keeps the original bands and its look-ahead (the
  last bar simply never signals).

### Overlap

#### 17. Simple Moving Average crossover: `sma` (`Simple_Moving_Average.py`)
- **Formula**: SMA20 and SMA50.
- **Defaults**: `fast=20`, `slow=50`.
- **Rules**: buy on the first bar SMA20 > SMA50; sell on the first bar SMA50 > SMA20.
- **Deviation**: none.

#### 18. SuperTrend: `supertrend` (`SuperTrend.py`)
- **Formula**: basic bands = (H + L) / 2 ± 3 · ATR10. The final upper band takes the basic upper band when that is
  lower or when the previous close broke above it, otherwise it stays; the final lower band follows the mirror rule.
  The line is the final upper band in a downtrend and the final lower band in an uptrend, and it switches when the
  close crosses the active band.
- **Defaults**: `n=10`, `multiplier=3`.
- **Rules**: buy when the close crosses above the line; sell when it crosses below.
- **Deviation**: ATR is Wilder's ATR10. The original wrote `TR.ewm(10)`, which is `com=10` (alpha 1/11,
  `adjust=True`), and started both bands at 0. Legacy keeps both. The recursion runs on NumPy arrays instead of
  filling empty DataFrames cell by cell with `iloc`.

### Advanced, multi-indicator

The originals fetched from 2010 and plotted from 2020. Here these five warm up on ten years of history by default
and trade from `start`.

#### 19. ADX + RSI: `adx_rsi` (`ADX_RSI.py`)
- **Defaults**: `adx_n=14`, `rsi_n=14`, `adx_level=35`, `rsi_level=50`.
- **Rules**: buy when ADX > 35, +DI < −DI and RSI < 50; sell when ADX > 35, +DI > −DI and RSI > 50.
- **Deviation**: Wilder ADX and warmed-up RSI by default; legacy uses the original ADX and RSI formulas.

#### 20. Bollinger Bands + Keltner Channel + RSI: `bb_kc_rsi` (`BollingerBands_KeltnerChannel_RSI.py`)
- **Defaults**: BB `bb_n=20`, `bb_k=2`; KC `kc_n=20`, `kc_k=2`, `kc_atr_n=10`; RSI `rsi_n=14`, `lower=30`,
  `upper=70`; `mode="expansion"`.
- **Rules**: while the band condition holds, buy when RSI < 30 and sell when RSI > 70.
- **Deviation**: the original's condition `lower_bb < kc_lower and upper_bb > kc_upper` was called a squeeze, but it
  means Bollinger Bands *outside* Keltner, which is an expansion. A classic squeeze is BB *inside* KC. The default
  stays `mode="expansion"` to match the original; `mode="squeeze"` flips it. The Keltner bands use the corrected
  definition (#16) unless in legacy mode.

#### 21. Bollinger Bands + Stochastic: `bb_stoch` (`BollingerBands_Stochastic.py`)
- **Formula**: BB(20, 2) and a fast stochastic computed locally: %K = 100 · (C − LL14) / (HH14 − LL14), %D = SMA3(%K).
- **Defaults**: `bb_n=20`, `bb_k=2`, `k=14`, `d=3`, `lower=30`, `upper=70`.
- **Rules**: buy when %K and %D both cross below 30 and the close is below the lower band; sell when both cross above
  70 and the close is above the upper band.
- **Deviation**: two original bugs are fixed. `get_bb` returned `(upper, lower, middle)` but was unpacked as
  `upper, middle, lower`, so the original's "lower band" was really the SMA. The original also overwrote the last
  signal with a sell to close the position; here the backtester reports a position still open at the end. Legacy
  keeps both bugs.

#### 22. Stochastic + MACD: `stoch_macd` (`Stochastics_MACD.py`)
- **Defaults**: `k=14`, `d=3` (fast stochastic), `lower=30`, `upper=70`, MACD `fast=12`, `slow=26`, `signal=9`,
  `threshold=2.0`, `normalize=False`.
- **Rules**: buy when %K and %D are below 30 and MACD and its signal are below −2; sell when %K and %D are above 70
  and MACD and its signal are above +2. A sell only counts after a first buy.
- **Deviation**: the fixed ±2 is in dollars, so it means different things for a $20 and a $500 stock.
  `normalize=True` measures MACD as a percentage of the close, so `threshold` becomes a percentage (try 1.0).
  The default keeps the original thresholds.

#### 23. Williams %R + MACD: `williams_r_macd` (`Williams%R_MACD.py`)
- **Defaults**: `n=14`, `level=-50`, MACD `fast=12`, `slow=26`, `signal=9`.
- **Rules**: buy when %R crosses below −50 while MACD > signal; sell when %R crosses above −50 while MACD < signal.
- **Deviation**: none.

> The task description's rows for ADX (#12) and TSI (#10) were cut off; their rules above are the original scripts'.

## What was fixed in the original code

| Issue in the originals | Fix here | Legacy option |
|---|---|---|
| `strat_rets = position * rets` applies day *t*'s decision to day *t*'s return (look-ahead) | `position.shift(1) * rets` | `BacktestConfig(legacy=True)` |
| The position list starts at 1 (`if signal > 1` is never true), so every strategy is invested before its first buy | Start flat | legacy starts invested |
| `x[i-1]` (and `x[i-4]`) on the first bars reads the end of the array | `.shift()` comparisons, never wrap | not reproduced (indicators are NaN there, so results match) |
| Keltner reads tomorrow's close and crashes on the last bar | Confirm on the next bar | `keltner(legacy=True)` |
| Stochastic and CCI put `open('api_key.txt')` (a file object) in the URL | Keys from `TWELVE_DATA_API_KEY` / `ALPHA_VANTAGE_API_KEY`; all indicators local | n/a |
| `series[i]` positional access (deprecated in pandas 2) | Vectorized, or NumPy arrays | n/a |
| BB + Stochastic unpacks the bands in the wrong order | Named columns | `bb_stoch(legacy=True)` |
| BB + KC "squeeze" is really an expansion | `mode="expansion" \| "squeeze"` | default is the original |
| `ewm(20)` is `com=20`, not `span=20` (Keltner middle, SuperTrend ATR) | Explicit EMA span / Wilder ATR, documented | legacy keeps `com` |
| Non-standard ADX | Wilder's ADX | `adx(legacy=True)` |
| RVI uses lags 2, 3, 4 | Lags 1, 2, 3 (Ehlers) | `rvi(legacy=True)` |
| AO uses a 2-bar median of the close | (H + L) / 2 | `ao(legacy=True)` |
| Stochastic + MACD's ±2 depends on the price scale | `threshold` and `normalize` parameters | default is the original |
| BB + Stochastic forces the last bar to a sell | Open trade handled by the backtester | `bb_stoch(legacy=True)` |
| SuperTrend fills empty DataFrames cell by cell | NumPy arrays | n/a |
| "FACEBOOK" / "BITCOIN" titles on AAPL data, unused imports, `'YOUR API KEY'` strings, README file names that don't match | Titles name the real symbol; no unused imports or key strings | n/a |
| No costs, and cumulative return as the only metric | Commission and slippage in bps; ten metrics next to buy-and-hold | n/a |

## Legacy vs corrected results (AAPL)

<!-- legacy-table: generated by `algo-bt legacy --symbol AAPL --start 2020-01-01 --markdown` -->
_Pending: this table is generated on a machine with live prices (the build environment can't reach the price APIs),
with `algo-bt legacy --symbol AAPL --start 2020-01-01 --markdown`._
<!-- /legacy-table -->

"Legacy" is each original script as it ran: its rules and quirks, invested before the first signal, each day's
position applied to that day's return, and no costs. "Corrected" uses the fixed rules, a flat start and next-bar
returns, also with no costs so that the only differences are the fixes. Add `--commission-bps` and `--slippage-bps`
to see the corrected side after costs. The look-ahead in the legacy accounting flatters every strategy, so its
returns should not be trusted.

## In the AlgoTrade console

The console in this repository runs all 23 strategies after each next-day plan build
(`algotrade/strategy_scan.py`), on every NSE F&O stock and index, using the daily candles the plan already stored.
It backtests each strategy on each symbol with `execution="next_open"` and Indian costs (15 bps commission plus
5 bps slippage per side by default), and shows the results in its **📐 Strategies** tab and in each symbol's detail
panel. The console imports this folder straight from `src/`, so it needs no separate install. Settings live under
`strategies:` in the console's `config.yaml`. Like everything here, it only reads prices and never places orders.

## Tests

`python -m pytest` runs about 270 tests in roughly 10 seconds, with no network:

- **Indicators**: hand-computed values on small fixtures; loop-based reference implementations written straight
  from each formula; TA-Lib (SMA, EMA, WMA, RSI, MACD, Bollinger with `ddof=0`, Stochastic, Williams %R, CCI, Aroon,
  ATR, ADX/DI) and pandas-ta (AO, Coppock, KST, RVI, TSI, Choppiness) where the definitions match; no future data.
- **Strategies**: every strategy's vectorized rule is rewritten as the original's `for i in range(len(prices))`
  loop with its `signal` state variable and compared bar by bar, in corrected and legacy mode (all 23 match).
  Further checks: truncating or shocking later prices never changes an earlier signal; Keltner has no look-ahead
  while legacy does; Bollinger band ordering (lower < middle < upper); signals never repeat a direction.
- **Backtester**: hand-computed returns, costs and metrics; flat start; next-bar trading; next-open fills (by hand,
  and trades that compound to the equity curve); a sell before any buy does nothing; open trades at the end; short
  selling; batch ranking; legacy vs corrected.
- **Data, plots and CLI**: loaders against canned API replies (keys never leak into errors), cache, CSV, chart
  titles and histogram colours, and every CLI command on a CSV file.

`ruff check .` is clean.

## Credits and licence

The strategies, their rules and the original indicator code are Nikhil Adithyan's, from
[Algorithmic-Trading-with-Python](https://github.com/Nikhil-Adithyan/Algorithmic-Trading-with-Python), published
under the MIT Licence. This package re-implements and fixes them and is also MIT licensed: see [LICENSE](LICENSE).
