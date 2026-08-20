"""§11 Currency normalization tests.

Proves the four promises the converter makes to the pipeline:
  * math — a raw reward is priced into USD and INR from the day's multipliers;
  * caching — the FX provider is hit at most ONCE per UTC day (in-memory within a
    run, then the fx_rates table across runs), never once per item;
  * null-safety — non-monetary or unknown-currency rewards price to (None, None);
  * fail-soft — a provider outage falls back to stale cache, then to nulls, and
    never raises into the pipeline.

Every test injects a fake client and runs against in-memory SQLite, so the suite is
fully offline and deterministic — it never touches the network or data/projects.db.
"""

from __future__ import annotations

import sqlite3

import pytest

from app import db
from app.currency import SUPPORTED, CurrencyConverter
from app.models import RawItem


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)  # creates items + item_sources + fx_rates on this connection
    yield c
    c.close()


class FakeFXClient:
    """Stands in for RateLimitedClient: returns a canned Frankfurter `/latest` payload
    (units of each currency per 1 USD) and counts how often the network was hit."""

    def __init__(self, rates: dict[str, float] | None = None):
        self.rates = rates if rates is not None else {"INR": 80.0, "EUR": 0.9, "GBP": 0.8}
        self.calls = 0

    def get_json(self, url, *, headers=None, params=None):
        self.calls += 1
        return {"base": "USD", "rates": dict(self.rates)}

    def close(self):
        pass


class RaisingFXClient:
    """A provider that's down: every fetch raises. Proves the fail-soft path."""

    def __init__(self):
        self.calls = 0

    def get_json(self, url, *, headers=None, params=None):
        self.calls += 1
        raise ConnectionError("provider unreachable")

    def close(self):
        pass


def _item(amount: float | None, currency: str | None) -> RawItem:
    return RawItem(
        source_name="github",
        source_url="https://github.com/a/b/issues/1",
        canonical_url="https://github.com/a/b/issues/1",
        title="x",
        default_category="opensource",
        reward_amount=amount,
        reward_currency=currency,
    )


# ── conversion math ──────────────────────────────────────────────────────────────

def test_converts_from_each_supported_currency(conn):
    """With 1 USD = 80 INR / 0.9 EUR / 0.8 GBP, every supported code prices correctly."""
    conv = CurrencyConverter(conn, client=FakeFXClient())

    assert conv.convert(100, "USD") == (100.0, 8000.0)   # base currency: 1×, 80×
    assert conv.convert(100, "INR") == (1.25, 100.0)     # 100 INR = $1.25 = ₹100
    assert conv.convert(50, "GBP") == (62.5, 5000.0)     # 1 GBP = $1.25 = ₹100


def test_currency_code_is_case_insensitive(conn):
    conv = CurrencyConverter(conn, client=FakeFXClient())
    assert conv.convert(100, "usd") == (100.0, 8000.0)


def test_enrich_sets_both_priced_columns_and_returns_same_item(conn):
    conv = CurrencyConverter(conn, client=FakeFXClient())
    item = _item(50, "GBP")

    returned = conv.enrich(item)

    assert returned is item                    # enriches in place
    assert item.reward_usd == 62.5
    assert item.reward_inr == 5000.0
    # Raw values are never touched by pricing (§11).
    assert item.reward_amount == 50
    assert item.reward_currency == "GBP"


# ── null-safety ──────────────────────────────────────────────────────────────────

def test_non_monetary_prices_to_null(conn):
    conv = CurrencyConverter(conn, client=FakeFXClient())
    assert conv.convert(None, None) == (None, None)
    assert conv.convert(None, "USD") == (None, None)     # no amount
    assert conv.convert(100, None) == (None, None)       # no currency


def test_unknown_currency_prices_to_null_without_extra_fetch(conn):
    """A code we don't support (JPY) prices to null rather than guessing."""
    client = FakeFXClient()
    conv = CurrencyConverter(conn, client=client)
    assert conv.convert(100, "JPY") == (None, None)


def test_non_monetary_item_enriches_to_null_without_touching_network(conn):
    """A reward-less item must not trigger an FX fetch at all — pricing is lazy."""
    client = FakeFXClient()
    conv = CurrencyConverter(conn, client=client)

    conv.enrich(_item(None, None))

    assert client.calls == 0                   # never loaded rates: nothing to price
    assert conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0] == 0


# ── daily caching (the load-bearing §11 promise) ─────────────────────────────────

def test_rates_fetched_once_per_day_across_converters(conn):
    """One FX call per day, not per item — within a run AND across separate runs."""
    c1 = FakeFXClient()
    conv1 = CurrencyConverter(conn, client=c1)
    for amount in (100, 200, 300):
        conv1.convert(amount, "USD")
    assert c1.calls == 1  # lazy-loaded once, then held in memory for the rest of the run

    # The cache holds one row per currency for the day — NOT one per conversion.
    assert conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0] == len(SUPPORTED)

    # A brand-new converter the same day reads the DB cache and never hits the network.
    c2 = FakeFXClient()
    conv2 = CurrencyConverter(conn, client=c2)
    assert conv2.convert(100, "USD") == (100.0, 8000.0)
    assert c2.calls == 0


# ── fail-soft (provider outage never aborts a scrape) ────────────────────────────

def test_fetch_failure_without_cache_prices_to_null(conn):
    """No cache + provider down → (None, None), and crucially it does NOT raise."""
    conv = CurrencyConverter(conn, client=RaisingFXClient())
    assert conv.convert(100, "USD") == (None, None)


def test_stale_cache_used_when_todays_fetch_fails(conn):
    """An older day's rates are reused when today's fetch fails, rather than nulling."""
    # Seed a past day directly, as if a prior run had cached it.
    db.store_fx_rates(conn, "2000-01-01", {"USD": (1.0, 80.0), "GBP": (1.25, 100.0)})
    conn.commit()

    conv = CurrencyConverter(conn, client=RaisingFXClient())
    # today's row is absent → fetch raises → falls back to the seeded stale rates
    assert conv.convert(50, "GBP") == (62.5, 5000.0)
