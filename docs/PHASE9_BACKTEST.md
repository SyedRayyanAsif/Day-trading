# Phase 9: the backtester

## What this phase is, and is not

It replays the real Phase 7 signal engine and the real Phase 8 risk engine over past minutes and reports what a person following the proposals by hand would have made, with costs, a delay and a one idea at a time rule. It then asks three honest questions of the result: is the sample big enough to say anything, could the same result come from random timing, and would a challenge account have survived.

It places no order and changes no setting. It does not tune anything: every Phase 9 number lives in `config/backtest.json`, was chosen before any result was seen, and is printed in every report together with a fingerprint of the signal and risk settings that produced it.

The honest summary of what it found is in the results section below: on the data available, no edge is shown, and the number of trades is far too small for any verdict.

## Commands

```bash
python3 -m xauusd.cli backtest --period dev --workers 4 --sensitivity --rescan-spreads 0.3,0.8 --selftest 30
python3 -m xauusd.cli backtest --period validation --workers 4 --sensitivity --rescan-spreads 0.3,0.8 --selftest 30
python3 -m xauusd.cli backtest --period final       # ONCE. A second run is refused unless --repeat-final is given
python3 -m xauusd.cli backtest --period all         # development and validation, never the final period
python3 -m xauusd.cli backtest --period dev --no-save   # print only, write nothing
```

Each run prints the report and saves `reports/backtest_<period>.json`. The final run also writes `reports/final_test_record.json` (when it ran, how many times, the git head, a fingerprint of the data and of every settings file). The reports are committed with the code, so the record of the single final run travels with it and the guard still works in a fresh clone. The market and news databases and the state folder are not committed.

## The three periods

Chronological, never overlapping, chosen in `config/backtest.json` before any result was seen.

| Period | From | To | Purpose |
|---|---|---|---|
| development | 2026-08-10 | 2026-10-12 | where problems are looked for |
| validation | 2026-10-12 | 2026-11-09 | a later stretch, looked at after the development run |
| final | 2026-11-09 | the last M1 bar (about 2026-12-08) | run once, after the code and settings are frozen |

If a result makes you want to change the signal or risk settings, that change is made on purpose and recorded, and the periods already looked at are then no longer out of sample. Neither the development nor the validation result was used to change anything.

## Data

Twelve Data M1, M15 and H1 spot gold bars (MID prices, not the FundedGrowX feed) from 2026-08-09 to 2026-12-08, read from `data/market.sqlite`. H4 and D1 are built from H1 with the terminal's market open boundaries. The dollar index exists only from 2026-09-28, so before that date the fundamentals part of the score is blank.

Past NFP and CPI dates for August to early December 2026 are in `config/calendar_history_2026.json`. BLS refuses automated downloads, so the dates came from web search results that quote the BLS schedule and agree across independent sites. They were not read from bls.gov, and the file says so. The backtest treats the calendar as fresh at every replayed minute, because it cannot know how fresh it was then. That is a stated limit, not a claim that the calendar was checked daily.

## How the replay works

Stage 1, the scan. For every open minute the real `evaluate` runs with only the bars that had closed by then. A bar is closed when its open time plus its length is at or before the minute. M1 windows must be full (600 bars) or the minute is skipped, exactly as a live call would refuse. Analyses are memoised per timeframe, the dollar index context is lazy, and the scan runs in two day chunks over a pool of processes. A parallel scan gives the same answer as a serial one (a test checks it).

Stage 2, from proposals to trades. A run of consecutive minute proposals for the same zone and side is ONE offer, acted on at its first minute (stacked tickets count as one idea). For each offer:

1. The simulated account is rebuilt with the real tracker from the trades so far, and the real risk check runs. The size is the risk engine's, never a habit.
2. The order arrives after the order delay and fills at the open of that M1 bar.
3. The person places it only if the open is inside the entry zone, the terminal spread is at most the proposal's limit, and the stop level has not traded before the order arrived (the proposal says discard in that case).
4. The trade is closed at its stop, at its target, or at the first bar at or after the maximum hold of 120 minutes.

## The cost model

All prices are mid prices. The terminal's real spread is not a number we have, so the cost is assumed, printed in every report, and tested by sensitivity runs.

| Item | Rule |
|---|---|
| Spread | 0.55 points by default, half paid on entry and half on exit |
| Buy | fills at mid plus half the spread (plus entry slippage), closes at the bid |
| Sell | fills at mid minus half the spread, closes at the ask |
| Stop | a market order: fills at the stop less (buy) or plus (sell) the stop slippage of 0.30, or at the bar open on a gap |
| Target | a limit order: fills at the target exactly, never better |
| One bar reaches both | the stop is taken first |
| Fill bar | checked for exits like every later bar |
| Time exit | the first bar open at or after the maximum hold, at the closing side of the spread |
| Order delay | 60 seconds, rounded down to whole minutes (the order lands on that bar's open) |
| Commission | from `config/instrument.json` (0.00 per lot, read from one terminal trade) |

## The account model

Each period starts a fresh $5,000 practice account. After a pass (PHASE_1_PASSED_PENDING_CONFIRMATION) or a breach, a new attempt starts. The risk engine protects the floor, so a breach occurs only through a gap. Open profit is marked at the closing side of the spread. An order in flight counts as an open idea.

## What the report says

Counts, win rate with its Wilson interval, expectancy in dollars and in R with a seeded percentile bootstrap interval, profit factor, drawdown on closed trades, the longest losing streak, results by side, setup, exit type and week, the stage 1 funnel (which gate stopped how many minutes), and why each offer was not taken.

The verdict rule is fixed in advance: with fewer than 100 trades the verdict is NOT ENOUGH TRADES, whatever the sign. With 100 or more, the 95 percent bootstrap interval of the expectancy in R decides: all above zero is POSITIVE EXPECTANCY SUPPORTED, all below is NEGATIVE EXPECTANCY, anything else is INCONCLUSIVE.

## The challenge Monte Carlo

It resamples whole weekdays of the period with replacement (days with no trade included, so a quiet day costs time as it did), applies each day's trade results to a fresh account, and stops at the first of a pass (target with enough days that had a trade), a breach (the static overall floor, or the day's loss from its starting balance reaching the daily limit) or the 250 weekday cap. It runs for the Phase 1 and the Phase 2 parameters in `config/challenge_fundedgrowx.json`. The firm's reset time and loss basis are unknown, so the daily limit is measured from the day's starting balance on closed results, which is a simplification. It reuses the period's own days, so it cannot know a regime the period did not contain. It is a reading of the sample, not a forecast.

## The shuffle test

Is the entry timing better than chance? For every simulated trade the side and the stop and target distances are kept, the entry is moved to a random open M1 bar of the period, and the mean result in R points is recorded, 500 times. The p value is the share of random runs at least as good as the real one, counting the real one. The test is validated on every run:

1. An oracle that runs both sides at the real entry times and keeps the better one is a look ahead and must be flagged, if the sample is big enough for any test to see it. The report prints the oracle's p value either way.
2. A coin flip of the side at the real entry times must not be flagged. It is judged over 20 flips, and the report gives the median p and the share of flips under 0.05.

A small p from a handful of trades is weak evidence, and the report says how many trades there were.

## The look ahead check

At sampled minutes the decision is recomputed with every later bar deleted. It must be identical. A deliberately leaky series is a test case and must be flagged. Both periods passed (50 of 50 and 45 of 45 sampled minutes).

## Results

### Development, 2026-08-10 to 2026-10-12 (45 weekdays), saved in `reports/backtest_dev.json`

| Item | Result |
|---|---|
| Proposal minutes, offers, trades | 167, 95, 39 |
| Offers not taken | 35 open idea limit, 11 loss lockout, 8 price outside the zone on arrival, 2 size did not fit |
| Win rate | 35.9% (14 of 39), 95% interval 23% to 52% |
| Net, final balance | -$86.80, $4,913.20 |
| Expectancy | -0.078 R (95% interval -0.39 to +0.28) |
| Profit factor | 0.83 (average win $29.48, average loss -$19.98) |
| Drawdown, longest losing streak | $172.59 (3.45%), 5 |
| By exit | 19 stops (all lost, -$436.57), 19 time exits (13 won, +$286.26), 1 target (+$63.51) |
| By side | buy 14 trades -$98.70, sell 25 trades +$11.90 |
| Monte Carlo | Phase 1 pass 6.6%, breach 70.3%. Phase 2 pass 18.2%, breach 67.2% |
| Shuffle test | real -0.167 R points, random timing -0.020, p = 0.733. Oracle p = 0.002, coin flip flagged in 0.0% |
| Verdict | NOT ENOUGH TRADES |

### Validation, 2026-10-12 to 2026-11-09 (20 weekdays), saved in `reports/backtest_validation.json`

| Item | Result |
|---|---|
| Proposal minutes, offers, trades | 44, 23, 15 |
| Offers not taken | 8 open idea limit |
| Win rate | 46.7% (7 of 15), 95% interval 25% to 70% |
| Net, final balance | -$111.95, $4,888.05 |
| Expectancy | -0.241 R (95% interval -0.60 to +0.16) |
| Profit factor | 0.47 |
| Drawdown, longest losing streak | $140.63 (2.81%), 2 |
| By exit | 8 stops (all lost, -$211.16), 7 time exits (all won, +$99.21), no target |
| By side | buy 7 trades -$87.68, sell 8 trades -$24.27 |
| Monte Carlo | 0.0% pass and 100.0% breach in both phases (11 weekdays with a trade) |
| Shuffle test | real -0.272 R points, random timing -0.114, p = 0.649. Oracle p = 0.046, coin flip flagged in 0.0% |
| Verdict | NOT ENOUGH TRADES |

### Pooled, a description of the two periods together and not a new test

54 trades, 21 won (38.9%, 95% interval 27% to 52%), net -$198.75, -0.123 R per trade (95% interval -0.37 to +0.15). Of the 54 exits, 27 were stops (all lost), 26 were time exits (20 won) and one was the take profit. The median take profit sits about 3.1 times the stop distance away from the entry, and it is almost never reached inside the 120 minute hold. The result therefore rests on where the time exit lands, not on the take profit.

### Sensitivity and rescans

One number at a time was moved (execution spread, order delay, stop slippage, maximum hold, risk per trade), and the signal engine was rescanned with a told spread of 0.30 and 0.80. No row of either period is clearly positive: every one is inside the noise of 15 to 44 trades. The development rescans gave -0.146 R (44 trades) at 0.30 and -0.025 R (30 trades) at 0.80. The validation rescans gave -0.280 R (15 trades) and -0.394 R (8 trades). The full tables are in the saved reports and in the printed output.

### The final period

Not run. It is meant to be used once, on frozen code and settings, and it would add roughly 15 to 20 trades, which still leaves the total under 100. Running it now would spend the only untouched data while the signal logic may still change. Run it only when you decide the logic is frozen.

## What this means

On the data available the system shows no edge, and no claim of one can be made either way, because 54 trades are too few for a verdict (100 are needed, and even 100 trades give a wide interval). The wide intervals (about plus or minus 0.3 R) include small positive values. Nothing here is a forecast, and nothing here supports trading the challenge with this signal yet.

## What is assumed, and what is unknown

* Prices are Twelve Data mid prices, not the FundedGrowX feed. The terminal's real spread, its minimum and maximum lot and its real slippage are not known. They are assumed and tested by sensitivity.
* The calendar is judged fresh at every replayed minute, and the NFP and CPI dates were not read from bls.gov.
* The dollar index is missing before 2026-09-28.
* The firm items that decide a real challenge are still unknown (reset time and timezone, loss basis, trading day definition, automation policy, prohibited strategies, maximum lot, consistency rule, Phase 2 balance). The Monte Carlo uses the simplest reading and says so.
* The trades come from one regime of four months. A different regime could behave differently.
* Whether a person would really have placed every offer, on time, is an assumption (the delay and the zone check are the only frictions modelled).

## Tests

`tests/test_backtest_series_scan.py`, `test_backtest_sim.py`, `test_backtest_sim_edges.py`, `test_backtest_stats.py`, `test_backtest_stats_edges.py`, `test_backtest_edges_run_scan.py` and `test_backtest_run_cli.py`, with `tests/backtest_helpers.py`. The whole suite (849 tests) passes on Python 3.9, 3.11, 3.12 and 3.13. They include: replay equals the live engine exactly on the Phase 7 story and on real data, the look ahead check and a leaky series that must be flagged, a parallel scan equals a serial one, hand worked fills and exits for both sides with every boundary pinned to the last tick, the attempt rollover, the Monte Carlo limits, the shuffle test (random timing is not flagged, an informed picker and the oracle are), and the command end to end including the once only guard for the final period.

Mutation check: I made 517 deliberate changes to the Phase 9 code (every comparison, arithmetic and boolean operator, every `not`, every number and true or false constant, in the simulator, the statistics, the shuffle test, the Monte Carlo, the series, the scan, the self check and the period runner) and ran the tests against each one. 480 were caught. The first pass over the simulator, shuffle, Monte Carlo and statistics code left 148 of its 405 changes uncaught. The survivors of each pass were read and turned into exact boundary tests (`test_backtest_sim_edges.py`, `test_backtest_stats_edges.py`, `test_backtest_edges_run_scan.py`). Writing the tests also found one real bug (the shuffle test's list of eligible bars started at bar 0 when no bar followed the period start).

37 were not caught, and each was read:

| Count | What they are | Why no test can tell them apart |
|---|---|---|
| 13 | the `1e-9` and `1e-12` tolerances on float comparisons, and `<=` against `<` beside them | with the tolerance in place both forms give the same answer |
| 11 | labels and roundings in the synthetic account events handed to the real tracker: sequence numbers, a phase label it ignores, a snapshot balance rounded to the cent against a one dollar tolerance, and a one dollar equity shown while nothing is open | I could not build a case where they change a decision. That is a judgement, not a proof |
| 10 | the analysis memo key, the worker count threshold, a default argument the runner always overrides, the resample count inside the sensitivity rows (which print no interval), the sort key of non overlapping chunks, a one second shift inside a minute that is printed to the minute | they change speed, path or a label, not a number a report shows |
| 3 | a tie in a random coin draw (probability zero), and the 0.05 threshold of the coin flip check with its `<` against `<=` | the p values the tests produce are never between 0.05 and 0.1, so the threshold is not pinned. This is a real, small gap in what the tests pin |

The Phase 7 and Phase 8 code was mutation tested in their own phases and is not repeated here.
