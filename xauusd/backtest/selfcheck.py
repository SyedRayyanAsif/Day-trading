"""The look ahead check on real data: the decision at a minute must not change when every bar after it is deleted."""
from __future__ import annotations

import dataclasses
import random
from typing import Dict, List, Sequence

from . import scan as S


def signature(d) -> tuple:
    """Everything the engine decided, in a form two runs can be compared on."""
    if d is None:
        return None
    return (d.decision, tuple((g.name, g.ok, g.detail) for g in d.gates), tuple((c.label, c.state, c.reason) for c in d.candidates),
            tuple(d.notes), None if d.proposal is None else tuple(sorted((k, repr(v)) for k, v in d.proposal.items())))


def lookahead_check(ctx: S.Context, minutes: Sequence[int]) -> Dict[str, object]:
    """Compare the decision from the full history with the decision from history cut at the minute. Both must be identical."""
    same, diffs = 0, []
    with S.memoized_analysis():
        full = {m: signature(S.evaluate_at(ctx, m)) for m in minutes}
    for m in minutes:
        cut = dataclasses.replace(ctx, series=ctx.series.truncated(m, ctx.clock))
        with S.memoized_analysis():
            sig = signature(S.evaluate_at(cut, m))
        if sig == full[m]:
            same += 1
        else:
            diffs.append(m)
    return {"checked": len(minutes), "identical": same, "different_at": diffs}


def sample_minutes(ctx: S.Context, t0: int, t1: int, n: int, seed: int, extra: Sequence[int] = ()) -> List[int]:
    """n random open minutes of the period, plus `extra` minutes (the caller passes minutes that had a proposal, which are the
    ones where a look ahead would matter most)."""
    rng = random.Random(seed)
    pool = [m for m in range(t0, t1, 60) if ctx.clock.is_open(m)]
    picks = set(rng.sample(pool, min(len(pool), n)))
    picks.update(x for x in extra if t0 <= x < t1)
    return sorted(picks)
