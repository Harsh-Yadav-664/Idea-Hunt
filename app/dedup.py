"""§8 Deduplication — the funnel every source flows through.

This is the load-bearing module of the whole tool: with N sources scraping
overlapping listings, its job is to guarantee one real listing = one `items` row,
while keeping a full audit trail of which sources reported it (`item_sources`).

The four steps of §8, in order:

  1. Identity   — construct/normalize a canonical URL (done in `canonical.py`).
  2. Exact match — same canonical URL as an existing item → it's the *same listing*.
                   Refresh it and record this source. Reward is only overwritten by a
                   more-reliable source (§8 step 2). This is a merge, not a new row.
  3. Fuzzy match — no exact hit, but a near-identical title in the same category →
                   insert a NEW item, but set `possible_duplicate_of` so a human can
                   judge. We never silently merge on a guess.
  4. Survival   — `personal_status` and `first_seen_at` are never touched by re-ingestion.
                   (Enforced in `db.merge_into_item`, not here.)

`ingest()` returns one of: "inserted" | "merged" | "updated" | "flagged", so the
pipeline can report honest per-run stats. Callers own the transaction (commit/rollback).
"""

from __future__ import annotations

import re
import sqlite3

from . import db
from .canonical import normalize_canonical_url
from .config import settings
from .models import RawItem

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(title: str) -> set[str]:
    """Lowercase alphanumeric token set — the unit of title comparison.

    Punctuation, case, and whitespace are noise for "are these the same issue?",
    so we reduce to a bag of word-ish tokens. Order is intentionally ignored:
    "Fix login bug" and "Login bug fix" should read as the same listing.
    """
    return set(_TOKEN_RE.findall(title.lower()))


def title_similarity(a: str, b: str) -> float:
    """Jaccard overlap of the two titles' token sets, in [0.0, 1.0].

    |A ∩ B| / |A ∪ B|. Chosen over edit distance because it's robust to reordering
    and to a source appending noise ("… [Bounty]", repo prefixes) — the shared
    vocabulary still dominates. Two empty titles are treated as *dissimilar* (0.0):
    absence of words is not evidence of sameness, and we'd rather miss a flag than
    link two contentless rows.
    """
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _best_fuzzy_match(
    conn: sqlite3.Connection, item: RawItem
) -> tuple[int, float] | None:
    """Highest-scoring same-category title at/above threshold, else None.

    Scoped to the item's category so we never link an "opensource" issue to a
    "paid-gig" listing that happens to share words — category is a hard partition
    for dedup (§8 step 3). Linear scan is fine at this scale; if the candidate set
    grows large this is the natural place to add blocking/indexing.
    """
    threshold = settings.fuzzy_title_threshold
    best: tuple[int, float] | None = None
    for cand in db.titles_in_category(conn, item.default_category):
        score = title_similarity(item.title, cand["title"])
        if score >= threshold and (best is None or score > best[1]):
            best = (cand["id"], score)
    return best


def ingest(conn: sqlite3.Connection, item: RawItem) -> str:
    """Run one RawItem through §8. Returns the outcome; caller commits.

    Outcomes:
      "inserted" — brand-new listing, first time seen.
      "merged"   — same listing as an existing item, reported by a *new* source
                   (a real cross-source dedup: +1 item_sources row, 0 new items).
      "updated"  — same listing, same source seen again (a re-scrape; item refreshed,
                   existing item_sources row's fetched_at bumped). This is idempotency.
      "flagged"  — inserted as a new item, but `possible_duplicate_of` points at a
                   near-identical sibling for human review.
    """
    now = db.now_iso()

    # Step 1: identity. Normalize whatever URL the source gave us. If a source can
    # construct the canonical form itself (e.g. from owner/repo/number), it should set
    # item.canonical_url; we normalize again here so identity is enforced in one place.
    canonical = normalize_canonical_url(item.canonical_url or item.source_url)

    # Step 2: exact match on identity → same listing.
    existing = db.find_item_by_canonical(conn, canonical)
    if existing is not None:
        db.merge_into_item(conn, existing, item, now)
        source_result = db.add_or_refresh_source(conn, existing["id"], item, now)
        # A new source row for an existing item is the cross-source merge we care about;
        # the same source again is just a refreshed re-scrape.
        return "merged" if source_result == "inserted" else "updated"

    # Step 3: no exact match — is there a near-identical title in the same category?
    match = _best_fuzzy_match(conn, item)
    dup_of = match[0] if match else None

    # Insert as a NEW item regardless (never silently merge a guess); flag if suspicious.
    new_id = db.insert_item(conn, item, canonical, now, possible_duplicate_of=dup_of)
    db.add_or_refresh_source(conn, new_id, item, now)
    return "flagged" if dup_of is not None else "inserted"
