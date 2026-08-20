"""Phase 5 — Kaggle competition source tests.

Offline and deterministic: a fake client returns a canned `competitions/list` payload,
so nothing touches the network or a real DB. Proves the source maps competitions to
RawItems correctly and that the whole reward→currency→category chain fires — a cash
prize lands in `paid-bounty`, a Knowledge competition stays `competition`.
"""

from __future__ import annotations

import sqlite3

import pytest

from app import db, dedup
from app.category import PAID_BOUNTY
from app.sources.kaggle import KaggleSource

# A canned Kaggle competitions/list payload: one cash-prize, one Knowledge-only.
PAYLOAD = [
    {
        "ref": "titanic-cash",
        "url": "https://www.kaggle.com/competitions/titanic-cash",
        "title": "Predict survival (cash)",
        "description": "A featured competition.",
        "reward": "$25,000",
        "tags": [{"name": "tabular"}, {"name": "binary classification"}],
        "enabledDate": "2026-01-02T00:00:00Z",
    },
    {
        "ref": "digit-knowledge",
        "title": "Digit Recognizer",
        "description": "Learn CV basics.",
        "reward": "Knowledge",
        "tags": ["image"],
        "enabledDate": "2026-01-03T00:00:00Z",
        # no `url` → identity must be built from `ref`
    },
]


class FakeKaggleClient:
    """Returns the canned payload on page 1, then an empty page, counting calls."""

    def __init__(self, payload=PAYLOAD):
        self.payload = payload
        self.calls = 0

    def get_json(self, url, *, headers=None, params=None):
        self.calls += 1
        return self.payload if (params or {}).get("page", 1) == 1 else []

    def close(self):
        pass


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


def _source(client, **kw):
    return KaggleSource(client=client, username="u", key="k", **kw)


def test_maps_competitions_to_rawitems():
    items = list(_source(FakeKaggleClient()).fetch())
    assert [i.title for i in items] == ["Predict survival (cash)", "Digit Recognizer"]
    assert all(i.source_name == "kaggle" for i in items)
    assert all(i.default_category == "competition" for i in items)


def test_cash_prize_parses_and_ranks_above_github():
    cash = list(_source(FakeKaggleClient()).fetch())[0]
    assert cash.reward_amount == 25000.0
    assert cash.reward_currency == "USD"
    assert cash.reward_rank == 2                      # dedicated field > title-parse (1)
    assert cash.raw_reward_text == "$25,000"          # original string preserved (§7)


def test_knowledge_competition_has_no_reward():
    knowledge = list(_source(FakeKaggleClient()).fetch())[1]
    assert knowledge.reward_amount is None
    assert knowledge.reward_rank == 0


def test_identity_built_from_ref_when_url_absent():
    knowledge = list(_source(FakeKaggleClient()).fetch())[1]
    assert knowledge.canonical_url == "https://www.kaggle.com/competitions/digit-knowledge"
    assert knowledge.raw_tags == ["image"]            # string tags tolerated


def test_missing_credentials_skips_without_fetching():
    client = FakeKaggleClient()
    src = KaggleSource(client=client, username="", key="")  # blank creds
    assert list(src.fetch()) == []
    assert client.calls == 0                          # never hit the network


def test_ingested_cash_competition_is_paid_bounty(conn):
    """End-to-end through the store layer: a cash competition becomes paid-bounty (§9 rule 1)."""
    for item in _source(FakeKaggleClient()).fetch():
        dedup.ingest(conn, item)

    cats = dict(conn.execute("SELECT title, category FROM items").fetchall())
    assert cats["Predict survival (cash)"] == PAID_BOUNTY
    assert cats["Digit Recognizer"] == "competition"
