# Phase 5 rule sheet: how each pattern is defined

Every rule is a number you can see and change in `config/analysis.json`. The values are working hypotheses, not tuned values. Each event carries `known_idx`, the closed bar at which it became known. Nothing is reported earlier.

| Pattern | Exact rule | Known at | Invalidation |
| --- | --- | --- | --- |
| Swing high | High strictly above the 3 bars before it and at least as high as the 3 bars after it | 3 bars later | n/a |
| Swing low | Mirror of the swing high | 3 bars later | n/a |
| BOS | A bar closes beyond the most recent confirmed, unbroken swing in the direction of the current trend (the first break of all counts as a BOS) | That bar's close | A close back through the level |
| CHOCH | A bar closes beyond the most recent confirmed, unbroken swing against the current trend. The trend flips | That bar's close | A close back through the level |
| Displacement | Range at least 1.5 times the previous bar's ATR and body at least 60 percent of the range | That bar | n/a |
| Fair Value Gap | Bar 3 low above bar 1 high (bullish), or bar 3 high below bar 1 low (bearish), and the gap at least 0.1 ATR | Close of bar 3 | A close beyond the far edge of the gap |
| Order block | The last opposite colour candle before a displacement that sits inside a BOS or CHOCH (displacement within 10 bars before the break). Body and wick levels both recorded | The breaking bar | A close beyond the far side of the body |
| Supply or demand zone | The run of up to 5 small range candles (range at most 0.6 ATR) directly before a displacement | The displacement bar | A close beyond the far edge |
| Equal highs or lows | Two swings of the same kind within 0.15 ATR, with nothing between them poking out beyond that tolerance | The later swing's confirmation | Acceptance beyond the level |
| Previous day high or low | High or low of each completed trading day | First bar of the next day | n/a |
| Session range | High or low of a finished block of bars inside a named session (Tokyo by default) | First bar after the session | n/a |
| Liquidity sweep | A bar trades through a known level and a close comes back inside within 3 bars (the same bar counts). Trading through without coming back is acceptance and uses the level up | The reclaiming close | A close beyond the sweep extreme |
| Premium or discount | Where the last close sits between the latest confirmed swing high and swing low. Above 50 percent is premium, below is discount | The later of the two swings | n/a |
| Divergence | Two consecutive same type swings 5 to 60 bars apart with price making a new extreme and RSI not confirming by at least 1 point | Second swing's confirmation | A close beyond the second swing |

Zone behaviour (touched, filled, invalidated, fill fraction) is computed on demand from the candles you pass, with an optional `as_of_idx`, so it cannot see later bars.

## Not implemented

* Inducement. No objective rule has been agreed that can be tested without discretion, so it is excluded from any score.

## Known limits

* Zones have no age or distance ranking yet. Old zones that were never filled still count as open. Phase 7 will rank them by distance and age.
* Tick volume on spot gold is a rough activity proxy, not real volume.
* H4 and day boundaries default to 00:00 UTC. The broker's real boundaries are not known yet (`day_anchor_offset_s`).
* The multi timeframe gate uses the BOS and CHOCH trend. The swing label (HH/HL or LH/LL) can disagree, and it is shown as a note.

## Tests

`tests/test_analysis.py` covers each indicator against its definition and each detector on hand built candles. The no look ahead tests cut the data at several bars and also replace the future with random data, and require identical output for everything known by the cut. Planting a leak (swings known at their own bar, a gap known one bar early, a sweep known at the wick) makes those tests fail.
