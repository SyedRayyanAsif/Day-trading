# Phase 8: sizing, the risk engine and the challenge tracker

## What this phase is, and is not

It takes a Phase 7 proposal and answers two questions: may this trade even be considered, and what is the largest size that fits every limit. The answer is either BLOCKED, with every reason listed, or RISK CHECK PASSED with a size ceiling.

It does not approve anything and it never places an order. Approval is your own decision (Phase 10), after the backtest (Phase 9). A passing check says the trade fits the limits in `config/risk.json`, not that it is a good trade. The risk engine is deterministic code and fails closed: anything unknown, stale, missing or inconsistent blocks the trade.

Challenge mode stays LOCKED. Nine firm items are still unknown (reset time and timezone, loss basis, trading day, automation policy, prohibited strategies, maximum lot, consistency rule, Phase 2 balance), so the engine only runs in PRACTICE mode and says so on every verdict.

## Commands

```bash
python3 -m xauusd.cli account open --mode practice --balance 5000
python3 -m xauusd.cli account snapshot --balance 5000 --equity 5000
python3 -m xauusd.cli account snapshot --balance 5000 --equity 4991 \
    --position "id=1,idea=A,side=buy,lots=0.03,entry=4055.1,stop=4050.9,tp=4073.8"
python3 -m xauusd.cli account close --id 1 --idea A --side buy --lots 0.03 --entry 4055.1 --exit 4050.9 \
    --pnl -12.6 --opened 2026-12-08T10:02:00Z --closed 2026-12-08T10:20:00Z
python3 -m xauusd.cli account adjust --amount -0.9 --note "commission"
python3 -m xauusd.cli account show          # the state, the numbers, the room left
python3 -m xauusd.cli account verify        # has the log been edited?
python3 -m xauusd.cli challenge status
python3 -m xauusd.cli challenge confirm --to 2 --balance 5000 --confirmation "the firm's own words"
python3 -m xauusd.cli size --stop 8         # what each lot size risks on a stop 8 points from the worst fill
python3 -m xauusd.cli risk-check --spread 0.6   # the signal, then the risk verdict and the largest size
```

`risk-check` exits 0 only when the check passes. It has no option that skips or loosens a check, and a test fails if one is added. Every number lives in `config/risk.json`.

## The account numbers are yours

Nothing here reads the broker. You type in what the terminal shows (balance, equity, open positions with their stops) and every closed trade. The verdict shows how old your numbers are. After every closed trade or fee you must enter a new snapshot, because the numbers entered before it are out of date, and the engine says so instead of guessing.

The log is `state/account.jsonl` (ignored by git). Each line holds its time, its type, its data, the hash of the previous line and its own SHA-256. Editing, deleting, reordering or inserting a line breaks the chain and the whole log refuses to load. That catches accidents and careless edits. It does not stop someone who rewrites the file and every hash after the change, because there is no secret key, and a deleted last line leaves a valid shorter log. A log that fails to load is never repaired automatically, and every check that needs it fails closed.

A closed trade's profit is checked against its prices and size (the larger of $3 or 30 percent of what the prices imply), so a wrong sign or a lost digit is refused when you type it. Fees, swaps and deposits go in as adjustments. A snapshot balance must equal the starting balance plus the recorded results and adjustments to within $1.

## The checks (18, always all listed, in this order)

| # | Check | Passes when |
|---|---|---|
| 1 | account log intact | the log reads and its chain is unbroken |
| 2 | account state allows trading | the tracker is in PHASE_1 or PHASE_2. Not started, a pending pass, a breach or a funded account all block |
| 3 | phase rules known | target, daily limit, overall limit and trading days of the phase are in the challenge config |
| 4 | instrument specification usable | contract size, tick size, tick value, minimum lot and lot step are at least inferred and consistent (contract size x tick size = tick value) |
| 5 | challenge mode unlocked | practice mode, or every firm item known and every instrument field verified. Today every challenge account is LOCKED |
| 6 | proposal present and valid | a Phase 7 proposal with sane prices, the stop and target on the right sides, and a risk that is not smaller than the zone and stop imply |
| 7 | proposal not expired | now is at or before its expiry |
| 8 | news clear | the proposal's news state is exactly CLEAR |
| 9 | spread acceptable | measured (not assumed) and above 0 and at most 1.2 points |
| 10 | market open | the spot hours clock says open |
| 11 | account numbers fresh | entered at most 30 minutes ago and not in the future |
| 12 | account numbers agree with the log | no result or fee recorded after the snapshot, and the balance within $1 of the log |
| 13 | every open position has a stop | a stop is mandatory, a bare position blocks everything |
| 14 | open ideas below the limit | fewer than 1 open idea. Stacked tickets count as one idea, a position without an idea label counts as its own |
| 15 | no loss lockout | fewer than 3 losing ideas in a row, or the last one closed more than 24 hours ago |
| 16 | daily loss room | room is left today under the internal 2 percent stop and the firm's 5 percent limit less a margin, from every possible day start |
| 17 | overall loss room | room is left above the internal floor ($4,750) and the firm's static floor ($4,600) less a margin |
| 18 | size fits every limit | at least the minimum lot fits inside every limit |

When a check cannot be evaluated because an earlier one failed, it is listed as failed with "not checked" and the reason, never left out.

## Sizing

```
loss per lot = (stop distance + slippage allowance) / tick size x tick value per lot + commission per lot
lots         = the largest lot on the grid whose loss at the stop fits EVERY limit, rounded DOWN
```

The stop distance is measured from the worst fill (the far edge of the entry zone, spread paid), so it is the worst the trade can cost if the stop is hit as planned. The limits, each a ceiling on the loss at the stop or on the lots:

* per trade risk: 0.7 percent of the phase starting balance ($35), your choice of 2026-12-08
* the room left today under the internal daily stop (2 percent, $100), measured from every candidate day start
* the room left today under the firm's daily limit (5 percent, $250) less a 1 percent margin
* the room left above the internal overall floor (5 percent below the start) and the firm's static floor (8 percent below) less the margin
* a cap of 0.5 lots, and the terminal's maximum lot once it is known
* after a losing idea, no larger than that idea (no size increase after a loss)

The tightest limit decides and is named. If even the smallest lot (0.02) would lose more than a limit allows, the trade is rejected. It is never rounded up. Money is computed in decimals, losses are rounded up to the cent and limits down, so rounding only ever makes a trade look slightly worse.

Worked example (the Phase 7 test story): the stop is 4.7104 points from the worst fill, so a lot loses (4.7104 + 0.30) / 0.01 = $501.04. The budget of $35 allows 0.0698 lots, so the answer is 0.06 lots, which loses $30.07 at the stop. 0.07 lots would lose $35.08, which is over. (The tests pin their own reference settings of 0.5 percent, where the same trade is 0.04 lots and $20.05, so a later change of the shipped number does not break them. The shipped numbers have their own test.)

## How open risk and the daily limit are counted

* Open risk is counted as if every open stop is hit, with the slippage allowance. The worst case account value is the smaller of the equity you entered and the balance minus that open risk.
* The firm's reset time is unknown, so the loss today is measured from every candidate day start (00:00 UTC, 21:00 UTC which is Turkey midnight, 22:00 UTC which is the 17:00 New York rollover, 23:00 UTC which is the 18:00 New York open, and a rolling 24 hours). The worst case is the one that counts, and the verdict prints all five.
* All percentages are of the phase starting balance, which is the safe side once the account has grown.
* One idea at a time. After 3 losing ideas in a row there is no new trade for 24 hours from the last close (a rolling day, never shorter than a real one).
* No martingale, no grid, no widening or removing a stop, and no size increase after a loss.

## The challenge tracker

States: NOT_STARTED, PHASE_1, PHASE_1_PASSED_PENDING_CONFIRMATION, PHASE_2, PHASE_2_PASSED_PENDING_CONFIRMATION, FUNDED, BREACHED.

* Reaching the target balance (8 percent in Phase 1, 5 percent in Phase 2) with at least 5 trading days moves the state to PASSED_PENDING_CONFIRMATION. It stays there, whatever happens next, and no new trade is proposed.
* The next phase starts only when you record the firm's own confirmation with its starting balance (`challenge confirm`). The Phase 1 balance is never reused. A confirmation from any other state is refused.
* Reaching the target with fewer trading days is flagged but is not a pass.
* BREACHED is certain only for the overall limit, which is static: a balance or entered equity at or below the starting balance minus 8 percent. The daily limit depends on the unknown reset time, so the risk engine handles it.
* A trading day is a UTC date. The count is the smaller of the dates trades were opened and the dates they were closed, so a pass is never declared early. The firm's own definition is unknown.
* Floating profit does not count towards a pass. The tracker only says "this looks passed, stop and wait". The firm's confirmation decides.
* A funded account is recorded but its limits are not known to this system, so nothing is proposed for it.

## Your usual lot size against the per trade risk

You said you usually trade 0.06 or 0.08 lots in total on the $5,000 account, and on 2026-12-08 you chose 0.7 percent ($35) per trade. That is set in `config/risk.json` (status stated, the only setting that is your own number). With slippage allowance 0.30 and the terminal's commission of $0.00:

| Stop from the worst fill | 0.5 percent ($25) | 0.7 percent ($35), now | 1.0 percent ($50) |
|---|---|---|---|
| 6.3 points | 0.03 lots (loses $19.80) | 0.05 lots (loses $33.00) | 0.07 lots (loses $46.20) |
| 8 points | 0.03 lots (loses $24.90) | 0.04 lots (loses $33.20) | 0.06 lots (loses $49.80) |
| 10 points | 0.02 lots (loses $20.60) | 0.03 lots (loses $30.90) | 0.04 lots (loses $41.20) |
| 12 points | 0.02 lots (loses $24.60) | 0.02 lots (loses $24.60) | 0.04 lots (loses $49.20) |
| 14.3 points | rejected (0.02 would lose $29.20) | 0.02 lots (loses $29.20) | 0.03 lots (loses $43.80) |

At 0.7 percent your usual 0.06 lots is allowed only on a stop of about 5.5 points or less, and 0.08 lots only on about 4.1 points or less. On an 8 point stop the ceiling is 0.04 lots, not 0.06. Two full losses use about $66 to $70 of the internal daily stop of $100, so the third trade of a bad day is sized down to what is left, and three losing ideas in a row lock new trades for 24 hours. The number is `risk_per_trade_pct` in `config/risk.json`, and a change shows in the settings fingerprint of every verdict. The Phase 9 backtest reports the result at 0.5, 0.7 and 1.0 percent so the choice can be read against numbers.

## What is assumed, and what is unknown

* Fifteen of the sixteen numbers in `config/risk.json` are assumed provisional limits. The per trade risk (0.7 percent) is your own choice.
* Unknown, and not invented: the spread of the terminal (you said it is normal, which is not a number), its minimum and maximum lot (the 0.02 minimum and 0.01 step are inferred from your trade history), the firm's reset time and timezone, the loss basis (balance or equity), what counts as a trading day, any automation or strategy restriction, a maximum lot, a consistency rule, and the Phase 2 starting balance. The commission is $0.00 per lot, read from the terminal's own trade detail (Commission: 0.00) on 2026-12-08 and from the profits of three trades, which equal the price move x lots x 100 within a cent. That is one closed trade read, so a change in fees or a different product is not excluded, and swaps are not known.
* The slippage allowance of 0.30 points is not measured on this terminal.
* Whether the firm counts floating loss in the daily limit is unknown, so the engine assumes the worse case (equity based) and keeps a 1 percent margin below the firm's limits.
* The firm's day start could be none of the five candidates. The margin covers some of that, not all.
* The account numbers are typed in by you. A wrong number gives a wrong verdict, which is why the log checks them against each other.

## Tests

`tests/test_risk_sizing.py`, `test_risk_ledger.py`, `test_risk_tracker.py`, `test_risk_engine.py`, `test_risk_config.py`, `test_risk_cli.py`, `test_risk_boundaries.py` and `test_htf.py`. The whole suite is 605 tests and passes on Python 3.9 and 3.13. Every expected number was worked out by hand, including the cent rounding. They include table driven fail closed cases (one change at a time, all 18 checks listed every time), tamper tests on the log (edited number, deleted, swapped and inserted lines, a half written line, a recomputed hash), every phase transition and every refused one, and a deterministic sweep showing that a passing size never exceeds any limit it printed.

Mutation check: I made 699 deliberate changes to the Phase 8 code (every comparison, arithmetic and boolean operator, every `not`, every number and true or false constant, in the sizing, the log, the tracker, the risk engine, the settings loaders and the market open bar builder) and ran the tests against each. The first run missed 152. I read every one of them. The real gaps were these: a room of exactly $0.00 must block while $0.50 must not (checked for all four rooms, with the firm's rooms isolated from the internal ones), break even and a small win end a losing streak, the lockout text at the second it ends, a proposal dated exactly 60 seconds ahead, a stop or target exactly on the edge of the entry zone, a zero minimum lot, a zero or infinite contract size, open risk and the balance before a time (the sign of every term and the boundary second), the cent rounding of every room, the twelve item limit of the LOCKED message, every size and range limit in the account log (accepted at the limit, refused one step beyond), a missing trade id, equal timestamps, the exact byte format of a log line, the profit tolerance to the cent, a fresh account's flags, a breach that keeps its first reason, a target flag that clears when the balance falls back, and the range of every number in `config/risk.json`. They are now tests (`tests/test_risk_boundaries.py`). A second run of 697 missed 33, of which 3 were real gaps (the days short flag after a pass, the time quoted when an older entry is refused, the text of an unlocked challenge). They are tests too and were each re-checked and are caught. The 30 that remain are equivalent and I left them: float epsilons around a boundary (`1e-9`, and the `0.011` tolerance on the proposal risk), rounding to 8 decimals that only removes float noise, a rounding of two numbers that are already in cents, the stale snapshot wording where an age under one minute can never be stale, a guard that the floored size already satisfies, a `sort_keys` flag on a dictionary whose order never changes, `allow_nan=False` where the data was already cleaned, a handler for errors that the cleaning step makes unreachable, a first entry stamped at the epoch second 0, a test for 24 hours when hours are already unique, and a flag that is only read when the account is active. Mutation checking shows that the tests notice a changed line. It does not show that the rules are the firm's rules: those items are unknown and listed above.
