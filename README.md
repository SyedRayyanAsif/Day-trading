# Day-trading: XAUUSD assistant

A planned, test driven XAUUSD analysis and risk assistant for a FundedGrowX 2-step $5,000 evaluation.

* It proposes trades. It never places orders. All orders are entered by hand in the broker terminal after you approve a proposal.
* Default decision is NO TRADE.
* The risk engine is deterministic code and fails closed when a rule is unknown.

Current status: Phase 7 (the signal engine: BUY, SELL or NO TRADE with every gate shown, proposals only and unsized, `docs/PHASE7_SIGNALS.md`) built on Phase 6 (scheduled news calendar, blackout check, USD context and headlines, `docs/PHASE6_NEWS.md`) and Phase 5 (indicators, structure and Smart Money detectors, `docs/PHASE5_RULES.md`), the Phase 4 data layer, the Phase 4b Dukascopy adapter (`docs/DATA_DUKASCOPY.md`) and the Phase 4c Twelve Data spot adapter (`docs/DATA_TWELVEDATA.md`). See `docs/PHASE3_ARCHITECTURE.md` for the plan.

```bash
python3 -m unittest discover -s tests -t .            # 383 offline tests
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
```

Standard library only, Python 3.9 or newer. Configuration values carry a status (unknown, assumed, inferred, stated, verified) and the code fails closed when a value is not trusted enough.

`vendor/day-trader-skill/` is an untouched copy of the original MIT licensed US stock skill pack, kept for reference and reuse of patterns.

Not financial advice. Trading carries a risk of loss, and a backtest does not guarantee future results.
