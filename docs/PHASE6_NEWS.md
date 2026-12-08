# Phase 6: scheduled news, blackout and USD context

## What this phase is, and is not

It answers one question before any trade is proposed: is a scheduled US release close enough that the trade should not be taken, and can we even be sure of that? The answer is CLEAR, BLOCKED or UNKNOWN. UNKNOWN is treated exactly like BLOCKED, so a missing or stale calendar can only ever remove trades, never allow one.

It does not create trade signals, does not score headlines as bullish or bearish, and does not predict how gold will react. Everything it prints about a result is labelled "interpretation, not data".

## Sources, and what each one really gave

| Source | Used for | Result in this environment |
|---|---|---|
| Federal Reserve `json/calendar.json` | FOMC meetings and press conferences, minutes, Beige Book, speeches, testimony | Works. 892 events stored. Clock times carry no stated zone, so New York is inferred. The file only reached December 2026 when checked, and speeches appear only a few days ahead. |
| Federal Reserve FOMC page | FOMC meeting dates for 2027 | Works. Dates only. The 2:00 p.m. decision time is inferred from every 2026 entry, and the page itself says later dates are tentative. |
| BEA schedule pages | PCE (Personal Income and Outlays) and GDP | Works. 50 events stored. The year comes from the active tab label because the cells hold no year. Times carry no zone, New York inferred. |
| BLS schedule | Jobs report, CPI, PPI dates | Refused. BLS answers automated requests with 403 Access Denied under its bot policy. I did not try to work around that. Dates come from web search results that quote the schedule (see the hand entered file below), never from bls.gov itself. |
| FRED | Actual released figures | Not reachable from this environment (timeouts and empty replies). Nothing from FRED is used. |
| Yahoo Finance | Dollar index (hourly), 10 year yield (daily), headlines (RSS) | Works. Unofficial, same standing as the Phase 4 Yahoo data. |

No primary source publishes a consensus forecast. Forecasts only exist if you enter them.

## Commands

```bash
python3 -m xauusd.cli fetch-calendar               # Fed, BEA and the hand entered file
python3 -m xauusd.cli calendar --days 21           # upcoming releases in UTC, New York and terminal time
python3 -m xauusd.cli blackout --horizon-min 60    # CLEAR, BLOCKED or UNKNOWN; exit code 0 only when CLEAR
python3 -m xauusd.cli blackout --at 2026-12-09T18:30:00Z --horizon-min 60
python3 -m xauusd.cli set-values PCE 2026-12-23 --forecast 0.2 --previous 0.3 --actual 0.4
python3 -m xauusd.cli fetch-macro                  # dollar index, 10 year yield, gold hourly from Yahoo
python3 -m xauusd.cli usd-context --side buy
python3 -m xauusd.cli headlines --tagged-only
```

The news data lives in `data/news.sqlite`, next to the candle database and ignored by git. A time given without an offset is read as UTC.

## Blackout rules

Windows are in `config/news.json`. Every one of them is an assumption of mine, marked `assumed`, not something measured from price. Change any you disagree with.

| Class | Minutes before | Minutes after | Required |
|---|---|---|---|
| FOMC (decision, press conference) | 60 | 90 | yes |
| NFP | 30 | 90 | yes |
| CPI | 30 | 90 | yes |
| PCE | 30 | 60 | yes |
| FOMC minutes | 15 | 45 | no |
| PPI, GDP, retail sales | 15 | 45 | no |
| Weekly jobless claims | 10 | 30 | no |
| Beige Book | 10 | 30 | no |
| Fed speeches | 15 | 45 | no |

How the answer is built:

* A trade occupies the time from entry to entry plus the hold horizon. If that span touches any release window, the answer is BLOCKED. The edges count as inside: the window opens exactly `before` minutes ahead and closes exactly `after` minutes after.
* For every class the calendar must also be believed complete over the whole span the window could reach. Coverage comes from the sources: for example the Fed JSON covers FOMC up to the end of the last month it lists. Spans from different sources are joined, and only coverage fetched within `calendar_max_age_hours` (24) counts.
* A required class without fresh, sufficient coverage makes the answer UNKNOWN. An optional class only adds a warning.
* A release that has a date but no published time cannot be placed. For a required class that is UNKNOWN, for an optional one a warning.
* BLOCKED wins over UNKNOWN, and both reasons are listed.
* Clock times from the Fed and BEA are converted to UTC with the daylight saving rules of America/New_York. A local time that does not exist or happens twice on a changeover day is refused, not guessed.

### Current state, honestly

NFP and CPI are required classes and BLS blocks automated downloads, so their dates are entered by hand in `config/calendar_manual.json`. On 8 December 2026 I looked them up myself with web search (results that quote the BLS schedule, agreeing across several independent calendar and news sites) and entered:

| Release | Date and time | Where it stands |
|---|---|---|
| CPI (November data) | 10 December 2026, 08:30 New York | entered, status inferred |
| NFP (December data) | 8 January 2027, 08:30 New York | entered, status inferred |
| CPI (December data) | 13 January 2027, 08:30 New York | entered, status inferred |

Not read from bls.gov, so the status is `inferred`, not `verified`. February 2027 is left out on purpose because one site listed a different CPI day. With these entries the blackout answer is no longer permanently UNKNOWN: it is CLEAR when no release window touches the trade, and BLOCKED inside a window (the 9 December FOMC and the 10 December CPI included).

Hand entered dates go stale by themselves. Every coverage span carries `verified_on` (a date), and the span only counts for `manual_calendar_max_age_days` (7, assumed) after that date. Running `fetch-calendar` again does not renew it, because a refetch of the same file proves nothing about the dates being current. After seven days the required classes turn UNKNOWN (no trade) until someone checks the dates against https://www.bls.gov/schedule/news_release/ and updates `verified_on`. Fetched sources (the Fed and BEA) keep the 24 hour limit. A date that moves, for example in a government funding lapse, is only caught by that re check.

One CPI figure is also stored: forecast -0.1 percent and previous 0.4 percent for the 10 December release. They come from news previews, not a primary source, and the file says so. The actual figures for CPI on 10 December (13:30 UTC) and NFP on 8 January still have to be filled in after the release with `set-values`.

### Hand entered file

```json
{
  "coverage": [
    {"classes": ["NFP", "CPI"], "from": "2026-12-05", "to": "2027-01-31",
     "tz": "America/New_York", "verified_on": "2026-12-08", "status": "inferred",
     "source": "web search results quoting the BLS schedule; not read from bls.gov"}
  ],
  "events": [
    {"class": "NFP", "at": "2027-01-08T08:30", "tz": "America/New_York", "status": "inferred",
     "title": "Employment Situation, December 2026"}
  ],
  "values": [
    {"class": "NFP", "day": "2027-01-08", "forecast": 150, "previous": 120}
  ]
}
```

The loader is strict. Unknown keys, a missing zone, a missing or malformed `verified_on`, a `verified_on` in the future, an event outside every coverage span, an event of a class the coverage does not name, an empty source note, a repeated or missing local hour, and non numeric figures are all errors. A coverage span says "I checked this period and the list is complete", so only claim it when it is true.

## Interpretation

`set-values` stores a forecast, previous and actual figure for a release and prints a plain reading: above, below or in line with the forecast, and which way that usually pushes gold. The rule (a hotter US figure is usually bearish for gold, more jobless claims usually bullish) and the in line band per class are rules of thumb in `config/news.json`, all assumed. With no forecast entered the reading is "unknown" and the output says why. It never invents a consensus.

## USD context

`usd-context --side buy` compares the proposed side with the dollar index (24 hour change from hourly bars) and the 10 year yield (one day change in percentage points from daily bars, because Yahoo has almost no hourly bars for it). A move smaller than the flat threshold counts as flat.

Conflict levels: none, partial (one measure against and none for), mixed (one against, one for), strong (both against) and unknown. It also prints the measured hourly correlation of gold with the dollar index over the last 120 hours, and warns when the usual inverse link is not showing, because then a dollar move says little about gold.

Data that is too old is shown but not trusted: the dollar index after 30 hours, and a daily yield bar older than the last completed weekday. The state then becomes "unknown", never a guess.

Reading on 7 December 2026: dollar index 104.653, down 0.28% over 24 hours; 10 year yield 5.022% at the 4 December close, down 0.054 points; gold to dollar hourly correlation -0.33. For a buy the conflict is none, for a sell it is strong. This is context only.

## Headlines

`headlines` reads the Yahoo Finance RSS feed for GC=F and DX-Y.NYB and returns only items not seen in an earlier run. Tags (fed, jobs, inflation, usd_yields, geopolitics, politics, gold_demand) come from whole word matching against the title and summary. They are not sentiment, they miss things and they can hit by accident, so read the headline. A feed that carries a DOCTYPE or entity declaration is refused. All symbols are fetched before anything is marked as seen, so a failure cannot hide headlines you never saw.

## Tests

`tests/test_news.py` holds 80 offline tests (the full suite count is in the README).

* Parsers run against excerpts of the real Fed and BEA downloads, including the awkward rows: a blank month, an empty entry, a two day conference, a cross month meeting such as "Apr/May 30-1", a notation vote, and the rolling "upcoming" BEA page that must be refused. The only synthetic fixture is the RSS file, because I am not committing third party headlines.
* The blackout engine, interpretation, USD context, time conversion, the HTTP getter and the headline and event stores were mutation checked with 84 deliberate code changes. Every change that alters behaviour is caught. The first runs found real gaps, which are now tests (coverage edges to the second, correlation window and gaps, stale limit edges, retry waits, no retry on 403 and 404), and one misleading error message that is now fixed. One mutant is equivalent (an entity declaration without a DOCTYPE is not valid XML anyway).
* A harness mistake of mine is worth recording: my first mutation run reported everything as caught because the copy had dropped a package and every test failed on import. The harness now stops if it sees an import error.

## Limits and unknowns

* A calendar cannot block surprise events: unscheduled Fed comments, geopolitical shocks, and political posts. The headline list is for a human to read, not a rule.
* The windows are conservative guesses. Whether they match how gold actually moved around releases is for the Phase 9 backtest to measure, not something I know.
* Fed and BEA clock times are inferred to be New York time, and the 2027 FOMC times are inferred. A rescheduled meeting is only seen after the next `fetch-calendar`.
* NFP and CPI dates are hand entered and expire after 7 days unless re checked. PPI, retail sales and jobless claims have no source at all yet.
* No released actual figures are fetched, so the interpretation depends on figures you type in.
* Holiday and early close effects on the calendar are not modelled.
* The FundedGrowX terminal's own news or trading restrictions, if any, are still unknown. Check the firm's rules for a news trading ban before relying on any of this.
