"""Wave 3 money-model tests — the AI is authoritative on earnable-vs-valuation.

These pin the headline behaviour change end-to-end through the real analyzer + save layer,
fully offline (a FakeLLMClient returns a canned `money` block; no tokens, no network):

  * AI confirms an *earnable* reward  → green reward_* set, priced to USD/INR, reward_rank=2,
    category promoted to paid-bounty, and the realistic earning-potential columns written.
  * AI says *not earnable*            → any (free-text-seeded) reward is NULLed, a row we'd
    wrongly promoted to paid-bounty is reverted via source_category, and the observed
    valuation + earning-potential are still recorded. This is the "$100 that's really a sold
    price" fix — the exact demotivation the user called out.
  * `_coerce_money` drops unpriceable amounts and enforces the kind/model enums, so a garbage
    model reply can never surface a bogus green figure.

Mirrors test_analyze.py's seam-injection style (in-memory SQLite + OpenAICompatProvider over a
fake transport). Pricing an earnable amount needs FX rates, so the day's cache is pre-seeded to
keep the converter offline.
"""

from __future__ import annotations

import sqlite3
from json import dumps as _dumps

import pytest

from app import currency, db
from app.analyze import OpportunityAnalyzer, _coerce_money
from app.category import PAID_BOUNTY
from app.llm.openai_compat import ENDPOINTS, OpenAICompatProvider


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


# ── fakes + fixtures (mirroring test_analyze.py's provider seam) ───────────────────────

class FakeLLMClient:
    def __init__(self, reply):
        self._reply = reply
        self.calls = 0

    def post_json(self, url, *, json=None, headers=None):  # signature matches RateLimitedClient
        self.calls += 1
        return {"choices": [{"message": {"content": _dumps(self._reply)}}]}

    def close(self):
        pass


def _provider(client: FakeLLMClient) -> OpenAICompatProvider:
    return OpenAICompatProvider(ENDPOINTS["groq"], model="test-model", api_key="k", client=client)


def _reply(money: dict) -> dict:
    """A well-formed model reply carrying the given `money` judgment."""
    return {
        "is_opportunity": True,
        "what_to_build": "A tool that does X for a niche audience.",
        "problem": "People need X without writing glue code.",
        "target_user": "developers",
        "suggested_stack": ["python"],
        "implementation_approach": "Build the thing, ship it.",
        "key_features": ["a", "b"],
        "difficulty": "easy", "est_hours": 6, "domains": ["tools"],
        "ratings": {"demand": 4, "monetization": 3, "buildability": 5, "learning": 3,
                    "portfolio": 4, "reuse": 4, "complexity": 2, "confidence": 4},
        "money": money, "notes": "",
    }


def _add_item(conn, *, title="Thing", category="opensource", source_category=None,
              reward_amount=None, reward_currency=None, reward_usd=None, reward_rank=0) -> int:
    """Insert one open, unanalyzed item — including source_category, which test_analyze's
    `add()` helper doesn't expose but the category-revert path needs."""
    now = db.now_iso()
    cur = conn.execute(
        """INSERT INTO items
             (canonical_url, title, category, source_category, reward_amount, reward_currency,
              reward_usd, reward_rank, description, first_seen_at, last_seen_at,
              personal_status, listing_status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f"https://ex.com/{title}".replace(" ", "-"), title, category, source_category,
         reward_amount, reward_currency, reward_usd, reward_rank, "Need a tool for X.",
         now, now, "new", "open"),
    )
    conn.commit()
    return int(cur.lastrowid)


def _seed_fx(conn):
    """Pre-seed today's FX cache so the analyzer prices an earnable amount without a network call."""
    db.store_fx_rates(conn, currency._today(),
                      {"USD": (1.0, 83.0), "INR": (1 / 83.0, 1.0),
                       "EUR": (1.08, 90.0), "GBP": (1.27, 105.0)})
    conn.commit()


# ── _coerce_money: unpriceable dropped, enums enforced ─────────────────────────────────

def test_coerce_money_drops_unpriceable_and_enforces_enums():
    m = _coerce_money({
        "earnable": {"amount": 100, "currency": "XYZ", "kind": "bounty"},      # bad currency
        "valuation": {"amount": 5000, "currency": "USD", "kind": "nonsense"},  # bad kind
        "potential": {"low": 50, "high": 500, "model": "one_off"},             # no currency
        "note": "x",
    })
    # An amount we can't price to USD/INR is dropped whole — never a bogus green figure.
    assert m["earnable"]["amount"] is None and m["earnable"]["currency"] is None
    # A priceable valuation survives, but an unknown kind degrades to null (not a crash).
    assert m["valuation"]["amount"] == 5000.0 and m["valuation"]["kind"] is None
    # Potential is informational → currency defaults to USD when a bound is present.
    assert m["potential"]["currency"] == "USD" and m["potential"]["model"] == "one_off"


# ── analyzer end-to-end: earnable vs not-earnable ──────────────────────────────────────

def test_ai_confirmed_earnable_sets_green_reward_and_paid_bounty(conn):
    _seed_fx(conn)
    iid = _add_item(conn, category="opensource")  # no reward yet
    money = {"earnable": {"amount": 250, "currency": "USD", "kind": "bounty"},
             "valuation": {"amount": None, "currency": None, "kind": None},
             "potential": {"low": 200, "high": 1500, "currency": "USD", "model": "one_off"},
             "note": "Real, claimable bounty; solo-buildable."}

    with OpportunityAnalyzer(conn, _provider(FakeLLMClient(_reply(money)))) as an:
        stats = an.run(min_relevance=0)
    assert stats["analyzed"] == 1

    row = db.get_item(conn, iid)
    assert row["reward_amount"] == 250.0 and row["reward_currency"] == "USD"
    assert row["reward_usd"] == 250.0 and row["reward_inr"] == 20750.0  # priced from seeded FX
    assert row["reward_rank"] == 2 and row["category"] == PAID_BOUNTY
    assert row["est_earning_low"] == 200.0 and row["est_earning_high"] == 1500.0
    assert row["earning_currency"] == "USD" and row["earning_model"] == "one_off"


def test_ai_not_earnable_nulls_reward_reverts_category_and_keeps_valuation(conn):
    # A row a free-text "$100" wrongly promoted to paid-bounty; source was really a competition.
    iid = _add_item(conn, title="Sold tool", category=PAID_BOUNTY, source_category="competition",
                    reward_amount=100, reward_currency="USD", reward_usd=100, reward_rank=0)
    money = {"earnable": {"amount": None, "currency": None, "kind": None},
             "valuation": {"amount": 5000, "currency": "USD", "kind": "sold_for"},
             "potential": {"low": 100, "high": 800, "currency": "USD", "model": "productizable"},
             "note": "Already sold for ~$5k; you'd rebuild it, not collect this."}

    with OpportunityAnalyzer(conn, _provider(FakeLLMClient(_reply(money)))) as an:
        an.run(min_relevance=0)

    row = db.get_item(conn, iid)
    assert row["reward_amount"] is None and row["reward_usd"] is None and row["reward_rank"] == 0
    assert row["category"] == "competition"  # reverted from paid-bounty via source_category
    assert row["valuation_amount"] == 5000.0 and row["valuation_currency"] == "USD"
    assert row["est_earning_high"] == 800.0 and row["earning_model"] == "productizable"
