"""Shared pieces for the Phase 9 tests: the Phase 7 BUY story loaded into a temporary store, a news database whose calendar is
fresh and empty, and a replay context built the same way the command builds it."""
import os

from xauusd.backtest import scan as S
from xauusd.data import twelvedata
from xauusd.data.store import CandleStore
from xauusd.news.events import Coverage
from xauusd.news.store import NewsStore
from tests.signal_story import UTC, epoch
from tests.test_signal_engine import BY, END, M1

REQUIRED = ("FOMC", "NFP", "CPI", "PCE")


def news_sqlite(path, start=epoch(2026, 1, 1), end=epoch(2027, 6, 1)):
    """A news database that covers the four required classes with no events, fetched 'after' every replayed minute so it is fresh."""
    ns = NewsStore(path)
    ns.merge_source([], [Coverage("fed", cls, start, end, "inferred", "test calendar") for cls in REQUIRED], end)
    ns.close()


def seed(d, by=None):
    """market.sqlite and news.sqlite in directory d. Returns the market database path."""
    db = os.path.join(d, "market.sqlite")
    store = CandleStore(db)
    for tf, cs in (by or BY).items():
        store.upsert("XAUUSD", twelvedata.SOURCE, tf, cs)
    store.close()
    news_sqlite(os.path.join(d, "news.sqlite"))
    return db


def make_ctx(d, spread=0.40, by=None):
    return S.load_context(seed(d, by), "XAUUSD", twelvedata.SOURCE, spread, END + 3600, history=False)
