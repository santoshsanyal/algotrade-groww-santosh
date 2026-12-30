# AlgoTrade (Groww options and shares signal tool)

Live NSE market data from the Groww Trade API, turned into trade **guidance**: what to buy (CE/PE or shares),
when, at what price, with stop-loss, target and size. **You place every trade yourself in the Groww app. This tool
never places orders.**

> No strategy guarantees profit. Every idea comes with its reasons, a stop-loss and a measured track record.

**New here? Read the [user guide](docs/GUIDE.md):** setup, the daily routine, every tab, troubleshooting and the
safety rules, step by step with screenshots.

## It does two jobs

1. **During market hours: live breakout alerts.** It watches every NSE index with options (NIFTY, BANKNIFTY,
   FINNIFTY, MIDCPNIFTY, NIFTYNXT50) and every NSE F&O stock. When one
   closes a 5-minute candle beyond its opening range (9:15–9:30), yesterday's high or low, or a tight 1-hour range,
   you get a card with the exact CE (up) or PE (down) to buy, the premium to buy near, a premium stop-loss, a 2× target,
   lots and the exit time. Alerts fire 9:30 AM–2:45 PM, once per level per day.
   **⚡ Fast moves** alert straight from the live price, without waiting for a candle to close: when an F&O stock is
   3%, 5% or 7% away from yesterday's close (an index 1% or 2%), each step once a day (`momentum` in `config.yaml`).
   The **Live prices** panel shows every watched symbol's price and change from yesterday's close, refreshed every
   2 seconds, sorted by the biggest moves, with a search box.
   **🚀 Early movers** scores every moving F&O stock 0-100 every 5 minutes from 9:20 on the signs big intraday moves
   usually start with: volume against its usual pace for the time of day, beating NIFTY, holding VWAP, opening-range /
   yesterday's / 20-day breakouts, a holding gap, futures OI building with the price, sector peers and a squeeze
   before today. 🚀 = 70+ while 1-6% from yesterday's close (a pop-up the first time each day). It is a list of
   stocks **in play**, not a buy/sell signal: on 60 past days a quarter of the 🚀 stocks ended the day 5%+ that way
   (vs 1 in 20 of other movers), but they kept going after the flag only about half the time. **↩ Lost VWAP** marks
   a mover back on the wrong side of VWAP (from 9:40), which kept going less often. Tested on past days in Track
   record (`python -m algotrade.backtest_early --days 60`; `--reuse` re-scores the last download without Groww calls).
   **🧾 Paper trading** takes the alerts as simulated trades, **never sending an order**: only the steadier levels
   (fast moves left out, and levels that lost money in the alert test), sized so a stop-loss costs at most your risk
   per trade even if the price jumps 0.25R past it (a lot that would cost more is skipped, never forced; 10 lots at
   most), a daily loss limit that counts open trades at
   their stop, at most 2 trades a day, a stop after 2 losses in a row, break-even and half booking at +1R (or at a
   profit in rupees, such as ₹500), a trailing stop, the 2R target (or selling everything at a profit in rupees, such
   as ₹1,000, worked out to the exact price with costs) and the 3:10 PM exit, all on live option prices with slippage
   and charges. The
   same rules are replayed on the alert test's past alerts (walk-forward) with every losing trade listed
   (`python -m algotrade.paper`), with a what-if table that changes one rule at a time and checks both halves of the
   period, and `python -m algotrade.paper_report` explains where the money was made or lost. No rules can promise
   zero losses; these cap them. While the market is open, a rule or risk change that adds risk or trades waits until
   the close (lowering risk applies at once), so a session keeps the rules it started with.
2. **After 3:35 PM: the next-day plan.** It scores every F&O underlying and **every NSE stock** (series EQ, BE and
   BZ, about 2,000+) on trend, momentum, volatility, volume and OI, and gives entry, stop-loss and target levels, a
   quantity sized to your risk per trade, and a plain-English "why" and "what could go wrong". Nothing is dropped
   for being cheap or thinly traded: those are flagged (💧 low liquidity under ₹5 cr a day, penny under ₹20,
   T2T = delivery only). The plan lists every symbol it could not rate and why (new listing, suspended, no data).

**What the plan covers** is set in ⚙ Settings: NSE stocks and NSE F&O always; ETFs, SME (Emerge) stocks,
SENSEX/BANKEX (BSE) and MCX commodities are switches, off by default. Switching one off hides it at once; switching
one on rebuilds the plan to download it.

Both run in the **background collector**, which starts by itself when you open the dashboard. It knows the NSE
holiday calendar (2026 from NSE's circular; add others under `session.holidays` in `config.yaml`), and restarts
itself at 6:05 AM every day because Groww logins expire at 6:00 AM (a plan build still running then gets 30 minutes
to finish), and again whenever no live price has come in for 10 minutes of market hours. On a Mac, `./start.sh`
keeps the computer awake while it runs; closing the lid still sleeps it.
Prices come from Groww's streaming feed; if the feed is quiet or fails, the collector polls prices every 5 seconds,
so alerts keep working. The plan has its own scheduler and retries a failed build up to 3 times.

## Setup (macOS / Windows / Linux)
Works with **Python 3.9 to 3.12** (the Mac's built-in Python 3.9 is fine; avoid 3.13, a `growwapi` dependency fails to build there).
`./start.sh` creates the virtual environment and installs everything the first time; by hand it is:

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
                                   # (running it again just reopens the page; a busy port moves to the next one)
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
                                   # (--extras switches everything on; --stocks 2000 --fno 200 = a full-size market)
```

## The dashboard
- **⚡ Live market**: breakout alert cards (copy the option symbol in one click, optional sound and desktop
  notification), today's movers, option-chain scanner (PCR, max pain, OI walls), and a status line showing how many
  symbols have fresh prices and from where. Outside market hours it shows the last session.
- **🧾 Paper trades**: a popup with a sound and a desktop notification on any tab when a paper trade is taken (the
  option, buy price, stop-loss, the price it sells at, where the stop moves to break-even, and what 1 lot costs and
  risks), half booked, moved to break-even or closed;
  today's paper P&L, the daily loss limit used, open trades with their live stop (break-even or
  trailing), closed trades and every skipped alert with the reason; all paper trades so far, each with its option,
  expiry, lots, quantity, money paid, every sale, stop moves and charges (click a row); the rules (editable), with
  warnings for limits that can't work; and the rules replayed on past alerts next to "every alert, no limits", plus
  "what if you changed one rule?".
- **🗓 Tomorrow's plan**: market mood gauge, plan summary with past win rate, ⭐ Top picks (liquid stocks only), and
  every F&O / stock idea as cards or a sortable, paged table, with filters for direction, grade, liquidity and
  symbol. Search finds any symbol, including ones the plan could not rate (with the reason).
- **📐 Strategies**: 23 classic indicator strategies (SMA/EMA crossovers, MACD, RSI, Bollinger, Supertrend,
  Keltner and more, from `algo-strategies/`) run on every F&O stock and index after each plan build, on the stored
  daily candles. New buy and sell / exit signals at the last close, each with that strategy's record on the symbol
  (filled at the next open, after costs) next to holding it, how many of the 23 are long now, and which strategies
  have beaten holding most often. Guidance only; configured under `strategies:` in `config.yaml`.
- **Click any card** for the full breakdown: step-by-step plan, interactive candlestick chart (EMA 20/50, volume,
  entry / stop / target / support / resistance lines, today's 1-minute chart), why it's recommended and what could
  go wrong, open interest by strike, futures buildup, the lower-cost spread alternative, the 23 classic strategies
  on that symbol, and every indicator.
- **🧪 Track record**: **🚀 early mover score tested on past days**: for every past day and F&O stock, the score at
  9:20-11:00 from only what was known then, and what happened next: how often flagged stocks ended the day 5%+ and
  how often they kept going to 3:10 PM, compared with any stock already moving 1-6%, results by score band, how many
  of the days' 5%+ movers were flagged and how early, holding vs lost VWAP, and which signs mattered. Then **⚡ live alerts tested on past data**. One click replays the exact live alert rules on
  past 5-minute candles (every NSE index with options plus the most-traded F&O stocks, 60 days by default) and
  prices every alert with the real option's past premiums from Groww's backtesting data, expired contracts
  included. You get win rate, average R and ₹ after slippage, brokerage and taxes, the running total, and which
  levels, times, calls/puts and symbols did best, plus every past alert. It runs in the background (roughly 10–20
  minutes for 60 days), pauses while the plan builds, and uses a quarter of the rate limit during market hours.
  Below it, the next-day plan's setups tested the same way. (`python -m algotrade.backtest_alerts --days 60`)
- **🛢 Commodities**, **📜 Logs** (filter by level, source, search), **🩺 Health check**.
- **📱 Phone**: opens the dashboard on your phone. Turn it on, scan the QR code, add it to the Home Screen. Same Wi-Fi, or
  anywhere through Tailscale. Only phones connected with a code get in, and you can remove them one by one.
- **⚙ Settings**: capital and risk per trade (quantities update immediately; the collector restarts by itself),
  and what the plan covers (ETFs, SME, BSE indices, MCX).

## Analysis
- Trend: EMA 20/50/200, weekly trend, ADX(14), Supertrend(10,3), Donchian 20-day breakout, MACD direction
- Momentum: RSI(14), MACD histogram, Stochastic(14,3), relative strength vs NIFTY (20 and 60 days)
- Volatility: ATR(14), Bollinger width and %B, NR7, inside day, India VIX
- Volume: volume vs 20-day average, OBV, accumulation, Chaikin Money Flow(20), MFI(14), 20-day VWAP
- F&O: PCR and its change, max pain, call / put OI walls, OI behaviour, ATM IV and IV percentile, futures OI buildup
  (long buildup, short buildup, short covering, long unwinding) and premium, defined-risk debit spread
- Market mood (0 Extreme Fear … 100 Extreme Greed): NIFTY vs its averages, momentum, VIX, PCR, breadth, new highs/lows
- Score −100…+100 and grade A (strong) / B / C / weak; track record of the same setups on recent history

Sizing: shares are sized so a stop-loss costs about your risk per trade (`capital × risk %`, at least 1 share, or
one lot for SME stocks);
options show lots from the same rule and the cost of one lot. Nothing is hidden or filtered for cost.
Trade types: buying CE/PE and defined-risk debit spreads only (no naked option selling).
Not available from Groww's API, so not used: delivery %, news, FII/DII flows (sector peer groups for the early mover
score are a built-in list in `algotrade/early.py`). MCX is guidance only (Groww's
API doesn't support MCX trading).

## Layout
| Path | What |
|---|---|
| `webapp/server.py`, `webapp/static/` | Dashboard: FastAPI + a single-page app (TradingView Lightweight Charts™) |
| `webapp/phone.py`, `webapp/static/phone/` | 📱 Phone access: the code-protected listener, the connect page, icons |
| `algotrade/live.py` | Collector: feed + polling fallback, breakout alerts, option-chain polling, plan scheduler |
| `algotrade/prep.py` | Next-day plan for F&O, shares, ETFs and commodities |
| `algotrade/analysis.py`, `mood.py`, `backtest_daily.py` | Analysis engine, market mood, track record |
| `algotrade/backtest_alerts.py` | Live alert rules replayed on past 5-minute candles and option prices |
| `algotrade/early.py`, `early_live.py`, `backtest_early.py` | 🚀 Early mover score, its live scanner, and its test on past days |
| `algotrade/breakout.py`, `risk.py` | Breakout detector, trade cards, sizing |
| `algotrade/paper.py` | 🧾 Paper trading: the rules, the live paper trader, and the rules replayed on past alerts |
| `algotrade/paper_report.py` | Read-only report on why the paper test made or lost money |
| `algotrade/health.py` | Health check of every Groww feature the tool uses |
| `algotrade/auth.py`, `instruments.py`, `optionchain.py`, `candles.py`, `indicators.py` | Groww login, universe, data helpers |
| `tests/mockgroww.py` | A realistic fake Groww used by the tests and the demo |
| `algotrade/strategy_scan.py` | 📐 Runs the 23 classic strategies on the plan's daily candles for the Strategies tab |
| `algo-strategies/` | The 23 classic indicator strategies as a package, with a backtester and the `algo-bt` CLI (also usable on its own, e.g. US stocks via Twelve Data / Yahoo; no orders). See its [README](algo-strategies/README.md) |

## Safety
- Secrets live only in `.env` (gitignored). The token cache `.token_cache.json` is gitignored too.
- Groww rate limits (live data 10/s, 300/min) are respected with headroom (`config.yaml`); option-chain polling
  gets at most 45% of it so live prices and alerts are never starved.
- The local database (`data/`, SQLite in WAL mode) keeps 3 days of option-chain rows and ticks and 30 days of
  1-minute candles and summaries; older rows are removed at each daily start. Logs rotate at 5 MB.
- No order-placing code exists, by design: signals and paper trades only (a test checks that no code calls an order
  API). The dashboard listens on localhost only. Phone access (off by default) adds a second listener, port 8580, that
  serves nothing but a connect page until a phone is connected with a one-time code from the computer (10 minutes, 10
  tries); phones keep a random key, stored here only as a hash in `data/phone.json`. It is plain HTTP, so use it on a
  trusted Wi-Fi or through Tailscale.
