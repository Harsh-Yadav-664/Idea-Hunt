"""§8 Deduplication engine tests — the load-bearing proof of Phase 2.

The build plan flags dedup as the riskiest phase and mandates two checks:
  (A) the same issue seen via two different sources collapses to ONE item with
      TWO item_sources rows, and
  (B) two unrelated issues do NOT merge.
Both are here (test_exact_… and test_unrelated_…), alongside the reward-preference,
idempotency, fuzzy-flag, and personal_status-survival guarantees that make the
merge safe to run repeatedly against live sources.

Every test runs against a fresh in-memory SQLite DB, so the suite is deterministic
and never touches data/projects.db.
"""

from __future__ import annotations

import sqlite3

import pytest

from app import db, dedup
from app.canonical import github_issue_url
from app.models import RawItem


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)  # creates items + item_sources on this connection
    yield c
    c.close()


def make_item(
    *,
    canonical: str,
    title: str,
    source_name: str = "github",
    source_url: str | None = None,
    category: str = "opensource",
    amount: float | None = None,
    currency: str | None = None,
    rank: int = 0,
) -> RawItem:
    return RawItem(
        source_name=source_name,
        source_url=source_url or canonical,
        canonical_url=canonical,
        title=title,
        default_category=category,
        reward_amount=amount,
        reward_currency=currency,
        reward_rank=rank,
    )


def _count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ── (A) the mandated cross-source merge ─────────────────────────────────────────

def test_exact_duplicate_across_sources_merges_to_one_item_two_sources(conn):
    """GitHub Search hit + a bounty aggregator entry for the SAME issue → 1 item, 2 sources.

    The aggregator's own URL is different, but it constructs the canonical GitHub URL
    from owner/repo/number — so both resolve to one identity and collapse into a single
    item with two provenance rows. This is the core promise of the dedup engine.
    """
    canonical = github_issue_url("acme", "widgets", 42)

    gh = make_item(
        canonical=canonical,
        title="Fix the flaky login integration test",
        source_name="github",
        source_url=canonical,
    )
    # Same issue, seen via a bounty aggregator: different source_url, same canonical.
    algora = make_item(
        canonical=canonical,
        title="Fix flaky login integration test [Bounty]",
        source_name="algora",
        source_url="https://algora.io/acme/bounties/42",
        amount=200,
        currency="USD",
        rank=2,
    )

    r1 = dedup.ingest(conn, gh)
    r2 = dedup.ingest(conn, algora)

    assert r1 == "inserted"
    assert r2 == "merged"                 # second source of an existing item, not a new item
    assert _count(conn, "items") == 1     # THE assertion: one real listing
    assert _count(conn, "item_sources") == 2  # THE assertion: both sources recorded

    srcs = {r["source_name"] for r in conn.execute("SELECT source_name FROM item_sources")}
    assert srcs == {"github", "algora"}


# ── (B) the mandated non-merge ──────────────────────────────────────────────────

def test_unrelated_items_do_not_merge(conn):
    a = make_item(
        canonical=github_issue_url("acme", "widgets", 1),
        title="Add dark mode toggle to the settings page",
    )
    b = make_item(
        canonical=github_issue_url("other", "project", 99),
        title="Migrate the billing service to PostgreSQL",
    )

    dedup.ingest(conn, a)
    dedup.ingest(conn, b)

    assert _count(conn, "items") == 2
    assert _count(conn, "item_sources") == 2
    # Neither should be flagged as a possible duplicate of the other.
    flagged = conn.execute(
        "SELECT COUNT(*) FROM items WHERE possible_duplicate_of IS NOT NULL"
    ).fetchone()[0]
    assert flagged == 0


# ── reward preference by source reliability (§8 step 2) ──────────────────────────

def test_structured_reward_overrides_parsed_on_merge(conn):
    """A higher-rank (structured) reward replaces a lower-rank (parsed) one."""
    canonical = github_issue_url("acme", "widgets", 7)
    parsed = make_item(canonical=canonical, title="Do the thing", amount=100, currency="USD", rank=1)
    structured = make_item(
        canonical=canonical, title="Do the thing", source_name="algora",
        source_url="https://algora.io/x", amount=200, currency="USD", rank=2,
    )

    dedup.ingest(conn, parsed)
    dedup.ingest(conn, structured)

    row = conn.execute("SELECT reward_amount, reward_rank FROM items").fetchone()
    assert row["reward_amount"] == 200
    assert row["reward_rank"] == 2


def test_lower_rank_reward_does_not_override(conn):
    """A structured reward seen first is NOT clobbered by a parsed one seen later."""
    canonical = github_issue_url("acme", "widgets", 8)
    structured = make_item(
        canonical=canonical, title="Do the thing", source_name="algora",
        source_url="https://algora.io/x", amount=200, currency="USD", rank=2,
    )
    parsed = make_item(canonical=canonical, title="Do the thing", amount=100, currency="USD", rank=1)

    dedup.ingest(conn, structured)
    dedup.ingest(conn, parsed)

    row = conn.execute("SELECT reward_amount, reward_rank FROM items").fetchone()
    assert row["reward_amount"] == 200
    assert row["reward_rank"] == 2


def test_equal_rank_reward_does_not_override(conn):
    """Two parsed observations: the first-stored value stands (no rank tie-break churn)."""
    canonical = github_issue_url("acme", "widgets", 9)
    first = make_item(canonical=canonical, title="Do the thing", amount=100, currency="USD", rank=1)
    second = make_item(canonical=canonical, title="Do the thing", amount=999, currency="USD", rank=1)

    dedup.ingest(conn, first)
    dedup.ingest(conn, second)

    assert conn.execute("SELECT reward_amount FROM items").fetchone()[0] == 100


# ── idempotency & personal_status survival (§8 step 4) ───────────────────────────

def test_reingesting_same_source_is_idempotent(conn):
    """Same item, same source, twice → 1 item, 1 source row, second call is 'updated'."""
    item = make_item(canonical=github_issue_url("acme", "widgets", 5), title="Repeatable")

    r1 = dedup.ingest(conn, item)
    first_seen = conn.execute("SELECT first_seen_at FROM items").fetchone()[0]
    r2 = dedup.ingest(conn, item)

    assert r1 == "inserted"
    assert r2 == "updated"                 # not "merged": same source, not a new one
    assert _count(conn, "items") == 1
    assert _count(conn, "item_sources") == 1
    # first_seen_at is immutable across re-ingestion.
    assert conn.execute("SELECT first_seen_at FROM items").fetchone()[0] == first_seen


def test_personal_status_survives_reingest(conn):
    """Whatever the user set on an item is never overwritten by a re-scrape (§8 step 4)."""
    item = make_item(canonical=github_issue_url("acme", "widgets", 6), title="Keep my status")
    dedup.ingest(conn, item)
    conn.execute("UPDATE items SET personal_status = 'interested'")

    dedup.ingest(conn, item)  # re-scrape

    assert conn.execute("SELECT personal_status FROM items").fetchone()[0] == "interested"


# ── fuzzy near-duplicate flagging (§8 step 3) ────────────────────────────────────

def test_near_identical_title_is_flagged_not_merged(conn):
    """Different URL, near-identical title, same category → NEW item, but flagged."""
    a = make_item(
        canonical=github_issue_url("acme", "widgets", 10),
        title="Fix the flaky login integration test",
    )
    b = make_item(
        canonical=github_issue_url("mirror", "repo", 3),
        title="Fix the flaky login integration test please",  # 6/7 tokens shared ≈ 0.857
    )

    dedup.ingest(conn, a)
    a_id = conn.execute("SELECT id FROM items").fetchone()[0]
    r2 = dedup.ingest(conn, b)

    assert r2 == "flagged"
    assert _count(conn, "items") == 2  # NOT merged — a guess only flags
    dup_of = conn.execute(
        "SELECT possible_duplicate_of FROM items WHERE id != ?", (a_id,)
    ).fetchone()[0]
    assert dup_of == a_id


def test_dissimilar_titles_not_flagged(conn):
    a = make_item(canonical=github_issue_url("a", "b", 1), title="Fix the flaky login integration test")
    b = make_item(canonical=github_issue_url("c", "d", 2), title="Add dark mode toggle to settings")

    dedup.ingest(conn, a)
    dedup.ingest(conn, b)

    assert conn.execute(
        "SELECT COUNT(*) FROM items WHERE possible_duplicate_of IS NOT NULL"
    ).fetchone()[0] == 0


def test_fuzzy_match_is_scoped_to_category(conn):
    """Near-identical titles in DIFFERENT categories must NOT be linked — category
    is a hard partition for dedup, so an opensource issue never flags a paid gig."""
    a = make_item(
        canonical=github_issue_url("a", "b", 1),
        title="Fix the flaky login integration test",
        category="opensource",
    )
    b = make_item(
        canonical=github_issue_url("c", "d", 2),
        title="Fix the flaky login integration test please",
        category="paid-gig",
    )

    dedup.ingest(conn, a)
    dedup.ingest(conn, b)

    assert conn.execute(
        "SELECT COUNT(*) FROM items WHERE possible_duplicate_of IS NOT NULL"
    ).fetchone()[0] == 0


def test_canonical_case_and_slash_differences_still_merge(conn):
    """Two GitHub URLs differing only by case / trailing slash are one listing."""
    a = make_item(canonical="https://github.com/Acme/Widgets/issues/42", title="X")
    b = make_item(canonical="https://github.com/acme/widgets/issues/42/", title="X")

    dedup.ingest(conn, a)
    r2 = dedup.ingest(conn, b)

    assert r2 == "merged"
    assert _count(conn, "items") == 1


# ── title_similarity unit behavior ───────────────────────────────────────────────

def test_title_similarity_bounds_and_reorder():
    assert dedup.title_similarity("fix login bug", "fix login bug") == 1.0
    assert dedup.title_similarity("fix login bug", "bug login fix") == 1.0  # order-insensitive
    assert dedup.title_similarity("alpha beta", "gamma delta") == 0.0
    assert dedup.title_similarity("", "anything") == 0.0                    # empty ⇒ dissimilar
    # Half overlap: {a,b,c} vs {a,b,d} → 2 shared / 4 union = 0.5
    assert dedup.title_similarity("a b c", "a b d") == 0.5
