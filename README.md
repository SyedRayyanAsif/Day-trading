# Day-trading: XAUUSD assistant

A planned, test driven XAUUSD analysis and risk assistant for a FundedGrowX 2-step $5,000 evaluation.

* It proposes trades. It never places orders. All orders are entered by hand in the broker terminal after you approve a proposal.
* Default decision is NO TRADE.
* The risk engine is deterministic code and fails closed when a rule is unknown.

Current status: the market brief (`brief`, `docs/BRIEF.md`) reads trend, levels, dollar and NFP lean on top of the signal, nothing placed. Phase 10 (strategy research and paper mode, `docs/PHASE10_RESEARCH.md`: the current signal and three simple strategies on two years of M1 with costs, chosen on older data only; nothing was profitable, so no test was run on the newer data, and paper mode runs only as UNPROVEN) built on Phase 9 (the backtester: the real signal and risk engines replayed over past minutes with costs, a delay and one idea at a time, plus a challenge Monte Carlo and a shuffle test, `docs/PHASE9_BACKTEST.md`; on the data available no edge is shown and the sample is too small for a verdict) built on Phase 8 (position sizing from the stop, the 18 check risk engine and the challenge tracker, practice mode only, `docs/PHASE8_RISK.md`) built on Phase 7 (the signal engine: BUY, SELL or NO TRADE with every gate shown, proposals only and unsized, `docs/PHASE7_SIGNALS.md`) built on Phase 6 (scheduled news calendar, blackout check, USD context and headlines, `docs/PHASE6_NEWS.md`) and Phase 5 (indicators, structure and Smart Money detectors, `docs/PHASE5_RULES.md`), the Phase 4 data layer, the Phase 4b Dukascopy adapter (`docs/DATA_DUKASCOPY.md`) and the Phase 4c Twelve Data spot adapter (`docs/DATA_TWELVEDATA.md`). See `docs/PHASE3_ARCHITECTURE.md` for the plan.

```bash
python3 -m unittest discover -s tests -t .            # 924 offline tests
python3 -m xauusd.cli fetch-yahoo --symbol GC=F --tf M5 --range 5d
python3 -m xauusd.cli fetch-dukascopy --from 2026-11-02 --to 2026-12-06   # spot XAUUSD M1 bid/ask, then M5 to H4
python3 -m xauusd.cli fetch-twelvedata --base M1 --days 120 --build M5,M15,H1,H4,D1   # needs TWELVEDATA_API_KEY in the environment
python3 -m xauusd.cli import-csv FILE --source broker --tf M5 --tz UTC --point 0.01
python3 -m xauusd.cli validate --symbol GC=F --source yahoo --tf H1
python3 -m xauusd.cli stats
python3 -m xauusd.cli clock
python3 -m xauusd.cli config-check
python3 -m xauusd.cli analyze --tfs H4,H1,M15,M5       # structure and zones per timeframe
python3 -m xauusd.cli fetch-calendar                  # Fed and BEA release calendar, plus config/calendar_manual.json
python3 -m xauusd.cli calendar --days 21
python3 -m xauusd.cli blackout --horizon-min 60       # CLEAR, BLOCKED or UNKNOWN (UNKNOWN means no trade)
python3 -m xauusd.cli set-values PCE 2026-12-23 --forecast 0.2 --previous 0.3 --actual 0.4
python3 -m xauusd.cli fetch-macro && python3 -m xauusd.cli usd-context --side buy
python3 -m xauusd.cli headlines --tagged-only
python3 -m xauusd.cli signal --spread 0.6              # Phase 7: BUY, SELL or NO TRADE (proposal only, never sized or placed)
python3 -m xauusd.cli signal --at 2026-12-04T14:20:00Z --json
python3 -m xauusd.cli account open --mode practice --balance 5000   # Phase 8: the account numbers are typed in by you
python3 -m xauusd.cli account snapshot --balance 5000 --equity 5000
python3 -m xauusd.cli account show                    # state, numbers and the room left; also: account close, adjust, verify
python3 -m xauusd.cli challenge status                # NOT_STARTED to FUNDED; passing never starts the next phase by itself
python3 -m xauusd.cli size --stop 8                   # the largest lot size that fits every limit for a stop 8 points away
python3 -m xauusd.cli risk-check --spread 0.6         # the signal, then BLOCKED or RISK CHECK PASSED with a size ceiling (never an approval)
python3 -m xauusd.cli research select   # Phase 10: also research scan-signal and research test (once)
python3 -m xauusd.cli brief            # plain reading of gold now: M5, M15, H1 trend, levels, dollar, NFP and CPI, overall lean, signal (docs/BRIEF.md); also --every 15
python3 gold.py   # live BUY / SELL / NO TRADE with entry, SL, TP, lot (docs/GOLD.md); --once answers once
python3 -m xauusd.cli paper check --strategy range_breakout --tp 1.5 --hold 60 --refresh   # Phase 10 paper mode, also paper weekly
python3 -m xauusd.cli backtest --period dev --workers 4 --sensitivity --rescan-spreads 0.3,0.8   # Phase 9: also --period validation
python3 -m xauusd.cli backtest --period final         # ONCE, on frozen code and settings. A second run is refused
```

Standard library only, Python 3.9 or newer. Configuration values carry a status (unknown, assumed, inferred, stated, verified) and the code fails closed when a value is not trusted enough.

`vendor/day-trader-skill/` is an untouched copy of the original MIT licensed US stock skill pack, kept for reference and reuse of patterns.

Not financial advice. Trading carries a risk of loss, and a backtest does not guarantee future results.
