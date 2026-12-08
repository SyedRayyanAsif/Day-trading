# Twelve Data spot XAU/USD (Phase 4c)

## Why this source

The FundedGrowX terminal has no export and no API. Yahoo only has COMEX futures (GC=F), which sit about 24 points above spot. Dukascopy publishes finished days only, and its server was unreliable, so only 8 days of spot data were stored. You supplied a Twelve Data key. It serves spot XAU/USD as 1 minute candles up to the minute that just closed, with history back to 6 April 2020.

It is still not the FundedGrowX feed. Treat every number built on it as an approximation of what the terminal shows. I have not read Twelve Data's terms of use for this kind of storage. The database stays out of git.

## What I measured (7 December 2026, real data)

### 1. Against your terminal screenshots, the main result

The 15M chart in your screenshot covers 04:30 to 21:45 UTC (terminal time minus 3 hours). Reading its price axis:

| | Terminal (read off the chart) | Twelve Data M15 | Yahoo GC=F M15 |
|---|---|---|---|
| Highest candle | about 3797.8, the 08:45 candle | 3798.95, the 08:45 candle | 3823.10, the 08:45 candle |
| Lowest candle | about 3747.2, the 17:30 candle | 3747.70, the 17:30 candle | 3771.60, the 17:30 candle |

Twelve Data lands on the same candles as the terminal and within about 1 point on level. The futures series is 24 to 25 points higher, so it is the wrong instrument for XAUUSD levels. On the 5M chart the 20:35 candle matches (terminal body about 3774.5 to 3779, Twelve Data open 3775.68, close 3778.80, high 3779.00, low 3774.37). The 20:40 candle does not match exactly: the terminal wick reads about 3782.9 and the candle is red, Twelve Data has 3784.59 and a green candle. The terminal's last price (3777.82 and 3778.31 in the two screenshots) is within 0.5 of the Twelve Data bars at 21:45 and 21:50. The pixel reading itself is good to about half a point. So levels agree, individual candles can differ.

### 2. Against Dukascopy, 2 to 9 November (11,521 Twelve Data bars, 8,280 Dukascopy bars)

* Price type: Twelve Data minus Dukascopy bid averages +0.295 at the best time alignment. Dukascopy's median spread is 0.55, so Twelve Data is close to a mid price. If the terminal shows the bid, expect Twelve Data to read about 0.27 higher.
* Time labels: the best alignment is Twelve Data minute T+1 against Dukascopy minute T (mean absolute close difference 0.675, against 1.18 with no shift). On the 6 November jobs report the fall to 4027 is in Dukascopy's 13:30 bar and in Twelve Data's 13:31 bar. Whether the terminal's 1 minute labels follow Twelve Data or Dukascopy is not known. At 5 and 15 minutes the Twelve Data labels matched the terminal's candles.
* Twelve Data's native 15 minute bars equal bars built from its own 1 minute bars in 768 of 768 cases, and its native hourly bars do in 192 of 192, so coarser bars are built here from the finer ones. Its 4 hour bars sit on the UTC grid. Its daily bars are not used.
* No bar in 11,521 broke the high/low bracket.

### 3. Weaknesses of the 1 minute bars

* They are not continuous. The open differs from the previous close by a median of 0.23 (Dukascopy 0.02), 1.44 at the 95th percentile (0.17), 2.52 at the 99th (0.30), and 14.3 at worst. Average bar range is similar (1.95 against 2.10).
* Many bars in fast minutes have open equal to the high or the low. Any logic that depends on the exact path inside a minute, such as which of a stop or target was hit first, is unreliable on this data. Entry timing on M1 is approximate.

### 4. Hours

The feed has bars through the weekend and through the daily break (Dukascopy's 22:00 to 23:00 UTC), none of them flat. The Saturday I checked had 1,440 bars inside a 0.15 wide range, and Sunday drifted to within 0.33 of Dukascopy's Sunday open. Those are real quotes, but not hours when interbank spot trades. They are stored as given. Anything that depends on trading hours must mask them. Whether the FundedGrowX terminal quotes in those hours is not known.

### 5. How the feed's hours changed over time (hourly history from April 2020)

* 2020 to 2024: normal spot hours. Closed from 17:00 to 18:00 New York each weekday, closed from Friday 17:00 to Sunday 18:00 New York.
* 2025: weekend and break quotes start to appear, patchily.
* 2026: quotes around the clock, no missing hours at all.

A backtest over several years therefore sees a different calendar in different years. Mask to normal spot hours before testing, so every year is treated the same. Weekend gaps are real market closures, not data loss.

## What is stored (7 December 2026)

| Timeframe | Bars | From | Source of the bars |
|---|---|---|---|
| M1 | 174,118 | 2026-08-09 | downloaded |
| M5 | 34,815 | 2026-08-09 | built from M1 |
| M15 | 61,044 | 2024-12-08 | downloaded (older part), built from M1 (recent part) |
| H1 | 42,618 | 2020-04-07 | downloaded (older part), built (recent part) |
| H4 | 11,091 | 2020-04-07 | built from H1 or M15 |
| D1 | 1,966 | 2020-04-07 | built from H1 or M15 |

The history download used 57 requests. Holes, counting only bars missing while spot gold is normally open: M1 has 12 holes (16 minutes), nearly all in a thin stretch on 10 September between 01:22 and 05:26 UTC. M15 has 47 holes (574 bars), most of them in 2025. H1 has 151 holes (768 hours) spread over all the years. Bars missing in closed hours are not holes. `validate` for this source uses the observed spot hours of `config/market_hours_dukascopy.json`, which also match the feed's own pattern in 2020 to 2024. About 1,000 one minute bars are flagged as spikes, roughly three quarters of them in the 22:00 to 23:59 UTC rollover hours, where the feed is thin and then jumps.

## Command

```bash
export TWELVEDATA_API_KEY=...        # the key is read only from the environment
python3 -m xauusd.cli fetch-twelvedata --base M1 --days 120 --build M5,M15,H1,H4,D1
python3 -m xauusd.cli fetch-twelvedata --base H1 --from 2020-04-07 --build H4,D1
python3 -m xauusd.cli validate --symbol XAUUSD --source twelvedata --tf M1
```

Options: `--base` (M1, M5, M15 or H1, what is downloaded), `--build` (coarser timeframes made from the base; a bucket is built only when every bar that should exist while spot gold is open is present, a bucket with a hole while the market was open is skipped and counted, and `--strict-buckets` demands every bar whatever the hours), `--anchor-hours` (where H4 and D1 start after 00:00 UTC), `--pause 8` (the free plan allows 8 requests a minute), `--retries`, `--backoff`, `--max-calls 120` (refuses a larger run and says how many requests it needs).

How it behaves:

* Every request asks for UTC and for a window of at most 5000 bars. The provider treats both dates as inclusive and, when a window holds more than 5000 bars, returns the newest 5000 whatever the order setting says. Bounded windows avoid that.
* Each page is stored as it arrives. A span older than what is stored is paged newest first, so a stopped run leaves no hole, and running the same command again continues from there. Holes inside a stored range are not searched for, `validate` reports them.
* Only closed bars are kept. The forming bar is dropped and counted. A bar on the wrong grid, a bar in the future (a sign of a time zone mix up), or two conflicting rows for one minute stop the run. Rows that break the high/low bracket, have a missing or non positive price, or fall outside the requested window are dropped and counted in the summary.
* Bars outside spot hours are never required for a bucket, but where the feed has them they stay in the bucket exactly as given.
* Rate limit replies wait out the minute and retry. A daily limit stops the run at once. A refusal such as a bad key is not retried.
* The key never appears in a message, a log line or an error. It was pasted into this chat, so rotate it on the Twelve Data dashboard when you can.

## What is stored

Source `twelvedata`, symbol `XAUUSD`. M1 closed candles labelled by bar open in UTC, other timeframes built from them. Volume is 0.0 and spread is unknown, because the feed has neither. The stored H4 and D1 start at 00:00 UTC, which is not where the terminal draws them (it opens them when the market opens, 18:00 New York time, so 23:00 UTC in winter and 22:00 UTC in summer, `docs/PHASE7_SIGNALS.md`). The signal engine does not read the stored H4 and D1: it builds its own from H1 at the market open, so `--build H4,D1` is no longer needed for it.

## The Google snapshot you sent

It does not match either feed cleanly. Its 7 December high (3823.14) equals the futures high, its 4 December low (3630.77) matches spot, and it lists a Sunday 6 December session. I did not use it as data.

## Tests

`tests/test_twelvedata.py` holds 45 offline tests and the full suite is 232 passing on Python 3.13 and 3.9. They run against a fake endpoint that copies the behaviour I measured (inclusive dates, the newest 5000 rows of a full window) and against 12 real rows from the 6 November jobs report, including the spike minute. No test touches the network or needs a key.

The adapter and the bar builder were mutation checked with about 45 deliberate code changes. Five were real gaps in my tests and are now tests: an infinite price, the advice shown for a refused key, the length of the rate limit wait, a backoff that stops doubling in one of its three retry paths, and a half hour style anchor leaking into hourly bars. Two survivors are equivalent, because a span that comes out empty is filtered out a line later. One change, a paging loop that never ends, is caught only because the test run runs out of memory, not by an assertion, since the windows are planned before the first request. None of this proves the adapter right against the real service, only that the tests notice when the code changes.

## Still unknown

* The FundedGrowX spread and its real price feed. Compare again whenever you send chart screenshots.
* Whether the terminal's 1 minute candles are labelled like Twelve Data's or like Dukascopy's. A screenshot of the 1M chart showing about 60 candles lets me match them candle by candle.
* Where the terminal's 4H and daily candles open, and whether it shows candles on weekends and during the 22:00 to 23:00 UTC break.
* Twelve Data's terms of use for stored data.
