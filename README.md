# AlgoTrade (Groww options signal tool)

Live NSE F&O market data from the Groww Trade API, turned into CE/PE trade **guidance**:
what to buy, when, at what price, with stop-loss, target and exit time. **You place every
trade yourself in the Groww app. This tool never places orders**, in any phase.

> No strategy can guarantee profit on every trade. Every signal will come with its
> backtested record and hard risk limits (see `config.yaml`).

## Phases
1. **Read-only live data** (this version): login, full F&O universe, live index/stock prices,
   option chains with Greeks, OI walls, PCR, max pain, 1-min candles, dashboard.
2. Backtester and strategies (ORB, trend + VWAP, OI/PCR confirmation, IV filter) with real costs.
3. Live signals on the dashboard and alerts, tracked as paper trades for at least 4 weeks.
4. Trade journal: log the trades you actually took and compare them with the signals.

Trade types: buying CE/PE and defined-risk debit spreads only (no naked selling).
Sized for a ₹10k account: trades whose one-lot cost or stop-loss risk doesn't fit are skipped.

## Breakout signals (live now)
On every closed 5-minute candle of each F&O underlying, the collector checks for a breakout of:
- **ORB**: the 09:15–09:30 opening range high/low
- **PDH / PDL**: previous day's high/low
- **RANGE**: a tight 1-hour consolidation

Up breakout -> **BUY CE**, down breakout -> **BUY PE** (ATM / delta 0.40–0.65 strike, nearest expiry).
Each signal shows entry premium, stop-loss (from the breakout-failure level via delta), a 1:2 target,
lots sized to your risk per trade, and square-off time. Signals only fire 09:30–14:45 IST, once per level per day.
They appear on the dashboard and in the collector's console. Trades that don't fit ₹10k are shown as SKIP.

**Not yet backtested.** Treat them as paper trades until the step-2 backtest results are in.

## Next-day plan (after market hours)
From 3:35 PM IST the collector builds a plan for the next trading day (or click **Build / refresh plan now**,
or run `python -m algotrade.prep`). It covers **every F&O underlying and every liquid NSE share**
(price ≥ ₹20 and average daily value ≥ ₹5 cr, no upper price cap; see `shares:` in `config.yaml`). Every F&O stock and index is analysed whether or not it fits your capital; affordability is shown as a label and filter. Capital and risk % can be changed in the dashboard sidebar.

Each symbol gets a full analysis (`algotrade/analysis.py`): daily + weekly trend, EMA 20/50/200, ADX,
RSI, MACD, relative strength vs NIFTY (20 and 60 days), Bollinger squeeze / NR7 / inside day,
accumulation vs distribution volume and OBV, swing support/resistance, 52-week high/low proximity,
candlestick patterns, and a combined score (−100 to +100, grade A/B/C) with plain-language reasons.
F&O adds today's OI behaviour (put vs call writing), PCR change, max pain, ATM IV and IV percentile,
one-lot cost, and a defined-risk debit spread when a single option doesn't fit.

Dashboard sub-tabs: ⭐ Top picks · 📊 F&O options · 🏦 Shares · 🧪 Track record (backtest of the same setups
on recent history: trigger rate, win rate, average R) · 🔍 Deep-dive chart for any symbol.

**Indicators used** (daily chart, plus weekly for trend):
- Trend: EMA 20/50/200, weekly trend, ADX(14), Supertrend(10,3), Donchian 20-day breakout, MACD direction
- Momentum: RSI(14), MACD histogram, Stochastic(14,3), 20/60-day rate of change vs NIFTY (relative strength)
- Volatility: ATR(14), Bollinger band width (squeeze) and %B, NR7, inside day, India VIX (market mood)
- Volume: volume vs 20-day average, OBV, up/down-day volume (accumulation), Chaikin Money Flow(20),
  Money Flow Index(14), 20-day VWAP; for F&O: open interest, PCR, IV

**Coverage:** all NSE index and stock options, BSE index options (SENSEX, BANKEX), futures analysis for each F&O
underlying (OI buildup: long buildup / short buildup / short covering / long unwinding, and premium or discount to
spot), and MCX commodity futures (crude oil, gold, silver, natural gas, metals and minis) when Groww returns their data.
Groww's docs say MCX trading isn't available through the API yet, so commodities are best-effort guidance only.

**Market mood** (0 Extreme Fear … 100 Extreme Greed): NIFTY vs its 50-day and long-term averages, NIFTY 20-day
momentum, India VIX percentile, NIFTY PCR, advances vs declines, % of stocks above their 50-day and long-term
averages, new highs vs new lows. Shown as a gauge on the Next-day plan tab; it tilts every setup's score by up to ±5.

Not available from Groww's API, so not used: delivery %, sector classification, FII/DII data.
First run downloads ~1 year of daily data and can take 10–15 minutes; later runs use a local cache.

## Setup (Windows/macOS/Linux)
Works with **Python 3.9 to 3.12** (the Mac's built-in Python 3.9 is fine). Avoid 3.13: a `growwapi` dependency fails to build there.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then open .env and paste YOUR keys (never share or commit this file)
```

Keys: you need a **paid** Groww Trade API plan (Monthly or Yearly). The Free Trial does not include
live data, option chain or historical data, and those calls fail with "Access Forbidden". Create an API key with TOTP at
Groww Cloud > API Keys and put the API key and TOTP secret in `.env`.

## Run
Easiest: one command starts the dashboard **and** the live collector in the background:
```bash
./start.sh                         # opens http://localhost:8501 ; Ctrl+C stops both
```
The sidebar shows whether the collector is running, has Start/Restart/Stop buttons, and shows its log.

Individual commands, if you prefer:
```bash
python -m algotrade.check_access   # shows which Groww features your plan allows (OK / BLOCKED)
python -m algotrade.check_login    # verifies login, NIFTY LTP, F&O universe size
python -m algotrade.live           # starts the collector (runs during market hours, 09:15–15:30 IST)
streamlit run dashboard/app.py     # dashboard at http://localhost:8501
python -m pytest -q                # 57 tests, incl. end-to-end runs against a fake Groww (tests/mockgroww.py)
```

## Layout
| Path | What |
|---|---|
| `algotrade/auth.py` | TOTP / secret login, token cached until 06:00 IST expiry |
| `algotrade/instruments.py` | F&O universe from Groww's instruments file |
| `algotrade/optionchain.py` | Option chain normalisation, ATM, PCR, max pain, OI walls |
| `algotrade/live.py` | Feed subscriptions + rate-limited option-chain polling into SQLite |
| `algotrade/candles.py`, `indicators.py` | Candle builder, EMA/RSI/ATR/VWAP/Supertrend/opening range |
| `algotrade/breakout.py` | Breakout detector (ORB, PDH/PDL, range) and trade-card builder |
| `algotrade/analysis.py` | Daily/weekly analysis engine and combined score |
| `algotrade/mood.py` | Market mood gauge |
| `algotrade/backtest_daily.py` | Track record of next-day setups |
| `algotrade/prep.py` | Next-day plan for F&O and all liquid shares |
| `algotrade/risk.py` | Lot sizing from stop distance, daily loss / trade-count guard |
| `dashboard/app.py` | Streamlit scanner, chart, option chain and OI view |

## Safety
- Secrets live only in `.env` (gitignored). The token cache `.token_cache.json` is gitignored too.
- Groww rate limits (live data 10/s, 300/min) are respected with headroom (`config.yaml`).
- No order-placing code exists, by design: signals only.
