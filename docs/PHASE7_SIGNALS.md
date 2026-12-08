# Phase 7: the signal engine

## What this phase is, and is not

It answers one question on demand: is there a BUY, a SELL or NO TRADE on XAUUSD right now, and why. NO TRADE is the default and the most common answer.

It proposes. It never places an order, it does not size a trade, it does not check a trade against the account rules, and nothing it prints is approved. Sizing and the account rules are Phase 8 (`risk-check` runs this engine and then that one), approval is Phase 10, and the proposal says all of that in its own status line. The score it prints is a checklist with untested weights, not a probability, and the win probability field says "not calibrated" because no backtest exists yet (Phase 9).

## Command

```bash
python3 -m xauusd.cli signal                          # as of now, on the stored Twelve Data bars
python3 -m xauusd.cli signal --spread 0.62            # the spread you read in the terminal, in price points
python3 -m xauusd.cli signal --at 2026-12-04T14:20:00Z    # replay from stored bars
python3 -m xauusd.cli signal --json
```

The exit code is 0 only when there is a proposal. There is no option that skips or loosens a gate, and a test fails if one is added. Every threshold lives in `config/signals.json`.

Refresh the bars first (needs `TWELVEDATA_API_KEY` in the environment, never in a file):

```bash
python3 -m xauusd.cli fetch-twelvedata --days 1 --base M1 --build M5,M15,H1
```

A replay judges the news calendar freshness and the dollar context as of that time from what is stored now, so it is a look at the logic, not a record of what was knowable then. The report says so.

## How a proposal is built

### 1. Hard gates

Any failure means NO TRADE. All seven are always evaluated and every failure is listed, not just the first.

| Gate | Passes when | Setting |
|---|---|---|
| instrument specification known | contract size, tick size, minimum lot and lot step are at least `inferred` | `config/instrument.json` |
| data complete and fresh | H4, H1, M15 and M1 each have 60 or more closed bars, and the last closed bar is no older than one bar period plus 240 seconds | `max_data_age_s` |
| market open | the observed spot hours clock says open | `config/market_hours_dukascopy.json` |
| away from market closures | no closure within 30 minutes ahead or 60 minutes back (daily break, Friday close, week open) | `rollover_before_min`, `rollover_after_min` |
| news blackout clear | the Phase 6 blackout is CLEAR over the next 120 minutes. UNKNOWN and BLOCKED both fail, and so does a missing news state | `max_hold_minutes` |
| spread acceptable | a measured spread is above 0 and at most 1.2 points. Without `--spread`, 0.55 is assumed and the report says "NOT MEASURED" | `max_spread`, `assumed_spread` |
| higher timeframes agree | H4 and H1 both trend the same way, and only that side is allowed | `bias_tfs` |

Only closed bars are ever used. A bar counts as closed when its open time plus its length is at or before the as-of time, so a forming bar and every bar after the as-of time are invisible, whatever the caller passes in.

### 2. Setups

A setup needs three things, all on bars that closed before the as-of time:

* A zone on M15 in the allowed direction: an order block, a fair value gap, or the level of a liquidity sweep that was reclaimed. Zones older than 96 M15 bars (sweeps 16) or invalidated by a close beyond them are not used, and a touch of price that happened before the zone's bar had closed does not count as a retest.
* A retest: price traded back into the zone on M1 within the last 30 minutes.
* A trigger: an M1 break of structure back in the trade direction, at or after the last touch, no more than 2 bars old (age 0, 1 or 2).

With a zone but no retest the state is idle, with a retest but no trigger it is waiting. Idle zones are only summarised, waiting ones are listed, and the three nearest zones are shown as "being watched".

### 3. Shape of the trade

Feed prices are treated as mid prices. A buy fills at the ask (mid plus half the spread) and is stopped and takes profit at the bid, so the spread is paid on both ends. A sell is the mirror.

* The stop sits beyond the zone's wick or the pullback extreme, whichever is further, plus 0.15 times the M15 ATR plus the spread. Stops round away from the entry and targets towards it, to the 0.01 tick, so rounding only ever makes the trade look slightly worse.
* The target is the nearest open structural level beyond the price: resting liquidity (previous day high and low, equal highs and lows, session highs and lows) or an unbroken swing. A level that any later bar has traded through is used up. The target is set inside the level by the spread.
* The entry zone is the feed price plus or minus 15 percent of the stop distance, so a small offset between this feed and the terminal cannot move a passing trade into a failing one unseen. Reward to risk is judged at the worst edge of that zone.

Five shape gates then apply to every candidate: geometry sane (stop and target on the right sides), stop at least 0.5 times ATR, stop at most 3.0 times ATR, spread at most 10 percent of the stop, and reward to risk at least 2.0 at the worst edge (the 2.0 is your own rule from the plan).

The spread rule has a practical consequence worth knowing. With the assumed 0.55 spread a stop under about 5.5 points is refused, and with a measured 0.40 a stop under about 4 points. Tight M1 scalps with small stops are therefore mostly not proposed unless you give the real spread.

### 4. The score

A candidate that passed everything is scored out of 100 as a checklist, one line per component with its weight, the raw value and the reason. The minimum is 60. The score is only looked at after every gate has passed, so it can never rescue a trade a gate refused.

| Component | Weight | Earns points for |
|---|---|---|
| structure | 10 | M15 trend with the trade, and price in discount for a buy or premium for a sell on H1 |
| htf_alignment | 15 | 0.7 for H4 and H1 agreeing (required), more or less when D1 agrees or disagrees |
| liquidity | 10 | opposite side liquidity swept and reclaimed recently |
| zone_quality | 15 | order block from a CHOCH, overlapping zones, a younger zone |
| momentum | 10 | EMA20 against EMA50, RSI inside the band, M1 MACD histogram sign |
| entry_confirmation | 10 | CHOCH over BOS, break on a displacement bar |
| fundamentals | 5 | distance to the next scheduled release, dollar and yield conflict |
| volatility | 5 | M15 ATR against its 100 bar median, full inside 0.7 to 1.6 |
| spread | 5 | spread as a share of the stop, capped at half when the spread is assumed |
| reward_risk | 15 | reward to risk at the worst edge, 0.4 at the minimum and full at 3.0 |

Every weight and every threshold is a hypothesis chosen before looking at results and not tuned on history. Phase 9 measures them and may throw them away.

### 5. Choosing and reporting

The candidate with the highest score is proposed; ties go to the smaller risk, then the younger zone. The proposal carries the entry zone, stop, take profit, reward to risk at the feed price and at the worst edge, the maximum spread to accept in the terminal, a five minute expiry (in UTC and terminal time), invalidation rules, a "before you place anything" list, the reasoning split into technical, liquidity, momentum and fundamental, and the full score table.

## Your usual lot size against the plan's risk limit

You said that on the $5,000 account you usually trade 0.06 or 0.08 lots in total. The proposal shows what the stop would cost at those sizes as information only, at the worst edge of the entry zone and with the spread included (commission is unknown and not included):

| Stop distance | 0.06 lots | 0.08 lots |
|---|---|---|
| 4.7 points (the test story, worst edge of the entry zone, spread included) | $28 (0.57%) | $38 (0.75%) |
| 8 points | $48 (0.96%) | $64 (1.28%) |

The provisional plan risks 0.5 percent ($25) per trade. At 0.08 lots a stop of more than about 3 points already exceeds that (about 4 points at 0.06 lots), and an 8 point stop at 0.08 lots risks about 1.3 percent. Phase 8 now sizes trades from the stop (`docs/PHASE8_RISK.md` has the table), so it gives you fewer lots than you are used to unless the 0.5 percent is raised. That is your decision, and I have not changed anything. The daily loss limit is 5 percent, so two full losses at 0.08 lots with 8 point stops would use about 2.6 percent of it.

## Smoke replay on stored data

To see the engine run on real bars (no tuning, nothing changed afterwards) I replayed it every 10 minutes from 10 November to 7 December 2026 on the stored Twelve Data bars while the market was open: 2,748 evaluations, 0 errors.

* Higher timeframes disagreed in 876 evaluations (32 percent), and a market closure was near in 171 (6 percent).
* Candidates seen: 10,975 waiting, 62 rejected (43 of those on reward to risk), 4 below the minimum score and 11 proposals. The most common wait by far (10,098) was price not having come back to the zone, then no M1 break back yet.
* 10 proposals came out of those evaluations, 8 sells and 2 buys, with scores from 61.0 to 76.2, stops from 6.3 to 14.3 points and reward to risk from 2.0 to 6.7 at the worst edge. Three of the sells fall inside 80 minutes of 19 November, so they are about 8 separate ideas in four weeks.

Read this as "it runs, and it is selective", not as performance. It used the assumed spread 0.55 and a news state forced to CLEAR (the calendar did not cover the whole month), a ten minute step misses most fresh triggers (a trigger lives for 3 minutes), and no trade outcome was measured.

## Limits and unknowns

* Unvalidated. No backtest, no forward test, no probability. Every number in `config/signals.json` is an assumption except the four you stated (M15 and M1 as your timeframes, the 1:2 minimum reward to risk and your usual lot sizes).
* The data is Twelve Data mid prices. M1 bars there are not continuous and labelled one minute later than Dukascopy (`docs/DATA_TWELVEDATA.md`), so M1 retests and triggers are approximate. Prices differ from the FundedGrowX feed by a few tenths, which is why the entry zone and the worst edge rule exist.
* H4 and D1 candles open when the market opens, which is what you said the terminal does. `signal` builds them itself from stored H1 bars (`xauusd/data/htf.py`), using the open of the spot clock, 18:00 New York time: 23:00 UTC in winter, 22:00 UTC in US summer time, so the change of hour follows the US clock change by itself. Stored H4 and D1 rows are ignored by `signal`. The conversion from "when market opens" to 18:00 New York is inferred, not read off a chart. Please read the open time of one terminal 1D candle: it should show 02:00 Turkey time in winter (03:00 from mid March 2027 if the terminal keeps Turkey time all year). D1 is only context and may be absent.
* The terminal's spread, commission, minimum and maximum lot are unknown. You said the spread is normal, like other brokers in that range, which is not a number. The spread is assumed unless you pass `--spread`.
* The terminal draws no candles on weekends and does draw them in the daily break (both stated). The engine still treats the 22:00 to 23:00 UTC hour as closed for NEW trades and stays away from it, because liquidity is thin there and the feed jumps. The break candle is part of the H4 and D1 bar it falls in, as it would be on the terminal.
* The firm items are still open: when the daily limit resets, the loss basis, what counts as a trading day, whether any automation or news trading is restricted, prohibited strategies, a maximum lot, any consistency rule, and the Phase 2 balance. Challenge mode stays locked with 9 blockers until they are known.
* News: NFP and CPI dates are hand entered from web search and expire after 7 days unless re checked (`docs/PHASE6_NEWS.md`). The dollar and yield context is read from Yahoo data and only adds a little to the fundamentals component. When it is missing the proposal says so.
* One structural target per candidate. A more distant or partial target, trailing and break even rules, and holding past the 120 minute horizon are not modelled.

## Tests

`tests/test_signals.py` (the parts) and `tests/test_signal_engine.py` (the whole engine on synthetic stories from `tests/signal_story.py`). Every expected number was worked out by hand with arithmetic that does not use the code under test, including the full BUY story: ATR 2.789368, stop 4050.92, entry zone 4054.20 to 4055.43, take profit 4073.81, reward to risk 3.86 at the worst edge, and a loss of $28.26 and $37.68 at 0.06 and 0.08 lots.

* The same story reflected around a price must give the exact mirror SELL, with the same score and reward to risk.
* A look ahead test gives the engine the story with a crash and a spike after the as-of time, partial bars and garbage bars, and requires an identical answer to the data cut at that time, at every third minute of the last hour.
* Every gate is tested at its boundary and in its fail closed direction, and a failed gate is shown to produce no candidates at all.
* The settings loader is tested for every kind of malformed value.

Together they hold 140 tests (the whole suite held 383 at Phase 7, the README has the current count).

Mutation check: I made 208 deliberate changes to the new code (rounding, fills, stops, targets, every gate and its boundary, the retest and trigger rules, the closed bar rule, candidate choice, every score component, the settings loader and the command) and ran the tests against each. The first run missed 23 of them. Eighteen were real gaps and are now tests: float noise in the rounding, a zero stop distance, a reward to risk exactly at the minimum, a pullback low from before the zone existed, the known time of gaps and sweeps, equal EMAs and a flat MACD for a sell, the watched zone list, the M1 window and target reference price, a pullback below the block, the daily chart being read, the percentage of balance and the news horizon. All are now caught. Five survivors are equivalent and left as they are: a duplicate guard that a second guard already covers (`proposal built past a failed gate`), a score band edge where the score is continuous across it, NaN and infinity checks that every bounded setting already refuses by its range, and the command trimming M1 bars that the engine trims again itself. The same check on the Phase 6 hardening (24 changes) missed three, which are now tests too.
