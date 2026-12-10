# AlgoTrade (Groww options and shares signal tool)

Live NSE/BSE market data from the Groww Trade API, turned into trade **guidance**: what to buy (CE/PE or shares),
when, at what price, with stop-loss, target and size. **You place every trade yourself in the Groww app. This tool
never places orders.**

> No strategy guarantees profit. Every idea comes with its reasons, a stop-loss and a measured track record.

## It does two jobs

1. **During market hours: live breakout alerts.** It watches NIFTY, BANKNIFTY, SENSEX and every F&O stock. When one
   closes a 5-minute candle beyond its opening range (9:15–9:30), yesterday's high or low, or a tight 1-hour range,
   you get a card with the exact CE (up) or PE (down) to buy, the premium to buy near, a premium stop-loss, a 2× target,
   lots and the exit time. Alerts fire 9:30 AM–2:45 PM, once per level per day.
2. **After 3:35 PM: the next-day plan.** It scores every F&O underlying, every liquid NSE share and ETF, and MCX
   commodities on trend, momentum, volatility, volume and OI, and gives entry, stop-loss and target levels, a
   quantity sized to your risk per trade, and a plain-English "why" and "what could go wrong".

Both run in the **background collector**, which starts by itself when you open the dashboard.
Prices come from Groww's streaming feed; if the feed is quiet or fails, the collector polls prices every 5 seconds,
so alerts keep working. The plan has its own scheduler and retries a failed build up to 3 times.

## Setup (macOS / Windows / Linux)
Works with **Python 3.9 to 3.12** (the Mac's built-in Python 3.9 is fine; avoid 3.13, a `growwapi` dependency fails to build there).

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then open .env and paste YOUR keys (never share or commit this file)
```

You need a **paid** Groww Trade API plan (Monthly or Yearly): the Free Trial has no live data, option chains or
historical candles. Create an API key with TOTP at Groww Cloud > API Keys and put the key and TOTP secret in `.env`.

## Run
```bash
./start.sh                         # opens the dashboard at http://localhost:8501 and starts the collector
```
Then click **🩺 Health check**: it tests login, the instrument list, live prices, daily candles, the option chain,
the streaming feed and the collector on your account, and says exactly what to fix.

Other commands:
```bash
python -m algotrade.check_access   # the same health check in the terminal
python -m algotrade.live           # the collector on its own
python -m algotrade.prep           # build the next-day plan now
python -m pytest -q                # tests, incl. end-to-end runs against a fake Groww (tests/mockgroww.py)
python tests/demo_home.py /tmp/demo && ALGOTRADE_HOME=/tmp/demo ALGOTRADE_NO_AUTOSTART=1 python -m webapp
                                   # the dashboard on demo data, no Groww account needed
```

## The dashboard
- **⚡ Live market**: breakout alert cards (copy the option symbol in one click), today's movers, option-chain
  scanner (PCR, max pain, OI walls), and a status line showing how many symbols have fresh prices and from where.
- **🗓 Tomorrow's plan**: market mood gauge, plan summary with past win rate, ⭐ Top picks, and every F&O / stock /
  ETF idea as cards or a sortable table, with filters for direction, grade and symbol.
- **Click any card** for the full breakdown: step-by-step plan, interactive candlestick chart (EMA 20/50, volume,
  entry / stop / target / support / resistance lines, today's 1-minute chart), why it's recommended and what could
  go wrong, open interest by strike, futures buildup, the lower-cost spread alternative, and every indicator.
- **🛢 Commodities**, **🧪 Track record**, **📜 Logs** (filter by level, source, search), **🩺 Health check**.
- **⚙ Settings**: capital and risk per trade. Quantities update immediately; the collector restarts by itself.

## Analysis
- Trend: EMA 20/50/200, weekly trend, ADX(14), Supertrend(10,3), Donchian 20-day breakout, MACD direction
- Momentum: RSI(14), MACD histogram, Stochastic(14,3), relative strength vs NIFTY (20 and 60 days)
- Volatility: ATR(14), Bollinger width and %B, NR7, inside day, India VIX
- Volume: volume vs 20-day average, OBV, accumulation, Chaikin Money Flow(20), MFI(14), 20-day VWAP
- F&O: PCR and its change, max pain, call / put OI walls, OI behaviour, ATM IV and IV percentile, futures OI buildup
  (long buildup, short buildup, short covering, long unwinding) and premium, defined-risk debit spread
- Market mood (0 Extreme Fear … 100 Extreme Greed): NIFTY vs its averages, momentum, VIX, PCR, breadth, new highs/lows
- Score −100…+100 and grade A (strong) / B / C / weak; track record of the same setups on recent history

Sizing: shares are sized so a stop-loss costs about your risk per trade (`capital × risk %`, at least 1 share);
options show lots from the same rule and the cost of one lot. Nothing is hidden or filtered for cost.
Trade types: buying CE/PE and defined-risk debit spreads only (no naked option selling).
Not available from Groww's API, so not used: delivery %, sector data, FII/DII flows. MCX is guidance only (Groww's
API doesn't support MCX trading).

## Layout
| Path | What |
|---|---|
| `webapp/server.py`, `webapp/static/` | Dashboard: FastAPI + a single-page app (TradingView Lightweight Charts™) |
| `algotrade/live.py` | Collector: feed + polling fallback, breakout alerts, option-chain polling, plan scheduler |
| `algotrade/prep.py` | Next-day plan for F&O, shares, ETFs and commodities |
| `algotrade/analysis.py`, `mood.py`, `backtest_daily.py` | Analysis engine, market mood, track record |
| `algotrade/breakout.py`, `risk.py` | Breakout detector, trade cards, sizing |
| `algotrade/health.py` | Health check of every Groww feature the tool uses |
| `algotrade/auth.py`, `instruments.py`, `optionchain.py`, `candles.py`, `indicators.py` | Groww login, universe, data helpers |
| `tests/mockgroww.py` | A realistic fake Groww used by the tests and the demo |

## Safety
- Secrets live only in `.env` (gitignored). The token cache `.token_cache.json` is gitignored too.
- Groww rate limits (live data 10/s, 300/min) are respected with headroom (`config.yaml`).
- No order-placing code exists, by design: signals only. The dashboard listens on localhost only.
