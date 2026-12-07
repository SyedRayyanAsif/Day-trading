# Day-trading: XAUUSD assistant

A planned, test driven XAUUSD analysis and risk assistant for a FundedGrowX 2-step $5,000 evaluation.

* It proposes trades. It never places orders. All orders are entered by hand in the broker terminal after you approve a proposal.
* Default decision is NO TRADE.
* The risk engine is deterministic code and fails closed when a rule is unknown.

Current status: Phase 3 (architecture plan) written, no code yet. See `docs/PHASE3_ARCHITECTURE.md`.

`vendor/day-trader-skill/` is an untouched copy of the original MIT licensed US stock skill pack, kept for reference and reuse of patterns.

Not financial advice. Trading carries a risk of loss, and a backtest does not guarantee future results.
