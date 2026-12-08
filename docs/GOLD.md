# The `gold` command

One command that watches live XAUUSD with the Current signal and Range breakout. It only proposes. It never places, changes or closes an order.

## What it does

* Checks every minute. When a setup appears it plays a sound and shows only: BUY or SELL, entry, SL, TP, lot and how long the signal is valid (5 minutes).
* Lot is sized for 0.5 percent of $5,000 at the stop, rounded down, never above 0.04. The smallest lot in `config/instrument.json` is 0.02 (inferred). A stop so wide that 0.02 would risk more than 0.5 percent is NO TRADE.
* One trade is shown at a time. The next setup waits until the shown trade would have ended by its stop, target or time exit, judged from the stored prices.
* The news block stays on (`config/news.json`, fail closed). New entries only 07:00 to 17:00 UTC, none 12:00 to 14:30 UTC (the research rule).
* After 2 losses in a UTC day it stops until the next day.
* Settings and their status: `config/gold.json`. Take profit is 1.5 R for both strategies and the time exit 240 and 60 minutes, each the best setting on the older data of `docs/PHASE10_RESEARCH.md`. Neither strategy is proven profitable.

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
