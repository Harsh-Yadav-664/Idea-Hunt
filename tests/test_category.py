"""§9 Category classification tests.

Proves the reward-first override at two levels:
  * the pure decision (`resolve_category`) — any reward → `paid-bounty`, else the
    source default, for every default slug §9 defines;
  * the stored outcome through the real ingest path — a GitHub issue *with* a bounty
    lands in `paid-bounty` (not `opensource`), a plain help-wanted issue stays
    `opensource`, and a reward attached later upgrades a reward-less row to
    `paid-bounty` (rule 3) — one-way, never downgraded by a later reward-less sighting.

Runs against in-memory SQLite, fully offline and deterministic.
"""

from __future__ import annotations

import sqlite3

import pytest

from app import db, dedup
from app.category import PAID_BOUNTY, resolve_category
from app.models import RawItem

# The four source defaults §9 assigns (everything that isn't reward-first).
SOURCE_DEFAULTS = ("opensource", "competition", "company-job", "freelance-gig")


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


def make_item(
    *,
    canonical: str,
    title: str = "Fix the flaky retry logic",
    source_name: str = "github",
    source_url: str | None = None,
    default_category: str = "opensource",
    amount: float | None = None,
    currency: str | None = None,
    rank: int = 0,
) -> RawItem:
    return RawItem(
        source_name=source_name,
        source_url=source_url or canonical,
        canonical_url=canonical,
        title=title,
        default_category=default_category,
        reward_amount=amount,
        reward_currency=currency,
        reward_rank=rank,
    )


def _category(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT category FROM items").fetchone()[0]


# ── the pure decision (rules 1 & 2) ────────────────────────────────────────────────

def test_reward_forces_paid_bounty_regardless_of_source_default():
    """Rule 1: a confirmed reward wins over any source default."""
    for default in SOURCE_DEFAULTS:
        assert resolve_category(default, 250.0) == PAID_BOUNTY


def test_no_reward_keeps_source_default():
    """Rule 2: no reward → the source's own bucket, untouched."""
    for default in SOURCE_DEFAULTS:
        assert resolve_category(default, None) == default


# ── the stored outcome through the ingest path (build-plan acceptance checks) ───────

def test_github_issue_with_bounty_is_stored_as_paid_bounty(conn):
    """A help-wanted issue that carries a bounty must land in `paid-bounty`, not opensource."""
    outcome = dedup.ingest(conn, make_item(
        canonical="https://github.com/acme/widgets/issues/1",
        default_category="opensource", amount=200.0, currency="USD", rank=1,
    ))
    assert outcome == "inserted"
    assert _category(conn) == PAID_BOUNTY


def test_plain_help_wanted_without_bounty_stays_opensource(conn):
    """A plain help-wanted issue with no bounty stays in `opensource`."""
    dedup.ingest(conn, make_item(
        canonical="https://github.com/acme/widgets/issues/2",
        default_category="opensource",
    ))
    assert _category(conn) == "opensource"


def test_competition_default_survives_when_no_reward(conn):
    """A reward-less competition listing keeps its source default."""
    dedup.ingest(conn, make_item(
        canonical="https://kaggle.com/competitions/foo",
        source_name="kaggle", default_category="competition",
    ))
    assert _category(conn) == "competition"


# ── rule 3: reward attached later upgrades, and never downgrades ────────────────────

def test_later_reward_upgrades_reward_less_item_to_paid_bounty(conn):
    """Same listing seen first with no reward, then with one → upgraded to paid-bounty."""
    canonical = "https://github.com/acme/widgets/issues/3"
    first = dedup.ingest(conn, make_item(
        canonical=canonical, default_category="opensource",
    ))
    assert first == "inserted"
    assert _category(conn) == "opensource"

    # A second, more-structured source (rank 2) attaches a real bounty to the same URL.
    second = dedup.ingest(conn, make_item(
        canonical=canonical, source_name="algora",
        source_url="https://algora.io/bounties/xyz",
        default_category="opensource", amount=300.0, currency="USD", rank=2,
    ))
    assert second == "merged"
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1  # still one listing
    assert _category(conn) == PAID_BOUNTY


def test_paid_bounty_is_not_downgraded_by_later_reward_less_observation(conn):
    """Once paid-bounty, a later reward-less sighting of the same listing must not downgrade it."""
    canonical = "https://github.com/acme/widgets/issues/4"
    dedup.ingest(conn, make_item(
        canonical=canonical, default_category="opensource",
        amount=150.0, currency="USD", rank=1,
    ))
    assert _category(conn) == PAID_BOUNTY

    dedup.ingest(conn, make_item(
        canonical=canonical, source_name="reddit",
        source_url="https://reddit.com/r/forhire/comments/abc",
        default_category="freelance-gig",  # a reward-less sighting from another source
    ))
    assert _category(conn) == PAID_BOUNTY
