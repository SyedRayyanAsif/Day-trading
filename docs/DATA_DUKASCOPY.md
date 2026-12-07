# Dukascopy spot data (Phase 4b)

## Why this source

The FundedGrowX terminal has no export and no API that this project can read. Yahoo only offers COMEX futures (GC=F), which differ from spot gold in price, hours and gaps. Dukascopy publishes spot XAUUSD history as plain files that can be downloaded directly, so it is the best free stand in for the broker feed.

It is still not the broker feed. Dukascopy and FundedGrowX quote different prices and spreads. Anything built on this data is approximate. Backtests must add the firm's own spread and slippage, and nothing here may be used to claim that a strategy passes the challenge.

I have not verified Dukascopy's terms of use for this kind of download. The repository is private, the raw cache and the database are not committed, and the only committed excerpt is 12 rows of one day. Check their terms before sharing anything derived from the data.

## Command

```bash
python3 -m xauusd.cli fetch-dukascopy --from 2026-11-02 --to 2026-12-06
python3 -m xauusd.cli stats
python3 -m xauusd.cli validate --symbol XAUUSD --source dukascopy --tf M1
```

Options: `--tfs M5,M15,H1,H4` (what to build from M1, D1 allowed), `--anchor-hours 0` (where H4 and D1 bars start after 00:00 UTC), `--no-ask` (skip the ASK files, spread stays unknown), `--pause 1.5` (seconds between requests), `--retries 5` and `--backoff 3` (attempts per file and the first wait, which doubles), `--max-days 120` (safety limit for one run), `--cache DIR` (raw files, default `data/raw/dukascopy`). Every retry is printed to stderr with its reason.

## What is stored

Source name `dukascopy`, symbol `XAUUSD`.

* M1: closed BID candles. The spread of a bar is the ASK close minus the BID close of the same minute, in price units. A minute missing from the ASK file has spread unknown, never a guess.
* M5, M15, H1, H4 (and D1 on request): resampled from M1 by this repository, so every timeframe agrees with the M1 data. A bar that is not fully inside the fetched range is skipped, so an edge of a fetch never stores a half built bar.
* Volume is stored as 0.0. The volume field in these files is quoted liquidity, not traded volume, and the volume indicators stay off for this source on purpose.

## File format (checked against a real file)

* One file per UTC day and side: `https://datafeed.dukascopy.com/datafeed/XAUUSD/YYYY/MM/DD/BID_candles_min_1.bi5` and the same with `ASK`. The month in the URL is zero based, so December is 11.
* LZMA compressed. Records are 24 bytes, big endian `>IIIIIf`: seconds since 00:00 UTC, open, close, low, high, volume. Prices are integers, price = value / 1000.
* The field order was confirmed on the 2026-12-04 file: 1440 records, no bar broke the high/low bracket, and the next bar's open sits at the previous bar's close for 1400 of 1439 pairs only with this order.
* On that day the US jobs report minute (13:30 UTC) shows open 3638.48, high 3692.595, low 3637.0, close 3690.01, which is a real $54 spike and a useful guard against a wrong scale.
* Closed minutes are padded with flat zero volume bars at the last price (22:00 to 23:59 UTC on that Friday). They are not market data and are dropped. A bar that has a range but zero volume is kept.
* A file that does not decode exactly (bad compression, partial record, time going backwards, a minute that is not on the grid, a broken high/low bracket, a zero price) raises an error. Nothing is stored from it and nothing is cached.

## Closed bars only

The bar still forming at the time of the fetch is never returned. The current UTC day is never written to the raw cache, because its file is still being written. The server has no file for today's full day until later, so a missing file for today is normal.

## Politeness and failure behaviour

* The server answers 503 with "No server is available to handle this request" in bursts, and has reset connections for a descriptive User-Agent. The adapter sends a plain `Mozilla/5.0`.
* It waits `--pause` seconds between network requests. On 429, 5xx, a dropped connection, an incomplete read or an HTML error page it waits 3, 6, 12, 24 seconds and retries, honouring a `Retry-After` header up to 120 seconds. After 5 attempts it stops with an error and says why.
* A 404 means the server has no file for that day. It is recorded as "no file", not as an error. Weekdays with no bars are listed in the summary so a holiday or a hole is visible.
* Any other refusal, such as 403, is an error at once and is not retried.
* Every finished past day is kept in the raw cache, and a day with no file is remembered too. Running the same command again resumes from the cache and does not ask the server again. Days already stored stay stored when a run stops.
* If a BID file exists but its ASK file is missing, the run stops with an error and does not store a bar with a made up spread. Use `--no-ask` to accept an unknown spread.
* A span above `--max-days` is refused with a time estimate, so a large backfill is a deliberate choice.

## Check against the terminal's own fills

Eight closed trades from the FundedGrowX History screen (terminal time is UTC+3, stated by the user) were compared with Dukascopy ticks. Closing a sell fills at the ask and closing a buy fills at the bid.

| Trade (terminal time) | Closed at | Dukascopy tick | Difference |
|---|---|---|---|
| sell 08:56:41 | 3755.72 | ask 3755.725 | +0.005 |
| sell 08:54:16 | 3755.39 | ask 3755.395 | +0.005 |
| sell 08:57:42 | 3756.21 | ask 3756.125 | -0.085 |
| sell 06:02:14 (two positions) | 3779.30 | ask 3779.100 | -0.200 |
| sell 06:02 (no seconds shown) | 3779.30 | ask reaches 3779.305 inside that minute | +0.005 |
| buy 14:50:29 (two positions) | 3764.97 | bid 3764.365 | -0.605 |

Reading of this: six of the eight rows (the three clean sells and the three 06:02 sells) match the Dukascopy ask within 0.2 or less, which also supports the UTC+3 alignment. The two buys at 14:50:29 differ by 0.6, and both closed at exactly the same price, which looks like a stop loss executed at its level and not a market fill. Eight trades are a small sample and the FundedGrowX price feed itself is still not observable, so this shows the feeds are close, not that they are the same.

Four more rows from the first screenshot were reported by the user as a terminal glitch and are excluded everywhere.

## Market hours seen in the real files

For 2026-11-02 to 2026-11-09 (US standard time): the last Friday bar is 21:59 UTC (17:00 New York), the daily break is 22:00 to 23:00 UTC Monday to Thursday, and the first Sunday bar is 23:00 UTC (18:00 New York). Saturday has a file that holds only filler. This differs from my earlier assumed spot clock, which opened on Sunday at 17:00 New York, so Dukascopy data is validated with its own `config/market_hours_dukascopy.json`. The assumed `config/market_hours.json` is unchanged because the FundedGrowX hours are still unknown.

## Still unknown, and why it matters

* Where the terminal's H4 and D1 candles open. Until the user checks this, H4 and D1 use the UTC grid (`--anchor-hours 0`) and the output says so.
* The FundedGrowX spread and any commission. The median spread printed by the fetch is Dukascopy's. One reading on the order ticket was 0.535, which is a single sample.
