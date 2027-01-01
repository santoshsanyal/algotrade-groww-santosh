# AlgoTrade user guide

How to set up AlgoTrade and use it every trading day, in plain words. The screenshots come from a demo market with made-up prices; your dashboard shows real Groww data.

**Contents**

1. [What the app does](#what-the-app-does)
2. [One-time setup](#one-time-setup)
3. [First run: the Health check](#first-run-the-health-check)
4. [Your daily routine](#your-daily-routine)
5. [Finding your way around](#finding-your-way-around)
6. [Today: what to do now](#today-what-to-do-now)
7. [Live market: acting on an alert](#live-market-acting-on-an-alert)
8. [Paper trades: practice with strict loss limits](#paper-trades-practice-with-strict-loss-limits)
9. [Plan: ideas for the next trading day](#plan-ideas-for-the-next-trading-day)
10. [The detail panel (click any card)](#the-detail-panel-click-any-card)
11. [Past results: testing the rules on past data](#past-results-testing-the-rules-on-past-data)
12. [Classic strategies: a second opinion](#classic-strategies-a-second-opinion)
13. [Settings](#settings)
14. [Logs and troubleshooting](#logs-and-troubleshooting)
15. [Safety and risk rules](#safety-and-risk-rules)
16. [Quick reference: words and symbols](#quick-reference-words-and-symbols)

## What the app does

AlgoTrade reads live NSE market data from your Groww account and tells you what to trade, when, at what price, where to exit if wrong, and where to take profit. **It never places an order. You place every trade yourself in the Groww app.**

It does two jobs:

- **During market hours (9:30 AM to 2:45 PM): live alerts.** It watches every NSE index with options (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50) and all of the roughly 200 NSE F&O stocks. When one breaks out, you get a card naming the exact CE or PE to buy, the premium to buy near, a stop-loss, a target, the number of lots and the exit time.
- **After 3:35 PM: the next-day plan.** It rates every NSE stock (about 2,000) and every F&O underlying, and gives entry, stop-loss and target levels with a quantity sized to your risk. Each idea explains why it's there and what could go wrong.

Trade types are limited to buying CE/PE options and lower-cost debit spreads. There is no naked option selling. No strategy guarantees profit: every idea comes with a stop-loss, and the Past results tab shows how the rules did on past data.

## One-time setup

Setup takes about 15 minutes. You do it once on your Mac.

1. **Get a paid Groww Trade API plan** (Monthly or Yearly) at [groww.in/trade-api](https://groww.in/trade-api). The Free Trial has no live prices, option chains or historical candles, so the app can't work on it.
2. **Create a TOTP API key** in Groww Cloud > API Keys. Groww shows you two values:
   - the TOTP **token**, a very long string starting with `eyJ`
   - the TOTP **secret**, shown with the QR code, made of capital letters and the digits 2 to 7
3. **Get the code.** In Terminal: `git clone https://github.com/santoshsanyal/algotrade-groww-santosh.git` then `cd algotrade-groww-santosh`. If you already have it, run `git pull` inside the folder instead.
4. **Add your keys.** Run `cp .env.example .env`, open `.env` in a text editor, and fill in two lines (no quotes, no spaces):
   - `GROWW_API_KEY=` followed by the token
   - `GROWW_TOTP_SECRET=` followed by the secret
5. **Start it:** `./start.sh`. The first run creates a Python environment and installs everything, which takes a few minutes. Your browser then opens the dashboard at http://localhost:8501.

Your keys stay in `.env` on your Mac only. That file is excluded from git, so it is never uploaded. Never paste your keys into a chat, an email or a screenshot.

Python 3.9 to 3.12 works; the Mac's built-in Python 3.9 is fine.

## First run: the Health check

Open **System** and click **Run health check**. It tests every Groww feature the app uses on your account and says in plain words what to fix. Green means OK, amber means a warning that is often normal, and red means it must be fixed.

| Check | What it proves | If it fails |
| --- | --- | --- |
| Login to Groww | Your key and TOTP secret in `.env` work | Fix the value in `.env` and run the check again |
| Instrument list | Groww's list of every symbol downloads | Network problem or Groww outage: retry in a minute |
| Live prices (LTP) | Current prices come through | Usually the Free Trial plan: upgrade to a paid plan |
| Daily candles | Price history for the next-day plan | Same: needs a paid plan |
| Option chain | Premiums, OI, PCR and greeks | Same: needs a paid plan |
| Background collector | The part that watches the market is running | Click **Live data off** at the top to turn it on |
| Streaming price feed | Groww's live stream is connected | Amber outside market hours is normal; the app falls back to fetching prices every 5 seconds |

After upgrading your Groww plan, delete the file `.token_cache.json` in the app folder and start again. The old login keeps the old permissions.

If something is still wrong, click **Create report** under Diagnostic report, then **Copy report**, and paste it into your chat with Claude. The report contains no keys or account details.

## Your daily routine

Start the app once in the morning with `./start.sh` and leave it running all day. The Terminal window and the dashboard tab must stay open. On a Mac, `./start.sh` keeps the computer awake while it runs (the screen can still turn off). Closing the lid still puts it to sleep, so keep the lid open and the charger plugged in during market hours. A Mac that sleeps gets no prices, so no alerts and no paper trades.

| Time (IST) | What the app does | What you do |
| --- | --- | --- |
| Before 9:15 AM | Logs in fresh (it restarts itself at 6:05 AM because Groww logins expire at 6:00 AM, and again if prices ever stop for 10 minutes during the day) | Start the app. Read the plan built last evening. Note 2 or 3 ideas you like |
| 9:15 to 9:30 AM | Records the opening range: the high and low of the first 15 minutes | Wait. No alerts fire before 9:30 because the opening moves are noisy |
| 9:30 AM to 2:45 PM | Watches all F&O symbols and sends breakout alerts to the Today and Live market tabs, with an optional sound and desktop notification | When an alert fits your plan, place the order in Groww (steps in the next section). For plan ideas, act only if the price crosses the entry |
| 2:45 to 3:10 PM | No new alerts | Manage open trades. Exit every option trade by 3:10 PM at the latest |
| 3:30 PM | Market closes | Review what happened |
| From 3:35 PM | Builds the plan for the next trading day by itself. The first build on your account can take 15 to 25 minutes; later evenings are quicker | Open **Plan** once the Today tab says it is ready, and shortlist ideas |

The app knows NSE holidays for 2026 and 2027, so it skips them and builds the plan for the next real trading day.

## Finding your way around

| Tab | What it answers |
| --- | --- |
| **Today** | What should I do now? What is open, and how much is made or lost today? |
| **Live market** | Which alerts fired, and what are prices doing? |
| **Paper trades** | How is the practice money doing, trade by trade? The buttons at the top open **All trades**, your **Rules**, and the **Test on past alerts** |
| **Plan** | What could I trade on the next trading day? |
| **Past results** | Would the alerts, the early movers, the plan and the classic strategies have made money before? |
| **System** | Is everything working? Health check and logs |

At the top you always see whether the market is open, whether **live data** is on (when it says off, click it to turn it on) and today's paper result. On the right are **Sound** (sound and pop-ups), **Phone**, **Help** (what the words mean) and **Settings**.

Long explanations are folded away behind a line with a small triangle, such as "How alerts work". Click the line to open it. All times are Indian time.

## Use it on your phone

AlgoTrade keeps running on your Mac; the phone shows the same dashboard, with a menu at the bottom and everything sized for a small screen. You can see what to do now, read alerts, live prices, paper trades and the plan, and change settings. **More** in the menu holds the rest.

![The dashboard on a phone: Today, paper trades and the details of a symbol](img/phone.png)

*On a phone: Today, Paper, and the details of a symbol.*

**Connect your phone (once):**

1. On the Mac, click **Phone** at the top right, then **Turn on phone access**.
2. Put the phone on the same Wi-Fi as the Mac and scan the QR code with its camera. If it asks for a code, type the 8 digits shown next to the QR code.
3. Keep it as an app. On an iPhone, tap Share, then **Add to Home Screen**. On Android, tap ⋮, then **Add to Home screen**.

If macOS asks whether Python may accept incoming connections, click **Allow**.

![The Phone window with the QR code, the 8-digit code and the connected phones](img/phone-connect.png)

*The Phone window on the Mac.*

**Away from home** the phone can't reach your Wi-Fi, so use [Tailscale](https://tailscale.com/download), an app with a free plan for personal use that joins your phone and Mac in a private network. Install it on both, sign in with the same account, and open **Phone → Away from home**: a QR code for that address appears. It works at home too.

**Good to know:**

- The Mac must stay awake with AlgoTrade running. `./start.sh` keeps it awake, but closing the lid still sleeps it. If the phone can't reach it, a red bar says so and shows how old the prices are.
- Popups and sounds work while AlgoTrade is open on the phone's screen. A locked phone does not get alerts. Tap the page once after opening it so the phone allows the sound.
- To disconnect a lost phone, click **Remove** next to it in the Phone window. **Turn off phone access** closes the door for all of them.

## Today: what to do now

The dashboard opens here. One look should tell you what is going on.

![The Today tab with a new alert, today's result, open paper trades and the market](img/today.png)

*The Today tab. All screenshots in this guide come from a demo market with made-up prices.*

- **What to do now** is the big box at the top. It says one thing at a time: wait until 9:30, a new alert to look at, nothing to do, be out of every trade, read the next plan, or turn on live data. The button does that step. The line under it shows where you are in the trading day.
- **Today's result** is the paper money made or lost today after charges, split into closed and open trades. Next to it: how many trades are open and what the day's result would be if every stop were hit, how many trades your rules still allow, and how much of the daily loss limit is used.
- **Your paper trades**: each open trade has a bar from the stop-loss to the target, with a dot for the price now. The line below says what you would make or lose if the stop were hit now. **Details** shows everything about the trade. Closed trades are one line each; click one to open it.
- **Today's alerts**: a new alert is shown in full for 15 minutes, with the option to buy, the stop-loss and the target. Older alerts and the ones your rules skip are one line each, with what happened to them. Click a line for the full alert.
- **Market**: NIFTY, BANKNIFTY and the biggest moves. After the close, the top ideas from the next plan are shown too.

## Live market: acting on an alert

There are two kinds of alert:

- **Fast move:** fires the moment an F&O stock is 3%, 5% or 7% away from yesterday's close (an index 1% or 2%), straight from the live price, with no wait for a candle to close. Each step fires once a day. Buying after a big move is riskier, so these cards always come with a stop just below the last 15 minutes' low.
- **Breakout:** fires when an index or F&O stock closes a 5-minute candle beyond one of three levels: its opening range (9:15 to 9:30), yesterday's high or low, or a tight 1-hour range. Each level can fire only once a day.

Up moves give a CE to buy, down moves a PE.

Example card: **Buy call (CE) NIFTY33700CE**, buy near ₹80.50, stop-loss ₹65.35, target ₹110.80, 1 lot of 65, loses about ₹985 at the stop-loss, sell by 3:10 PM. The last line says where the breakout fails, for example "Breakout fails if it goes back to 33,638".

![The Live market tab with a new alert, the earlier alerts and the live prices](img/live.png)

*The Live market tab: a new alert in full, earlier ones as one line each.*

To act on it:

1. **Check it fits your day.** Skip it if you have already hit your daily stop (shown in Settings) or already hold a trade.
2. Click **Copy name** on the card and search that option in the Groww app.
3. **Check the premium.** If it has already moved well past the buy-near price, skip the trade: the stop is now further away and the loss larger than shown.
4. **Buy with a limit order** at or near the buy-near price, for the lots shown.
5. **Right after the fill, place a stop-loss order** at the stop-loss price.
6. **Take profit** when the premium reaches the target.
7. **Exit early** if the index or stock goes back to the "breakout fails" level, even if the stop hasn't been hit.
8. **Exit by 3:10 PM** whatever happens. Options lose value fast late in the day.

The lots come from your risk per trade. If even 1 lot risks more than your setting, the card says so; take it only if you accept that larger loss.

Other parts of the page:

- **What your paper rules did with it** is on every alert: taken as a paper trade, with its result, or skipped, with the reason.
- **Live prices**: every watched index and F&O stock with its price, change from yesterday's close and day range, refreshed every 2 seconds. Switch between Biggest moves, Up, Down, Early movers and All, or type a symbol in the search box. "big move" marks 3% or more for a stock, 1% for an index. Click a row for its detail panel. The line under the list says when prices were last updated.
- **Option-chain numbers** (click to open): PCR, max pain and the OI walls for each symbol. Type in the filter box to find one.
- **Sound** at the top right turns the sound and desktop notifications on or off, and can show a sample pop-up.

Outside market hours the page shows the last session's alerts, labelled with that date.

### Early movers: which stocks are in play

Nobody can know for sure that a stock will be the day's big gainer. The **Early mover score** (0 to 100) measures how many of the signs that big intraday moves usually start with a stock is showing right now, so you can look at it before it is up 5 to 10%:

| Sign | Points | What it means |
| --- | --- | --- |
| Volume pace | 25 | Volume so far vs the stock's usual volume by this time of day (from its last 10 sessions). 2 to 3 times normal is a stock "in play". |
| vs NIFTY | 15 | How far it is beating NIFTY today (or trailing it, for a fall). |
| VWAP | 15 | Holding above VWAP (below, for a fall), and for how much of the session. |
| Breakout | 15 | Beyond the opening range (9:15 to 9:30), yesterday's high/low or its 20-day high/low. |
| Gap | 10 | Opened with a gap the same way and is holding it. News usually shows up as a gap. |
| Futures OI | 10 | Futures open interest (near + next month) rising with the price: fresh buying (or selling). Falling OI (covering) counts less. |
| Sector peers | 5 | Its sector's other F&O stocks moving the same way. |
| Squeeze | 5 | It was coiled tight before today (narrow-range day, inside day or Bollinger squeeze) and is now breaking out. |

- Scores are worked out every 5 minutes from 9:20 AM for every F&O stock at least 0.6% away from yesterday's close, from the day's 5-minute candles. A sign with no data (no futures, no listed peers) is left out and the rest are scaled to 100.
- If live data starts after the open (for example after an update), its first scan also loads each moving stock's last two weeks of candles, so it takes a few minutes. The list shows how far it has got and fills in as scores come in. Later scans take a minute or two.
- **early mover** next to a stock = a score of 70 or more while the stock is 1% to 6% from yesterday's close (further than that it is no longer early). You get a pop-up, a beep (if sound is on) and a desktop notification (if on) the first time a stock is flagged in a day.
- The **Early movers** button lists every stock scoring 40 or more, highest first, with the reasons. Click one for the full breakdown in its detail panel.
- Not in the score: news (Groww has no news feed) and option IV (Groww keeps no past IV to test it on). When option IV has jumped since yesterday, the reasons mention it as a note.
- **Lost VWAP** (from 9:40 AM): the stock has fallen back through VWAP, the day's average traded price (for a falling stock: climbed back above it). On past days these kept going less often than movers still holding VWAP, so don't chase them. **Holding VWAP** means it is still on the side of its move.
- **What it is for, and what it is not.** On 60 past days (September to December 2026, all F&O stocks), about 1 in 4 stocks flagged at 9:45 ended the day 5% or more that way, against about 1 in 20 of the other stocks moving 1% to 6%, and about 1 in 5 of the day's 5%+ movers were already flagged by 9:20. So it finds stocks **in play**. But the flagged stocks kept going in the same direction after the flag only about half the time: **it does not tell you which way a stock goes next, so it is not a buy or sell signal.** No sign in the score, and no other weighting, did better on days that were held back for checking. Simply sorting by the biggest % move did about as well at finding the day's big movers. Check the latest numbers in **Past results → Early movers**, and always use a stop.

## Paper trades: practice with strict loss limits

The **Paper trades** tab practises on the live alerts for you, with fake money. When an alert fires, the app decides whether to take it under a strict set of rules, "buys" the option at the alert's price, and manages the trade on live option prices: stop-loss, break-even, trailing stop, target and the 3:10 PM exit. **No order is ever sent to Groww.** It is the way to see how the alerts and the rules would have treated your money before you risk any.

![Paper trades today: the result so far, the daily loss limit and two open trades (demo prices)](img/paper.png)

**No rules can promise zero losses.** Every option trade can lose. What these rules do is decide in advance how much one trade and one day are allowed to lose, and keep to it:

- **Every trade has a stop-loss**, from the alert. A trade is sized so that, if the stop is hit, it loses at most your **risk per trade** (Settings), slippage and charges included. If even 1 lot would lose more, the alert is **skipped**. (The alert cards still show 1 lot; paper trading never forces it.)
- **Room for a jump past the stop.** A stop-loss sells at the next price there is. When an option jumps between two prices (in the alert test, about 1 in 10 stop-outs), it sells below the stop and loses more than planned. So each trade is sized as if the stop sold **0.25R lower** (R = the planned loss). A jump that big still stays inside your risk per trade; a bigger one doesn't, and the paper test lists every trade that went over. Only a smaller size limits that.
- **At most 10 lots a trade.** Big orders don't fill at the alert's price, so the paper results would be too good. Change it (0 = no cap) in the paper rules.
- **Daily loss limit (kill switch).** A new trade must fit inside what is left of the day's limit, counting every open trade as if its stop were hit. Once the limit is used up, nothing more is taken that day.
- **At most 2 trades a day, 1 open at a time, one per symbol**, and it **stops for the day after 2 losing trades in a row**. A stock can be traded again the same day only once its earlier trade has **closed in profit** (untick "Trade a stock again after a win" in the paper rules to stop that). Nothing stops trading after a win: the next alert that passes the rules is taken.
- **Only the steadier alerts.** Opening range, yesterday's high/low and tight 1-hour range breakouts. **Fast moves are left out**: buying after a big move is riskier. Once the alert test has 20 or more past alerts for a level, a level whose alerts **lost money after costs** is skipped too. A level is judged only on the alerts cheap enough to take (charges and slippage within your cost limit): alerts with a stop so close that charges eat the trade are skipped anyway, so they don't count against a level.
- **No new trades after 2:30 PM**, and none where charges and slippage would eat more than **half of the planned loss** (a stop very close to the entry). You can make that stricter in the paper rules: "Skip if costs are over 20%" leaves out most tight stops.
- **Protecting a winner.** At +1R (the trade is up by as much as it risked) it books half the lots when there are 2 or more, and moves the stop to **break-even** (entry plus charges), so the rest can't turn into a loss unless the price jumps straight past the stop. Then the stop **trails 1R behind the best price**. The rest is sold at the 2R target or at 3:10 PM.
- **Or set those steps in rupees.** In the paper rules, **Break-even at ₹ profit** (say ₹500) does the half booking and the break-even stop once the trade is that many rupees up after slippage and charges, instead of at +1R. **Sell all at ₹ profit** (say ₹1,000) sells everything once the whole trade is that many rupees up, or at the target if that comes first. Each is an exact price on the option's 0.05 step, worked out with the same slippage and charges as the trade's result: the first price at which the trade really is ₹500 (or ₹1,000) up, never a tick below. After half is booked, what is left gets its own price for the rest of the ₹1,000. Each open trade and each new-trade popup shows both prices. Neither can stop a loss on a trade that falls straight to its stop-loss without going up first: only the stop-loss and a smaller risk per trade limit that. A price can also jump past a level between two price checks (every 3 seconds live): a stop then sells at the price seen, and a profit level sells at its own price, like a limit order. On the alert test's past alerts (5-minute candles), selling everything at ₹1,000 won most trades but made little, because one stopped-out trade took back several ₹1,000 wins; booking half at ₹500 and protecting the rest kept most of the profit with fewer losing days.

The tab has four parts, chosen with the buttons at the top:

- **Today**: today's result, how much of the daily loss limit is used (open trades counted at their stop), each open trade with its current stop, every closed trade with how it ended, and **every skipped alert with the reason**.
- **All trades**: the result of all paper trades so far: win rate, net ₹ after costs, the biggest loss, the worst day, and the full list.
- **Rules**: the rules in plain words, the form to change them, and warnings when your limits can't work.
- **Test on past alerts**: what the same rules would have made on past alerts.

The current stop is named on each open trade: "Stop-loss" is the one from the alert, "break-even" means the trade can no longer turn into a loss unless the price jumps past the stop, and "following" means it trails the best price.

**A popup for every paper trade.** When a paper trade is **taken**, **half booked**, has its **stop moved to break-even** or **closes**, a popup appears at the top right of whichever tab you're on, and it stays until you close it (✕, or **Close all**). The popup for a new trade shows the option to buy (CE or PE) with a copy button, the buy price, stop-loss, target and expiry, the paper size, and what **1 lot** costs and would lose at the stop-loss, so you can size it to your own money if you decide to place it yourself in Groww. The exit popups show the price it sold at and the paper result. **Open the trade** jumps to it with every detail. Each popup also plays a sound and, if **Desktop notifications** is on, shows a desktop notification, even when the browser is in the background (a new trade's notification stays on screen until you click it). Trailing-stop steps don't pop up: they can come every few seconds, and the open trade's card shows the current stop.

Each moment pops up once in your browser, also after a reload. A dashboard opened later doesn't replay the morning: it only pops up moments from the last 10 minutes. **Sound** at the top right of the dashboard has the switches for sound and desktop notifications and **Show a sample pop-up**, to see what it looks like outside market hours. Browsers only play sound after you've clicked somewhere on the page once, so click anywhere after opening the dashboard. The popups are practice signals only: nothing is sent to Groww or to anyone else.

![The popup for a new paper trade (demo prices)](img/paper-popups.png)

**Every detail of a trade.** Each trade row shows when it was taken, the option, the size, the price it was bought and sold at, how it ended and the result. **Click a row** (or **Details** on an open trade) for the rest: the expiry, the money paid, the stop, the target, the price with slippage, how far below the entry the stop is, the planned loss, the break-even price, every sale (half booking, stop, target, 3:10 PM exit) with time, quantity and price, every stop move, and where the rupees went: price change, slippage and charges. Click the symbol to open its chart.

![Every detail of a paper trade: option, expiry, lots, money paid, each sale and the charges (demo prices)](img/paper-detail.png)

**Change the paper rules** under **Rules** (which alerts, trades a day, losses in a row, break-even, trailing, target, break-even and selling at a profit in rupees, last entry time, the costs filter, the lots cap and the room for a jump). Risk per trade and the daily loss limit are in Settings. Saving restarts live data; open paper trades are kept.

**Rule changes during market hours wait for the close.** While the market is open (9:15 AM to 3:30 PM on a trading day), a change to the paper rules or to capital, risk per trade or the daily loss limit that **adds risk or trades** is not applied: a bigger risk, a higher daily limit, more trades or open trades, the track record switched off, another alert type, a later last entry, a looser costs filter or lots cap, or a change to break-even, trailing, the target or the rupee profit levels. It is kept and applied after 3:30 PM, so it starts with the next session, and live data restarts by itself then. If the app isn't running at the close, it applies the next time it starts. A change that only **lowers risk** applies at once (a smaller risk per trade or daily limit, fewer trades, the track record switched on, an alert type taken out), and so does switching paper trading off. The Paper trades tab and Settings show the waiting changes, with **Cancel these changes**. Outside market hours every change applies at once. This is there because rushed mid-day changes (a much bigger risk per trade and the track record switched off to get more trades) caused the biggest paper loss so far.

**Warnings.** If your limits can't work, the Today and Paper trades tabs say so in a yellow line (click it to read it under **Rules**): a daily loss limit smaller than one trade's risk (most trades can't fit), or a risk per trade above 2% of your capital (5 losses in a row, which happens, would cost a big part of it). It also says when **no alert can be paper traded at all**: every alert type you ticked lost money after costs in the alert test while "Skip levels that lost money" is on (it names any type that made money and isn't ticked), or 1 lot fits fewer than a quarter of past alerts at your capital and risk per trade. In the paper rules, each alert type shows its average result per alert in the alert test, and whether the track record skips it.

**Test on past alerts.** The same rules replayed on the live alert test (Past results → Live alerts): every past alert priced with the real option's past prices, day by day in the order they fired, with the same skips, sizes, daily limit and stop moves. A level is judged only on alerts from earlier days, so it never peeks at the future. **Fills are like live:** a stop hit inside a 5-minute candle (stop-loss, break-even or trailing) sells 1.5% below the stop, never below that candle's low, because live prices jump past a stop (the first 24 paper trades sold a median 1.8% below their stop-loss), and slippage is at least one ₹0.05 tick. When the test sold every stop exactly at its price, it looked far better than live trading: 86% of trades won, against about 40% with these fills. It also shows the same alerts without break-even and trailing, and every alert with no limits, so you can see what each part of the rules did. If your alert test is older than this tab, run it again once (10 to 20 minutes) so it keeps the option prices the paper test needs. In the terminal: `python -m algotrade.paper --trades 30`.

The test also says how many past alerts **1 lot would fit** at your limits, and lists any trade that **lost more than your risk per trade** (a jump past the stop) instead of calling the losses small.

**What if you changed one rule?** Under the comparison, the same past alerts are replayed with one change at a time: also taking fast-move alerts, skipping alerts whose costs are over 20% or 10% of the planned loss, no new trades after 1 PM, and all of them together. Results are in R (multiples of the planned loss), for the whole period and for each half of it. **A change that helps in only one half is probably luck.** A filter also changes which later alerts get taken (2 trades a day, one open at a time), so similar settings can give quite different results. And any rule you pick because it looks best in this table will look better here than it does live. Try it on paper for a few weeks first.

**Why it lost money: a report.** `python -m algotrade.paper_report` prints everything behind the paper test without changing anything: your limits, the worst trades candle by candle, every trade, where the alerts made or lost money (level, CE or PE, index or stock, time of day, how far the stop is, the option's price), how often stops were jumped, and what a ₹10,000 account could have taken. `--capital 1000000 --risk 1 --daily 3` tries other limits for the report only.

![The paper rules on past alerts, compared with taking every alert, and what changing one rule would have done (demo prices)](img/paper-test.png)

**With a small account, check that 1 lot fits.** With ₹10,000 of capital, 1% risk per trade is ₹100, and almost no index option lot fits: a NIFTY lot (65) with a ₹5 premium stop already risks about ₹450 with slippage and charges, and many stock option lots cost more than ₹10,000. The tab then shows most alerts as "1 lot could lose about ₹… at the stop-loss, more than your risk per trade". That is the rule working. Keep the daily loss limit at 2 to 3 times the risk per trade. To judge the rules on paper, you can set a bigger pretend capital in Settings and read the results in R; before real money, a trade still has to fit your real capital.

Paper trading needs live data on during market hours (it starts with the dashboard). If the app isn't running at 3:10 PM, an open paper trade is closed at its last seen price when the app next starts, and marked so. If the computer sleeps, nothing watches the open trades. Each trade that was open then is marked **not watched for N min while the computer slept**, and the Paper trades tab says how many on that day were. New paper trades wait 15 minutes after the computer wakes, because an alert right after waking can compare prices across the gap. Keep the computer awake and plugged in from 9:15 AM to 3:30 PM.

## Plan: ideas for the next trading day

The plan is a list of conditional ideas for the next trading day: **act only if the price actually crosses the entry after 9:30 AM.** No cross, no trade.

![The Plan tab with the market mood and the top ideas](img/plan.png)

*The Plan tab: market mood and past results of ideas like these at the top, then the top ideas.*

**Top of the page**

- **Market mood** (0 = extreme fear, 100 = extreme greed) with the readings behind it. In fearful markets favour PE ideas and smaller size; in greedy ones, take profits faster.
- **Stocks with a trade idea**, the **most you lose per trade** at your risk setting, and how **past ideas like these** did.
- **Rebuild** builds the plan again by hand.
- **What the plan covers and how the mood is worked out** (click to open) also lists the symbols that aren't rated and why, such as recent listings or suspended stocks.

**Choosing what to look at**

- **Top ideas**: the strongest F&O ideas and the strongest liquid stocks. Start here.
- **Options**: every index and F&O stock. **Stocks**: every NSE stock.
- **Filters** opens the rest: **Both / Bullish / Bearish** and the grade chips: **A Strong**, **B Good**, **C Moderate**, **Weak** (Weak is hidden by default).
- **Easy to trade only** (under Filters) hides thinly traded and penny stocks.
- **Search** finds any symbol in any segment, and says why if it isn't rated.
- **Cards / Table**: the table holds every idea, 200 rows at a time. Click a column header to sort.

**Reading a card**

- Option card: "Buy a call (CE) if it goes above 33,756" with the entry, stop-loss and target **on the index or stock price**. Next day, if the price crosses the entry after 9:30, buy the at-the-money CE (or PE for bearish ideas) and exit if the price falls back to the stop-loss level.
- Stock card: "Buy above X" or "Sell (intraday) below X", with a quantity sized so the stop-loss costs about your risk per trade.
- Below: what one lot costs or how many shares to buy, and the main reason in one line. Everything else is in the detail panel.
- Flags on stocks: **Thin** (under ₹5 crore traded a day: use limit orders), **Penny** (under ₹20: erratic), **T2T** (trade-for-trade, delivery only: can't be shorted or traded intraday), **SME** (trades in fixed lots).

Click any card for the full breakdown.

## The detail panel (click any card)

Clicking a card, a table row or an alert opens a panel with everything about that symbol. Close it with the × button or the Esc key.

![The detail panel for NIFTY with the chart, levels and the step-by-step plan](img/detail.png)

*The detail panel for NIFTY.*

- **What to do**: the steps, one by one. When to act (after 9:30 AM), the price that must be crossed, which option to buy and what one lot costs, where to exit if wrong, where to take profit, and the 3:10 PM exit.
- **Lower-cost alternative**: a debit spread (buy one strike, sell a higher one) with its maximum loss and maximum profit. It costs less and loses less to time decay, but caps the profit.
- **Alerts for this symbol**, if any fired.
- **Why** and **What could go wrong**: the reasons behind the score, in plain words. Read both before trading.
- **Chart**: daily candles with the 20- and 50-day averages, volume, and lines for entry, stop-loss, target, support and resistance. **Today (1 min)** switches to today's minute chart (outside market hours, the last session's).

Three more sections are folded; click one to open it:

- **Classic strategies on this symbol**: all 23 strategies: today's signal, whether each is long now and since when, and its trades, win rate and return after costs next to holding the stock (see [Classic strategies](#classic-strategies-a-second-opinion)).
- **Options and open interest**: where option sellers are positioned (the OI walls often act as support and resistance) and whether futures show long or short buildup.
- **All indicators** used, for reference.

For stocks, the panel shows the quantity, the money needed, the risk per share and warnings for thin, penny, T2T or SME stocks.

## Past results: testing the rules on past data

The buttons at the top choose what was tested: **Live alerts**, **Early movers**, the **Next-day plan** or the **Classic strategies**. Each page starts with the verdict in plain words. How the test works is folded at the bottom.

Run the live alert test before you trust the live alerts with real money. It shows how the alerts would have done in the past, after costs.

![Past results: the verdict on the live alerts, the main numbers and the running total](img/track.png)

*Past results after an alert test. These numbers come from fake data and mean nothing about real results.*

### Live alerts

1. Choose **Days** (60 is a good start) and **Stocks** (the most-traded F&O stocks to include besides the indices), then click **Test the live alerts** (**Run again** if there is a result already).
2. It runs in the background: roughly 10 to 20 minutes for 60 days. You can keep using the dashboard. It pauses while the evening plan builds, and uses only a quarter of Groww's rate limit during market hours.
3. It replays every past day through the exact live rules, one 5-minute candle at a time, and "buys" each alert's option at its real past price from Groww. The option's later prices decide the result: stop, target, or the 3:10 PM exit. A stop hit inside a candle sells 1.5% below the stop, as live prices jump past a stop. Slippage (at least one ₹0.05 tick), brokerage, STT, exchange charges, stamp duty and GST are taken off.

How to read the results:

- **Average per alert (R)** is the key number. R is one planned risk: +0.2R means each alert made 0.2 × your risk per trade on average. **Below zero means taking every alert lost money.**
- **Win rate**: with a 2× target you need more than about 34% winners before costs to break even, and a bit more after costs.
- **Total, average ₹ and worst drawdown** use your current risk setting. The drawdown is the biggest fall from a peak: be sure you could sit through it.
- **By level, calls vs puts, time of day, symbol**: find what worked. If, say, the 1-hour range alerts or alerts after 1 PM lost money, skip those live.
- **Every past alert** lists each trade so you can check any of them.

If Groww returns no past option prices, results are marked as estimates from the index move, before costs.

### Early movers

1. Choose **Days** (60 is a good start) and click **Test the early mover score** (or **Run again**). It downloads past 5-minute candles, the daily chart and futures open interest for every F&O stock: roughly 10 to 30 minutes for 60 days, in the background (half of Groww's rate limit during market hours).
2. For every past day and stock it works out the score at 9:20, 9:25, 9:30, 9:45, 10:00, 10:30 and 11:00 from only what was known at that moment, with the same code the live view uses, then checks what happened next.
3. **⟳ Re-score last download** scores the candles already downloaded again (a minute or two, no Groww calls). Use it after an update to the score. Running the test again for the same days also reuses the download.

How to read the results:

- The verdict has two parts. **Finding stocks in play**: how many flagged stocks ended the day 5%+ that way, against any stock moving 1–6%, and the top 3 scores of each morning against the top 3 % moves. **Which way next**: how often they kept going.
- **Kept going**: the share of flagged stocks that were further in the flagged direction at 3:10 PM than at the flag. 50% is a coin toss. The key comparison is with **Any stock moving 1–6%**: if flagged stocks don't do better than that, the score adds nothing over "it is already moving".
- **Holding VWAP vs lost VWAP**: for the stocks on the Early movers list, how the ones still on the right side of VWAP did against the ones that had fallen back through it, at different times of the morning.
- **Avg move after flag** (to 3:10 PM, before about 0.1% intraday costs), **Avg best run** and **Avg worst** show the size of the follow-through and how far it went against you.
- **By score**: if the score works, the rows get better as the score goes up.
- **Big movers flagged**: of the stocks that ended a day 5%+ up or down, how many were flagged the right way by 11:00, and how far along they already were.
- **Which signs mattered**: for each sign, how stocks with a strong reading did against those with a weak one.

### Next-day plan

The setups of the next-day plan, tested on past data. It is measured automatically each time the plan builds, on the share or index price (not option P&L).

## Classic strategies: a second opinion

Open **Past results → Classic strategies** (on a phone: **More**).

Each time the plan is built (after 3:35 PM, or with **Rebuild**), the app also runs 23 well-known indicator strategies (SMA and EMA crossovers, MACD, RSI, Bollinger Bands, Supertrend, Stochastic, Williams %R, Keltner Channels and more) on every F&O stock and index. It uses the daily candles the plan already downloaded, so it makes no extra Groww calls and adds under a minute to the build. The strategies come from the `algo-strategies/` package in this repository.

![Classic strategies with new signals at the last close](img/strategies.png)

*Classic strategies: new signals at the last close, with each strategy's record on that symbol.*

**New signals at the last close**

- **▲ Buy** means the strategy's rule turned bullish at today's close. **▼ Sell** means it turned bearish: if you hold the stock, that strategy would get out. The strategies only buy and exit; a sell is never a short.
- For each signal you see how that strategy did **on that symbol** over the test period: trades, win rate, and its return **after costs** next to the return from simply holding the stock.
- **Long now** counts how many of the 23 strategies are holding the symbol today, for example 15/23. Many strategies agreeing is a stronger sign than one alone.
- Filter by **Buys** or **Sells**, by strategy, or by symbol. Click a row for the symbol's detail panel.

**Which strategies have worked on these symbols**

![The summary of each strategy across the symbols](img/strategies-summary.png)

*How each strategy did across all the symbols tested.*

- **Beat holding**: on what share of the symbols the strategy did better than holding the stock.
- **Typical return**: the middle result across the symbols, next to the typical return from holding them.
- **Win rate** across all its trades, **Time in market** (share of days in a position), and how many symbols it is long on now.
- Sort by **Beat holding most often**, **Best typical return**, **Highest win rate** or the catalogue order. Click a row to see only that strategy's new signals.

**How the test works**

- The first 60 days only warm up the indicators; the test runs from then to the last close (about 4 to 10 months, depending on how much history is stored).
- A signal at a day's close is filled at the **next day's open**, which is when you could act on a signal seen in the evening.
- Costs of 15 basis points (0.15%) for brokerage, STT, exchange fees, stamp duty and GST, plus 5 basis points of slippage, are charged on every buy and every sell.
- RVI needs real opening prices, so it is left out for any symbol where Groww sent too few of them.

**Use it as a second opinion, not a signal to trade.** The history is short, past results don't promise future ones, and the app never places orders from these strategies. A strategy that rarely beat holding a stock is a reason to doubt its signal on that stock.

**Settings** (`config.yaml`, section `strategies:`): `enabled` turns it off; `universe: all` tests every rated stock too (several minutes per build); `commission_bps`, `slippage_bps`, `warmup_bars` and `min_bars` change the costs and the history used.

## Settings

Click **Settings** at the top right. Outside market hours, changes apply at once: every quantity in the plan and on new alerts is re-sized, and live data restarts by itself. While the market is open, a bigger capital, risk per trade or daily loss limit waits until 3:30 PM and starts with the next session (a smaller one applies at once); see [Paper trades](#paper-trades-practice-with-strict-loss-limits).

![The Settings panel with capital, risk and what the plan covers](img/settings.png)

*The Settings panel.*

| Setting | What it does | Starting point |
| --- | --- | --- |
| Trading capital (₹) | The money you set aside for trading | Only money you can afford to lose |
| Risk per trade (% of capital) | How much one stop-loss should cost. Sets every quantity and lot count | 1% (₹1,000 on ₹1,00,000) |
| Suggested daily stop (% of capital) | Stop trading for the day after losing this much | 3% |

The line under the fields shows the result in rupees as you type.

**What the plan covers.** Every NSE stock and every NSE index and stock option are always included. Four switches add more, all off by default:

- **ETFs** such as NIFTYBEES and GOLDBEES
- **SME stocks** (NSE Emerge), which trade in fixed lots
- **SENSEX and BANKEX options** (BSE), which also adds them to live alerts
- **MCX commodities**, guidance only, which adds a Commodities page to the Plan tab

Switching one off hides it at once. Switching one on rebuilds the plan to download it, which takes a few minutes.

## Logs and troubleshooting

### Logs

**System → Logs** shows what the app is doing, newest line first. It refreshes every 5 seconds.

- **Level filter:** Info, Warnings, Errors, or Signals (alerts only).
- **Source:** Collector (live prices and alerts), Plan builder (the next-day plan), or Alert test (the backtest).
- **Search box:** type a symbol or a word, such as `NIFTY` or `error`.
- **Pause / Resume:** stops the list from moving while you read.

Log files rotate at 5 MB, so they never fill your disk.

### Common problems

| What you see | What to do |
| --- | --- |
| The top of the page says **Live data off** | Click it to turn it on. |
| Prices stop moving while the market is open | Open **System** and click **Restart live data**. |
| Health check shows red lines | Each red line says what is wrong and how to fix it. Fix that, then run the Health check again. |
| Health check says your plan is **Free Trial** | Live data needs a paid Groww Trade API plan. Upgrade on Groww, then delete the file `.token_cache.json` in the app folder and restart with `./start.sh`. |
| A message such as **Plan build failed: GROWW_API_KEY is not set** | Open `.env`, check the key and TOTP secret, save, then click **Rebuild** on the Plan tab. |
| The port is busy when you start | Nothing to do. The app picks the next free port, or reopens the dashboard that is already running. |
| No alerts today | Often normal on quiet days. Check that the Today tab says how many stocks and indices it is watching, and that prices on Live market are moving. Alerts only come between 9:30 AM and 2:45 PM on trading days. |
| Alerts stop when the Mac sleeps | `./start.sh` keeps the Mac awake while it runs, but closing the lid still sleeps it. Keep the lid open and the charger plugged in during market hours. When prices stop anyway, live data logs in to Groww again by itself after about 12 minutes. |
| The phone can't open the page | Both must be on the same Wi-Fi (not a guest network), the Mac awake and AlgoTrade running. Turn off a VPN on the phone. If macOS asked about incoming connections for Python, it needs **Allow**: System Settings → Network → Firewall. |
| The phone asks for a code again | On the Mac, click **Phone**, then **Connect another phone**, and type the new code. |
| The Plan tab says **The plan builder stopped unexpectedly** | The build ended before it finished, for example because AlgoTrade was closed. Live data builds it again after 3:35 PM and after its 6:05 AM fresh start, or click **Rebuild** on the Plan tab. While it builds, the Plan tab says which step it is on and how far it has got. Each request to Groww gives up after 30 seconds and is tried again, so one that never gets an answer can't hold the build. |
| The plan shows a date two or more days ahead | Tomorrow is a market holiday or a weekend. The plan is always for the next trading day. |
| Anything else | Open **System**, click **Create report**, then **Copy report**, and paste it into your chat with Claude. The report has no keys in it. |

## Safety and risk rules

These rules matter more than any single alert.

- **Keys stay in ****`.env`**** only.** Never paste your Groww API key or TOTP secret into a chat, an email, or a screenshot. The `.env` file is never uploaded to GitHub.
- **The app never places orders.** Every trade is yours to place in the Groww app. If you don't act, nothing happens.
- **Always use the stop-loss on the card.** Put the stop in Groww the moment you enter. Never move it further away.
- **Respect the daily stop.** When the day's loss limit in Settings is reached, stop trading for the day, even if a good-looking alert comes.
- **Risk about 1% of your capital per trade.** The lot counts on each card already follow this. Taking more lots than the card says raises your risk.
- **Use only money you can afford to lose.** Options can go to zero, and a gap can jump past your stop.
- **Test before you trust.** Run the live alert test on the Past results tab and read the result. If it shows a loss over many days, treat the alerts as ideas to study, not trades to take.
- **Paper trade first.** Let the Paper trades tab run for a few weeks. Move to real money only if the paper results, losing trades included, are ones you could live with.
- **No strategy guarantees profit.** Losing days and losing weeks will happen, even with good rules.
- **The dashboard is private to you.** It runs on `localhost`, so only your computer can open it. If you turn on phone access, devices on your Wi-Fi can reach its connect page, but only a phone you connected with a code gets in. Nothing is put on the internet. The Wi-Fi connection itself is not encrypted, so turn phone access on only on a network you trust, such as home; Tailscale is encrypted everywhere.

## Quick reference: words and symbols

| Word | What it means in this app |
| --- | --- |
| **CE / PE** | Call option (gains when the price rises) / Put option (gains when the price falls). |
| **ATM** | At the money: the strike closest to the current price. |
| **Premium** | The price of one option unit. You pay premium × lot size per lot. |
| **Lot** | The fixed number of units you must buy together in F&O. NSE sets it for each symbol, and every card already uses the current lot size. |
| **R** | Your planned risk on a trade. +2R means you made twice what you risked; −1R means you lost the planned amount. |
| **Grade A / B / C / Weak** | How strong the evidence is: A Strong, B Good, C Moderate, Weak means not enough to trade. |
| **Fast move** | An alert that fires as soon as the price is a set % away from yesterday's close (3%, 5%, 7% for stocks; 1%, 2% for indices). Change the steps under `momentum` in `config.yaml`. |
| **Early mover score** | 0 to 100: how many signs of a big move a stock shows now (volume pace, vs NIFTY, VWAP, breakouts, gap, futures OI, sector, squeeze), i.e. how much it is in play. Not a direction call. "early mover" = 70+ while 1% to 6% from yesterday's close. |
| **VWAP** | Volume-weighted average price of the day: the average price paid per share today. Buyers are in control while the price holds above it. |
| **ORB** | Opening range breakout: price leaves the high or low of the first 15 minutes (9:15 to 9:30). |
| **PDH / PDL** | Previous day's high / previous day's low. |
| **1-hour range** | The high and low of the last hour of tight trading. A break out of it can start a move. |
| **PCR** | Put-call ratio of open interest. Around 1 is neutral; higher leans bullish, lower leans bearish. |
| **Max pain** | The strike where option buyers as a group lose the most at expiry. Price often drifts toward it near expiry. |
| **OI wall** | The strike with the most open interest. Call wall acts like resistance, put wall like support. |
| **IV** | Implied volatility: how expensive options are. High IV makes buying options costlier. |
| **Long buildup** | Price up and open interest up: fresh buying. Bullish. |
| **Short buildup** | Price down and open interest up: fresh selling. Bearish. |
| **Short covering** | Price up and open interest down: sellers exiting. Bullish but often short-lived. |
| **Long unwinding** | Price down and open interest down: buyers exiting. Bearish but often short-lived. |
| **Debit spread** | Buy one option and sell a further one of the same type. Costs less, with a capped loss and a capped gain. |
| **T2T** | Trade-to-trade stock: delivery only, so you can't buy and sell it the same day or short it. |
| **SME** | Small and medium enterprise stock: small companies, big lot sizes, low liquidity. Off by default. |
| **💧 Thin** | Thinly traded: small daily turnover, so you may not get a fair price. |
| **Penny** | Very low share price. It jumps around erratically, so keep the size small. |
| **Drawdown** | The biggest drop from a high point in the equity curve. It shows the worst losing run. |
| **Profit factor** | Total profit ÷ total loss. Above 1 means the alerts made money over the test. |
| **Market mood** | The first box on the Plan tab: the overall lean of the market, from bearish to bullish. |

