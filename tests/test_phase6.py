"""Phase 6 — triage (§12), listing lifecycle (§13), and the UI read query.

Exercises the db layer directly, where the logic lives (the FastAPI handlers in api.py
are thin pass-throughs). Offline, in-memory SQLite, deterministic.
"""

from __future__ import annotations

import sqlite3

import pytest

from app import db

OLD = "2000-01-01T00:00:00+00:00"
CUTOFF = "2020-01-01T00:00:00+00:00"
NEW = "2030-01-01T00:00:00+00:00"


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON;")
    db.init_schema(c)
    yield c
    c.close()


def add(conn, *, title, category="opensource", reward_currency=None, reward_usd=None,
        reward_inr=None, personal_status="new", listing_status="open",
        last_seen=NEW, sources=("github",), is_opportunity=1):
    canonical = "https://example.com/" + title.replace(" ", "-").lower()
    iid = conn.execute(
        """INSERT INTO items (canonical_url, title, category, reward_currency, reward_usd,
             reward_inr, first_seen_at, last_seen_at, personal_status, listing_status,
             is_opportunity)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (canonical, title, category, reward_currency, reward_usd, reward_inr,
         last_seen, last_seen, personal_status, listing_status, is_opportunity),
    ).lastrowid
    for s in sources:
        conn.execute(
            "INSERT INTO item_sources (item_id, source_name, source_url, fetched_at) VALUES (?,?,?,?)",
            (iid, s, canonical, last_seen),
        )
    return iid


# ── the UI read query (§14 step 5) ─────────────────────────────────────────────────

def test_default_view_hides_done_ignored_and_closed(conn):
    add(conn, title="fresh new")
    add(conn, title="already shipped", personal_status="done")
    add(conn, title="not interested", personal_status="ignored")
    add(conn, title="dead listing", listing_status="closed")
    assert [r["title"] for r in db.list_items(conn)] == ["fresh new"]
    assert len(db.list_items(conn, show_hidden=True)) == 4


def test_sorts_by_reward_usd_desc_nulls_last(conn):
    add(conn, title="small", reward_usd=100.0)
    add(conn, title="big", reward_usd=5000.0)
    add(conn, title="unpriced", reward_usd=None)
    # Wave 6 made "radar" (approved-first) the default sort, so name the reward sort under test.
    assert [r["title"] for r in db.list_items(conn, sort="reward")] == ["big", "small", "unpriced"]


def test_category_min_usd_and_currency_filters(conn):
    add(conn, title="cheap bounty", category="paid-bounty", reward_currency="USD", reward_usd=50.0)
    add(conn, title="rich bounty", category="paid-bounty", reward_currency="USD", reward_usd=900.0)
    add(conn, title="rupee gig", category="paid-bounty", reward_currency="INR", reward_usd=12.0)

    assert [r["title"] for r in db.list_items(conn, category="paid-bounty", sort="reward")] == \
        ["rich bounty", "cheap bounty", "rupee gig"]
    assert {r["title"] for r in db.list_items(conn, min_usd=100)} == {"rich bounty"}
    assert [r["title"] for r in db.list_items(conn, currency="usd", sort="reward")] == ["rich bounty", "cheap bounty"]


def test_category_counts_respect_hiding(conn):
    add(conn, title="open one", category="opensource")
    add(conn, title="bounty one", category="paid-bounty")
    add(conn, title="shipped", category="paid-bounty", personal_status="done")
    counts = db.category_counts(conn)
    assert counts["opensource"] == 1 and counts["paid-bounty"] == 1 and counts["all"] == 2
    assert db.category_counts(conn, show_hidden=True)["all"] == 3


# ── triage (§12) ────────────────────────────────────────────────────────────────────

def test_set_personal_status_updates_and_validates(conn):
    iid = add(conn, title="triage me")
    assert db.set_personal_status(conn, iid, "interested") is True
    assert conn.execute("SELECT personal_status FROM items WHERE id=?", (iid,)).fetchone()[0] == "interested"
    assert db.set_personal_status(conn, iid, "bogus") is False   # unknown status rejected
    assert db.set_personal_status(conn, 9999, "done") is False   # unknown id


# ── listing lifecycle (§13) ──────────────────────────────────────────────────────────

def test_close_stale_listings_scoped_to_completed_sources(conn):
    add(conn, title="stale github", last_seen=OLD, sources=("github",))
    add(conn, title="fresh github", last_seen=NEW, sources=("github",))
    add(conn, title="stale but multi", last_seen=OLD, sources=("github", "kaggle"))

    closed = db.close_stale_listings(conn, {"github"}, CUTOFF)
    assert closed == 1  # only the github-only stale one

    status = dict(conn.execute("SELECT title, listing_status FROM items").fetchall())
    assert status["stale github"] == "closed"
    assert status["fresh github"] == "open"
    assert status["stale but multi"] == "open"  # kaggle wasn't scraped → not eligible


def test_close_stale_is_noop_without_scraped_sources(conn):
    add(conn, title="stale", last_seen=OLD)
    assert db.close_stale_listings(conn, set(), CUTOFF) == 0
