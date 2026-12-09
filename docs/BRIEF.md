# The `brief` command

One plain reading of gold right now. It never places, changes or closes an order, and it is not a signal.

```bash
python3 -m xauusd.cli brief                  # refresh prices, print the brief once
python3 -m xauusd.cli brief --no-refresh     # stored prices only (works offline)
python3 -m xauusd.cli brief --every 15       # a new brief every 15 minutes, with a CHANGE line when something flips
python3 -m xauusd.cli brief --refresh-news   # also refresh the Fed and BEA calendar and the dollar context first
python3 -m xauusd.cli brief --no-signal      # skip the BUY, SELL or NO TRADE block
python3 -m xauusd.cli brief --json           # the same reading as JSON
```

It needs `TWELVEDATA_API_KEY` in the environment, except with `--no-refresh`. Set it in the terminal you start from, never in a file in this repo.

## What it shows

* **Trend** on M5, M15 and H1: structure (higher highs and lows broke up or down), EMA20 and EMA50, RSI, ATR and whether volatility is quiet, normal or active.
* **Levels**: the nearest resistance and support from the swing levels of the three timeframes and the previous day high and low.
* **Dollar and yields**: the dollar index and the 10 year yield. A rising dollar or yield reads bearish for gold, a falling one bullish. If the usual inverse link is not showing, the brief says so.
* **News and NFP**: the next NFP, CPI, FOMC or PCE and the hours left. Before a release there is no bias, only the scenario from `config/news.json` (above forecast reads bearish, below reads bullish, inside the band neutral). After a release with a forecast and an actual entered (`set-values`), it reads that figure for 36 hours.
* **Trading window** and the **calendar status** (the NFP and CPI dates go stale after 7 days and must be re-checked).
* **Signal**: the `gold` command's answer. Both strategies behind it are UNPROVEN (`docs/PHASE10_RESEARCH.md`).

## How the overall lean is built

Every weight is an assumption, not a tested edge.

| part | rule |
|---|---|
| timeframe lean | structure up or down is 2 points, price against EMA50 is 1, EMA20 against EMA50 is 1, RSI 55 or more or 45 or less is 1. Three points or more calls a direction. Unclear structure is never called a direction. |
| technical lean | H1 counts 3, M15 counts 2, M5 counts 1. Three or more calls a direction. |
| dollar and yield | one point each, two points calls a direction |
| news | the newest released figure, bullish or bearish counts 2 points |
| overall | 2 x technical + dollar and yield + news. Three or more is a lean, anything else is MIXED |

MIXED means stand aside. Technical alone can reach only 2 points, so the brief never calls a lean without a second part agreeing.

## Limits

* The NFP and CPI forecast figures are typed by you (`set-values`). No primary source publishes a consensus.
* Prices are Twelve Data mid prices, not your terminal's.
* A lean says what conditions look like. It does not say price will go that way. The brief has no measured hit rate.
* State is kept in `state/brief/` (`last.json`, `briefs.jsonl`). `state/` is not committed.
