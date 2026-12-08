# Phase 10: strategy research and paper mode

Asked for on 2026-12-08: at least two years of XAUUSD M1, the current signal plus at most three simpler strategies with realistic costs and different take profit and time exit settings, choose on older data only, test the choice once on newer data, then a live paper mode at 0.5 percent risk with a weekly summary. Never a real order.

## Result in one line

Nothing was profitable among the first 51 configurations. On the older block (2024-12-02 to 2026-05-01, 17 months) none of the 51 configurations has a positive expectancy in both halves with at least 100 trades. So nothing was chosen, and the newer block (2026-05-01 to 2026-12-08) was never touched. `reports/research_test_record.json` does not exist.

## Data

965,725 Twelve Data XAU/USD M1 bars from 2024-10-01 to 2026-12-08 (771,004 inside spot gold hours), M5, M15 and H1 built from them. Dukascopy was tried first and rate limited this machine (HTTP 429 and 503), so it is not used. Prices are mid prices, not the FundedGrowX feed.

## Method, all fixed in `config/research.json` before any result

* Costs: spread 0.55, stop slippage 0.30, order delay 60 s, no commission. A stop out is exactly minus 1 R, the spread is paid on entry and exit.
* Risk 0.5 percent of the running balance at the stop, no lot rounding in the research. One position at a time, at most 3 entries a day, entries 07:00 to 17:00 UTC, none from 12:00 to 14:30 UTC (the 08:30 New York releases). The dates of NFP, CPI and PCE for 2025 and early 2026 are not in the calendar, so the news gate is replaced by this time of day skip for every strategy, and FOMC stays required (`config/news_research.json`).
* Strategies, stop 1.5 ATR of M15 (never closer than 3 points): trend pullback (H1 EMA50 against EMA200, M15 close back across EMA20), Asian range breakout (first M15 close beyond the 00:00 to 07:00 UTC range before 11:00 UTC, once a day), mean reversion (M15 close outside Bollinger 20, 2 with RSI under 30 or over 70). Plus the current signal engine as it is, scanned minute by minute with closed bars only.
* Grids fixed in advance: take profit 1, 1.5, 2, 3 R (the signal also its own target) and time exit 60, 120, 240 minutes. 51 configurations.
* Rule: at least 100 trades, expectancy above zero, and above zero in both halves of the older block. The best passing one would then be tested once on the newer block, and `research test` refuses a second run.

## What the older block showed

| strategy | trades per setting | best expectancy | worst |
|---|---|---|---|
| range breakout | 206 | +0.005 R (1.5 R target, 60 min; interval -0.10 to +0.12, first half -0.09) | -0.15 R |
| trend pullback | about 540 | -0.019 R | -0.061 R |
| mean reversion | about 255 | -0.067 R | -0.111 R |
| current signal | about 80 | -0.085 R | -0.242 R |

The one positive result is noise: 0.005 R is nothing, its interval spans zero, and it lost in the first half. Picking the best of 51 tries would flatter it further. The current signal is the worst of the four, in line with the Phase 9 result. It has about 80 trades in 17 months, and before 2026-09-28 it sees no dollar index data, so its fundamentals score is lower there.

## Second round: three more strategies, and the one test

After the first result I added three more textbook strategies (Donchian 20 bar breakout with the H1 trend, previous day high or low breakout, false break fade of the Asian range), defined in git before their first result, and reran the selection with the same rule on the same older block. That makes 87 tries, so a best result is flattered more than before. 8 of 87 were positive and all 8 were previous day breakout, whose neighbouring settings were also positive, which is more convincing than a lone number. Donchian was clearly negative (best -0.13 R, interval all below zero).

Chosen on the older block: previous day breakout, 2 R target, 240 minute time exit: 232 trades, +0.107 R per trade, +$640 on $5,000, positive in both halves (+0.09 and +0.12), interval -0.05 to +0.25.

The single test on the newer block (2026-05-01 to 2026-12-08, never used before, `reports/research_test_record.json` now exists, a second run is refused): 90 trades, 41 wins (45.6%), net +$35.59 (+0.7 percent in 7 months), +0.019 R per trade, interval -0.22 to +0.26, worst drawdown 4.0 percent, 18 of 32 trading weeks lost. Exits: 44 stops, 18 targets, 28 time exits (23 of them in profit). Verdict: NOT ENOUGH TRADES (90 of the 100 needed). The result is positive but indistinguishable from zero, and far below the older block's +0.107 R, which is what a flattered pick looks like on fresh data. It is not evidence of an edge.

## Paper mode

```
python3 -m xauusd.cli paper check --strategy range_breakout --tp 1.5 --hold 60 --refresh
python3 -m xauusd.cli paper run --every 60 --strategy range_breakout --tp 1.5 --hold 60
python3 -m xauusd.cli paper weekly
python3 -m xauusd.cli paper status
```

Shows BUY, SELL or NO TRADE with entry, stop, target, lots and risk, logs every check to `state/paper/signals.jsonl`, opens one paper trade per signal and records its result by itself in `state/paper/trades.jsonl` (the same fill and exit code as the research). `--refresh` pulls the last two days of M1 from Twelve Data and needs `TWELVEDATA_API_KEY`. With no chosen strategy it needs `--strategy` and then labels every answer UNPROVEN. `state/` is not committed, so it lives only as long as the machine it runs on. Nothing here places, changes or cancels an order.

## Limits

* Mid prices and assumed costs, not the terminal's. The real spread and slippage are unknown.
* 51 tries on 17 months: a negative table is believable, a positive one would not have been.
* The simple strategies are textbook versions. Other rules, markets or timeframes were not tried, and that is not a claim that nothing works.
* The challenge rules (daily and overall loss limits) are not applied in the research, only in Phase 8.


## Update 2026-12-08: 4 hour candles moved to the terminal's grid, Current signal rerun once

The user's terminal 4H axis showed candle times 03:00, 07:00, 11:00 and 19:00 in terminal time (UTC+3), that is 00:00, 04:00, 08:00 and 16:00 UTC. The engine had built 4 hour candles from the market open (23:00 UTC), three hours out of step with 4 hour candles that the terminal shows. `config/market_hours_dukascopy.json` now sets `h4_anchor_utc_hours` to 0. Daily candles still open at the market open (no 1D chart has been seen). Only the Current signal reads H4, so the other strategies are unchanged.

The Current signal was rescanned over both blocks and evaluated once (`reports/research_current_signal_h4fix.json`). The setting was picked on the older block only.

| | Before the fix | After the fix |
|---|---|---|
| Older block pick | 1.5 R, 240 min, 79 trades, -0.085 R | 3 R, 60 min, 81 trades, -0.071 R |
| Newer block trades | 70 | 69 |
| Newer block net profit (risk 0.7 percent) | +$386 | -$288 |
| Win rate, average win, average loss | 51.4 percent, $43.62, -$34.84 | 49.3 percent, $22.86, -$30.44 |
| Average per trade, 95 percent range | +0.16 R (-0.11 to +0.42) | -0.12 R (-0.33 to +0.09) |
| Maximum drawdown | 6.0 percent | 10.8 percent |

The earlier profit of the Current signal on the newer block did not survive the correction. Neither version is reliably profitable, and the newer block has now been looked at twice for this strategy.
