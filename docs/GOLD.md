# The `gold` command

One command that watches live XAUUSD with the Current signal and Range breakout. It only proposes. It never places, changes or closes an order.

## What it does

* Checks every minute. When a setup appears it plays a sound and shows only: BUY or SELL, entry, SL, TP, lot and how long the signal is valid (5 minutes).
* Stop at most 100 pips (1 pip = 0.10 dollars of price, so 100 pips is 10.00). A setup whose stop is wider is NO TRADE: the stop is never moved.
* Target is the strategy's multiple of the stop (1:3 and a 60 minute exit for the Current signal, 1:2 and 60 minutes for Range breakout) and never closer than 100 pips.
* Risk is never above $25 (0.5 percent of $5,000), counting the stop, half the spread and slippage. The lot is the largest from 0.05 down to 0.02 (steps of 0.01) that fits. If even 0.02 would lose more than $25 it is NO TRADE. With the assumed costs, 0.05 lots fit a stop up to about $4.40 (44 pips), 0.04 up to $5.70, 0.03 up to $7.75, 0.02 up to $11.90. The 100 pip stop limit comes first.
* One trade is shown at a time. The next setup waits until the shown trade would have ended by its stop, target or time exit, judged from the stored prices.
* The news block stays on (`config/news.json`, fail closed). New entries only 07:00 to 17:00 UTC, none 12:00 to 14:30 UTC (the research rule).
* After 2 losses in a UTC day it stops until the next day.
* Settings and their status: `config/gold.json`. The multiples and time exits are the best of 1:1, 1:2 and 1:3 on the older data of `docs/PHASE10_RESEARCH.md`, where every one of them lost money. The 100 pip limits and the lot rule were never tested. Neither strategy is proven profitable.

## Install and start

1. Install Python 3.9 or newer (python.org). On Windows tick "Add Python to PATH".
2. Install Git (git-scm.com), or download the branch as a ZIP from GitHub and unzip it.
3. Open a terminal and run:

```bash
git clone -b claude/awesome-ritchie-ec68kf https://github.com/SyedRayyanAsif/day-trading.git
cd day-trading
```

4. Windows only, run once: `python -m pip install tzdata`
5. Get a free key at twelvedata.com. Put it in the terminal you will start from:
   * Mac or Linux: `export TWELVEDATA_API_KEY=your_key`
   * Windows PowerShell: `$env:TWELVEDATA_API_KEY="your_key"`
6. Start it: `python3 gold.py` (Windows: `python gold.py`). The first start downloads price history, 5 to 10 minutes.
7. Leave the window open. To stop, press Ctrl+C. To update later: `git pull`.

`python3 gold.py --once` refreshes, answers BUY, SELL or NO TRADE once and exits.

## Limits to know

* The hand entered NFP and CPI dates in `config/calendar_manual.json` go stale after 7 days and must be re-checked. When stale the command says NO TRADE (news calendar out of date). That is the fail closed news block, not a bug.
* Prices are Twelve Data mid prices, not your terminal's. Read the terminal spread before placing anything.
* Trade endings are judged from stored prices, so they can differ from what your terminal did.
