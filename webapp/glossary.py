"""Plain-language glossary and grade descriptions shown in the dashboard."""

GRADE_TEXT = {
    "A": ("Strong", "Many independent signals agree. Highest-quality setups."),
    "B": ("Good", "Most signals agree."),
    "C": ("Moderate", "Some signals agree; use a smaller size."),
    "-": ("Weak", "Not enough evidence to trade. Watch only."),
}

GLOSSARY = {
    "CE (Call option)": "Gains when the price goes UP. Buy a CE when you expect a rise.",
    "PE (Put option)": "Gains when the price goes DOWN. Buy a PE when you expect a fall.",
    "ATM (at the money)": "The option strike closest to the current price. Balanced cost and sensitivity.",
    "Lot": "Options and futures trade in fixed quantities called lots (e.g. NIFTY 1 lot = 65 units).",
    "Max pain": "The strike where option buyers as a group lose the most at expiry; price often drifts toward it near expiry.",
    "OI wall": "The strike with the most open contracts. A big call wall often acts as resistance, a big put wall as support.",
    "Entry / trigger": "Only enter if the price actually crosses this level after 9:30 AM. No cross, no trade.",
    "Stop-loss (exit)": "If price reaches this level the idea is wrong. Exit immediately to keep the loss small.",
    "Target": "Where to book profit. Set at 2x the risk, so one win pays for two losses.",
    "Score / grade": "How much evidence supports the trade, from −100 (strong fall) to +100 (strong rise). "
                     "Grades: A strong, B good, C moderate, − weak.",
    "R (risk unit)": "Your planned loss on a trade. +2R means you made twice what you risked.",
    "Trend": "The general direction: UP, DOWN or SIDEWAYS, on daily and weekly charts.",
    "RSI": "Momentum from 0 to 100. Above 70 = overheated, below 30 = oversold.",
    "Support / resistance": "Price levels where buyers (support) or sellers (resistance) stepped in before.",
    "PCR (put-call ratio)": "Put open interest ÷ call open interest. Above 1 usually means traders expect support.",
    "OI (open interest)": "Number of open option/futures contracts. Rising OI with price shows conviction.",
    "Long / short buildup": "Futures: price up + OI up = fresh buying (bullish); price down + OI up = fresh selling.",
    "IV (implied volatility)": "How expensive options are. High IV = costly premiums that can shrink quickly.",
    "Spread": "Buy one option and sell a further one. Cheaper, and the maximum loss is fixed in advance.",
    "Market mood": "Overall fear vs greed in the market, from 0 (extreme fear) to 100 (extreme greed).",
}
