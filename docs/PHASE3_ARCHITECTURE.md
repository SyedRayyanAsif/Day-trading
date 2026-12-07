# XAUUSD Assistant: Phase 3 Architecture and Implementation Plan

Status: proposal, awaiting approval. Nothing in this document is built yet.
Date: 2026-12-07.

## 1. Facts this design rests on

Verified:

* The FundedGrowX 2-step $5,000 challenge rules shown on the Buy Challenge page: Phase 1 target 8%, Phase 2 target 5%, daily loss limit 5%, maximum overall loss 8%, static drawdown, 5 minimum trading days per phase, news trading allowed, weekend holding allowed, unlimited trading period, 1:100 leverage, swap-free.
* The trading platform is the FundedGrowX website terminal, not MetaTrader 5. The MT5 Python integration therefore cannot be used and is removed from the design.
* This development environment is a Linux cloud container. It has no connection to any broker or terminal and can fetch only allowed hosts (currently the Yahoo chart hosts).
* Yahoo chart data works here for gold futures (GC=F), the dollar index (DX-Y.NYB) and the US 10 year yield (^TNX). It is futures data, not the broker's spot feed.
* The original day-trader-skill repository (MIT, 11 skills, 315 passing tests, standard library Python) is stock specific and long only. See section 4.

Not yet verified (the system must treat each as unknown and fail closed until filled in):

* Daily loss reset time and timezone.
* Whether daily and overall limits are measured on balance or on equity including floating loss.
* What counts as a trading day.
* Lot size limits, consistency rules, prohibited strategies.
* Whether the platform permits any automation, copy tools or VPS. The design assumes none: all orders are placed by hand.
* Which platform the website terminal runs on and what chart or history export it offers.
* The XAUUSD contract specification in that terminal (contract size, minimum lot, lot step, maximum lot, tick size, tick value, commission, typical spread).
* Phase 2 starting balance and target base.

## 2. Design principles

1. Analysis, risk, approval and execution are separate modules. Analysis can never call risk code to bypass it, and risk can never be overridden by analysis.
2. The risk engine is deterministic code with no language model in its path. It fails closed: any missing or unverified input means REJECT.
3. Default decision is NO TRADE. A signal must pass hard gates before it is scored, and must clear a score threshold after.
4. No look ahead. Every indicator and pattern is computed from bars that are closed at the decision time, and a test proves truncating future data does not change past output.
5. No invented numbers. Prices, calendar values and rules come from a named source or a user supplied file. A win probability appears only when it comes from tested history with a sample size and confidence interval, otherwise the field reads "not calibrated".
6. Manual execution. The system produces a trade proposal. A human places the order in the terminal. Claude chat is never an approval channel.
7. Standard library first, matching the original repository. Anything heavier needs your approval.
8. Everything is auditable: each proposal, approval, rejection, fill report and risk verdict is logged with its inputs.

## 3. System overview

```
 data sources                    analysis                      decision                        human
 -----------                    --------                      --------                        -----
 Yahoo (interim)   --\
 broker CSV export --- data layer --> candle store (SQLite) --> indicators
 calendar source   --/    |                                     structure (swings, BOS, CHOCH)
 DXY, yields, RSS  ------/                                      SMC (FVG, OB, liquidity, premium/discount)
                                                                multi timeframe context (H4, H1, M15, M5, M1)
                                                                        |
                              fundamentals (calendar, blackout, USD bias, headlines)
                                                                        |
                                                                signal engine (gates, then score)
                                                                        |
                                                                position sizing (terminal spec)
                                                                        |
                                                                risk engine + challenge tracker
                                                                        |
                                                                proposal (hashed, expiring)  ---> dashboard / CLI / Telegram
                                                                                                         |
                                                                                           human approves with a typed confirmation
                                                                                                         |
                                                                                           human places order in the terminal
                                                                                                         |
                                                                                           human reports the fill; system reconciles,
                                                                                           monitors against levels, journals the outcome
```

### 3.1 Data layer

* Adapters: Yahoo chart (interim), CSV importer for broker or terminal exports, calendar adapter, RSS adapter.
* Store: SQLite (standard library) with one table per timeframe. Timestamps in UTC. Session tags (Asia, London, New York, overlap) derived from UTC, never from the machine clock.
* Validation on every load: sorted, no duplicates, no zero or negative prices, gap report, outlier report.
* Futures roll: GC=F contract rolls create artificial gaps. The importer flags and, for backtests, can be told to stitch or skip them. Interim data is never used to claim backtest results.
* Gold market clock: Sunday open to Friday close, daily maintenance break, holiday list as a user maintained file. It must come from the broker's stated hours, which is an open item.

### 3.2 Analysis engine (rules are objective and parameterised)

All thresholds live in `config/analysis.json` and are tested for sensitivity, not tuned for best looking history.

* Indicators: EMA 20, 50, 200, RSI, MACD, ATR, momentum, realised volatility, tick volume ratio (with a reliability flag), regular divergence defined on confirmed swing points.
* Swings: fractal swing high or low confirmed after N bars each side. A swing is not known until N bars later, and the code respects that delay.
* Market structure: trend is up when the latest confirmed swing high and low are both higher than the previous pair, down for the mirror, otherwise range.
* BOS: a bar closes beyond the most recent confirmed swing in the direction of the trend.
* CHOCH: the first close beyond the most recent opposing swing, against the prior trend.
* Displacement: a bar or bar run with range above k times ATR and a body ratio above a threshold.
* Fair Value Gap: three bar gap where bar 1 high is below bar 3 low (bullish) or the mirror. Record the exact bounds, the creating bar, whether it was mitigated, and the fraction filled.
* Order block: the last opposite colour bar before a displacement that produces a BOS. Record body and wick bounds, and invalidation as a close through the far side.
* Liquidity: equal highs and lows within a tolerance expressed as a fraction of ATR, session highs and lows, previous day and week extremes. Sweep means price trades beyond the level and closes back inside within M bars.
* Premium and discount: relative to the active dealing range (last confirmed swing low to swing high). Above 50% is premium, below is discount.
* Inducement: implemented only as a minor swing taken out before the main sweep, and reported as a flag. If it cannot be defined without discretion it stays out of the score.
* Multi timeframe context: H4 gives bias and major structure, H1 gives intermediate structure and key levels, M15 finds the setup, M5 confirms the entry, M1 only refines the entry price inside a valid M5 confirmation. Lower timeframe signals that conflict with H4 and H1 bias are rejected by a hard gate, not outvoted by the score.

Every detection returns a structured object with exact price levels, timeframe, direction, confirmation condition, invalidation condition and the bar timestamps it used.

### 3.3 Fundamentals and news

* Calendar: events with UTC release time, currency, impact, forecast, previous, actual. The source is an open decision (section 9). Values are never filled in by the language model.
* Events covered: FOMC, NFP, CPI, PCE, unemployment, jobless claims, ISM, Fed speeches, auctions where available.
* Blackout: configurable window before and after high impact events (default proposal: 30 minutes before to 60 minutes after, and no new entries when a Fed decision or NFP is inside the holding window). During blackout the engine returns NO TRADE.
* USD and yield context: DXY and 10 year yield trend and momentum from the data layer, expressed as a bounded bias score and a conflict flag (for example gold rising while both DXY and yields rise).
* Headlines: RSS headlines with source and time, tagged (Fed, jobs, inflation, geopolitics, central bank buying, tariffs, war). Tagging is keyword based and logged. The language model may summarise and may explain possible gold impact, and that text is labelled interpretation, never data.
* Fundamentals can veto a trade or reduce its score. They cannot create an entry on their own.

### 3.4 Signal engine

Two stages.

1. Hard gates (any failure gives NO TRADE): data fresh, not in news blackout, spread within limit, H4 and H1 alignment with the trade direction (or an explicit counter trend mode that is off by default), a valid structural stop exists, reward to risk of at least 1:2 to the first structural target, trade fits the risk engine.
2. Score, 0 to 100, transparent per component: market structure, higher timeframe alignment, liquidity, FVG or order block quality, momentum, entry confirmation, fundamentals, volatility regime, spread, reward to risk. The initial weights are written as hypotheses in config, not facts, and are validated or discarded by the backtest.

Output is BUY, SELL or NO TRADE with the full field list from the specification: instrument, direction, current price, entry, stop, take profit, lots, monetary risk, reward to risk, higher timeframe direction, technical, fundamental, liquidity and momentum reasoning, news risk, expiry, invalidation conditions. The stop sits at the structural invalidation level. The target comes from the next opposing liquidity or structure level, so a 1:3 target is offered only when the level exists.

### 3.5 Position sizing

* Inputs come from `config/instrument.json`, filled from the terminal's XAUUSD specification: contract size, tick size, tick value, minimum lot, lot step, maximum lot, commission per lot, account currency.
* Formula: risk in account currency divided by (stop distance in ticks times tick value per lot, plus commission and expected spread cost), rounded down to the lot step.
* If the minimum lot already risks more than the allowed amount, the trade is rejected. It is never rounded up.
* Nothing about gold pip values or contract size is hardcoded.

### 3.6 Risk engine and challenge tracker

Deterministic, fully tested with table driven cases.

Challenge configuration (`config/challenge_fundedgrowx.json`) holds the verified rules per phase: starting balance, profit target, daily limit, overall limit, static or trailing, balance or equity basis, reset time and timezone, minimum trading days. A null in any required field puts the engine in LOCKED state.

Provisional internal limits, all configurable, all deliberately inside the firm limits:

* Risk per trade: 0.5% ($25), marked provisional.
* Internal daily stop: 2% ($100) against the firm's 5% ($250).
* Internal overall stop: 5% ($250 of loss) against the firm's 8% ($400, floor $4,600).
* Maximum simultaneous positions: 1 at first.
* Maximum consecutive losses before lockout for the day: 3.
* Maximum spread, maximum slippage, session restrictions, news blackout.

Rules the engine enforces: open risk is counted as if every stop is hit, equity based worst case is assumed until the firm's basis is confirmed, no size increase after a loss, no martingale, no grid, no stop removal or widening, no trade that violates any limit, and a stop is mandatory.

Because there is no API to the terminal, account state (balance, equity, open positions) comes from numbers you enter or from a history export. The engine therefore keeps a safety margin and shows "last updated" on every figure. A stale account snapshot blocks new proposals.

Challenge tracker states: PHASE_1, PHASE_1_PASSED_PENDING_CONFIRMATION, PHASE_2, PHASE_2_PASSED_PENDING_CONFIRMATION, FUNDED. Passing a phase never starts the next one automatically. The next phase starts only after you record the firm's confirmation, with its own starting balance.

### 3.7 Backtesting

* Event driven replay on the finest available data (M1 preferred), with bid and ask built from the recorded spread, commission, a slippage model, and an execution delay of a configurable number of bars.
* If a bar touches both stop and target, the stop is assumed hit first unless a finer timeframe resolves it.
* News filter uses the historical calendar. Without historical calendar data the backtest says so and reports results with and without the filter as not comparable.
* Chronological split: development, validation, then a final untouched test period used once. Walk forward evaluation. A strict limit on how many parameters are tuned.
* Reports: win rate, profit factor, expectancy in R, average win and loss, maximum drawdown, longest losing streak, results by session, by trend or range regime, by volatility regime, by weekday, with sample sizes and confidence intervals.
* Challenge simulation: a Monte Carlo that replays the out of sample trade results against the firm's limits to estimate the chance of reaching the target before breaching a limit. It is labelled an estimate that assumes the future resembles the sample.
* Data need: broker quality M1 to M5 history. Yahoo cannot supply this (its intraday history is short), so a CSV export from your terminal or another source is required before any serious result.
* The tests include a look ahead test and a data shuffle test. A strategy that scores well on shuffled data is flagged as broken.
* The system will say clearly if the method shows no edge. That is an acceptable outcome of this phase.

### 3.8 Manual approval and execution protocol

1. The engine writes a proposal file: id, timestamp, direction, entry zone, stop, target, lots, monetary risk, expiry, price tolerance, invalidation conditions, risk verdict, and a hash of all of it.
2. The proposal is shown on the dashboard and CLI, and optionally sent to Telegram as a notification only.
3. Approval is given only at the local CLI or dashboard by typing a confirmation that repeats the direction, lots, stop and target. A timeout, silence or a chat message is never approval.
4. Before the order ticket is released, the system rechecks the latest price against the proposal tolerance and the risk engine against the latest account snapshot, and recalculates lots and risk. If the market moved beyond tolerance or anything changed, the approval is void and a new proposal is required.
5. The released ticket lists exactly what to type into the terminal. The system cannot see the broker's live price, so you confirm the terminal price is inside the stated zone before placing.
6. You place the order and report the fill (entry, lots, stop, target, time). The system reconciles it against the approved ticket and flags any difference, such as a missing stop.
7. Monitoring compares price to the plan and alerts at the stop, the target, the invalidation level, a drawdown warning, or a news blackout approaching.
8. On close, you report the exit and the journal records the result in R and in dollars.

### 3.9 Dashboard and notifications

* Local only (bound to 127.0.0.1), standard library HTTP server and a single page of HTML and JavaScript. Runs on your Mac. It never accepts orders because there is nothing to send them to.
* Panels: account balance and equity (last updated), phase and progress to target, remaining target, daily profit and loss, overall drawdown, remaining daily and overall allowance, gold price, multi timeframe direction, spread estimate, open positions, current proposal and score breakdown, news and next events, trade history, system health and data freshness.
* Telegram: optional, notifications only (new proposal, approval needed, reconcile mismatch, stop or target reached, drawdown warning, lockout, data feed failure). The bot token is supplied through the secure credential form, never in chat. Telegram cannot approve anything.

## 4. Reuse from the original repository

The original is preserved untouched under `vendor/day-trader-skill/` with its licence. New code lives outside it.

| Original skill | Decision | What is kept |
| --- | --- | --- |
| trader-scanner | Not used | Nothing. One symbol only. |
| trader-news | Rebuilt | The "only new since last check", tagging and de-duplication pattern. |
| trader-entry | Replaced | The rule that only closed bars count. |
| trader-exit | Replaced | R arithmetic, refusal to loosen a stop, refusal of stops too tight for the spread. |
| trader-timemachine | Pattern only | Seeded reproducible simulation. The new backtester is separate and out of sample. |
| trader-budget | Rebuilt | "The stop decides the size", say which limit decided, refuse instead of shrinking the stop. |
| trader-risk | Architecture reused | Pure checks, fingerprinted verdicts, exits never blocked. Drawdown and challenge logic are new. |
| trader-broker | Replaced | Strict yes parsing idea, but approval moves to a local confirmation step and execution is manual. |
| trader-alerts | Partly reused | Alert rules and ring once logic, with a new gold clock and new price source. |
| trader-analyst, trader-pelosi | Not used | Nothing. |

Original design weakness to avoid: the original risk gate is procedural (a skill instruction), and nothing in code stops the final broker call. Here, the order ticket is produced by code only after a valid approval record exists, and manual placement is the only execution path.

## 5. Repository layout

```
vendor/day-trader-skill/      untouched original
xauusd/
  data/                       adapters, store, validation, market clock
  indicators/
  structure/                  swings, BOS, CHOCH, regime
  smc/                        fvg, order_block, liquidity, displacement, premium_discount
  mtf/                        multi timeframe context
  fundamentals/               calendar, blackout, usd_context, headlines
  signals/                    gates, scoring, proposal
  sizing/
  risk/                       engine, limits
  challenge/                  phase state machine, tracker
  backtest/                   engine, costs, reports, challenge_sim
  approval/                   proposal hash, confirmation, ticket, reconcile
  journal/
  dashboard/                  server, static page
  notify/                     telegram
  cli.py
config/                       instrument.json, challenge_fundedgrowx.json, risk.json, analysis.json, news.json
data/                         raw and processed candles (git ignored if large)
state/                        account snapshot, proposals, approvals, journal
skills/                       thin Claude skills that call the CLI (analyst, news, risk, journal)
tests/                        unit tests, fixtures, look ahead and shuffle tests
docs/
```

## 6. Technical decisions

* Language: Python, standard library core, targeting Python 3.9 or newer. Your Mac needs a recent Python (confirm what you have; macOS Monterey does not ship a current one).
* Storage: SQLite and JSON files.
* Time: all stored in UTC, displayed in your timezone (to be confirmed).
* Testing: `unittest`, runnable offline on fixtures, in the same style as the original repository.
* Claude's role: runs the CLI, reads the results, explains them, writes the narrative. Claude does not compute risk, does not hold approval, and does not decide limits.

## 7. Revised phase plan (MT5 removed)

| Phase | Scope | Exit check |
| --- | --- | --- |
| 4 | Data layer: adapters, SQLite store, validation, market clock, instrument and challenge configs | Tests pass, data loads from Yahoo and from a CSV export, gap report works |
| 5 | Indicators, structure and SMC detectors with exact levels | Look ahead test passes, each detector has labelled fixtures |
| 6 | Fundamentals and news: calendar, blackout, USD and yield context | Calendar source decided, blackout tests pass |
| 7 | Signal engine and scoring | Produces BUY, SELL or NO TRADE with all fields, NO TRADE dominates in unclear tests |
| 8 | Sizing, risk engine, challenge tracker | Table tests, fail closed tests, phase state tests |
| 9 | Backtester and reports | Needs broker quality history, shuffle and look ahead tests pass |
| 10 | Approval protocol, dashboard, Telegram notifications | Approval cannot be bypassed in tests, dashboard runs locally |
| 11 | Forward test: log proposals and outcomes without risking money | A minimum number of logged proposals reviewed |
| 12 | Full system validation | End to end run on recorded data |
| 13 | Decide on live challenge use | Only after eligibility and all rules are confirmed and forward test results are acceptable |

After each phase I will report what was built, the files changed, the tests run, failures and limitations, and wait for your approval.

## 8. Risks and honest limits

* The method may show no statistical edge. If so, the system will report that and will not dress it up.
* Free data is unofficial and can lag or change. It is a rough second source only.
* Gold futures data is not your broker's spot feed. Spreads, gaps and rolls differ.
* No API means account figures can go stale. The system blocks proposals on a stale snapshot.
* A manual process can still go wrong (wrong lots typed, stop forgotten). Reconciliation catches this after the fact, not before.
* News can move gold within seconds. A blackout reduces but does not remove that risk.
* A passed backtest does not guarantee future results.

## 9. Open decisions and inputs needed

1. Approve this architecture, or tell me what to change.
2. Terminal platform and what data or history export it offers. A screenshot of its chart toolbar or account menu helps.
3. XAUUSD specification screenshot from the terminal (contract size, minimum lot, step, tick value, commission, typical spread).
4. FundedGrowX rules or FAQ page (reset time, balance or equity basis, trading day definition, prohibited strategies, automation policy) and your account page.
5. Historical XAUUSD candles from the terminal or another source you trust (M1 to H4, with spread if available).
6. Economic calendar source. I will propose two or three candidates in Phase 6 and you choose, since each needs a network host allowed and possibly a key through the secure form.
7. Your timezone and your Mac's Python version.
8. Standard library only, or also allow numpy for faster backtests.
