"""Recommendation engine — Phase 10 (§10).

The payoff of the whole pipeline: turn the scored, analyzed rows into a handful of ranked,
human-legible answers to "what should I build next?" — sliced by the lenses a solo builder
actually thinks in (quick wins, money, showcase strength, learning, a specific domain, …).

Pure and deterministic: every bucket is a filter + a sort over `db.analyzed_items`, no LLM.
An opportunity can appear in several buckets — that's intended; the buckets are viewpoints,
not a partition.

Scope notes:
  * "Best showcase project" replaces the old "Best portfolio" (adjustment #2) — showcase =
    technical demonstration strength, not portfolio management.
  * "Best value per hour" is an explicit value-per-effort bucket (adjustment #3).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from . import db

DEFAULT_PER_BUCKET = 5

# Domain groupings used by the domain-specific buckets. Matched against the union of an item's
# stored domains, its analysis domains, and its technologies.
_AI_DOMAINS = {"ai", "agents", "ml", "rag"}


@dataclass(frozen=True)
class Bucket:
    key: str
    title: str
    description: str
    predicate: Callable[[sqlite3.Row, dict], bool]
    # sort key: higher is better (results are sorted descending). Always tie-break on score.
    sort_key: Callable[[sqlite3.Row, dict], tuple]


# ── small readers over a row + its parsed analysis ────────────────────────────────────

def _score(row: sqlite3.Row) -> float:
    return row["opportunity_score"] or 0.0


def _hours(row: sqlite3.Row) -> float | None:
    h = row["est_hours"]
    return h if (h and h > 0) else None


def _rating(analysis: dict, key: str) -> int:
    try:
        return int((analysis.get("ratings") or {}).get(key, 0))
    except (TypeError, ValueError):
        return 0


def _tags(row: sqlite3.Row, analysis: dict) -> set[str]:
    """Union of stored domains, analysis domains, and technologies — the set the domain
    buckets match against, so an item tagged n8n by either the classifier or the LLM counts."""
    tags: set[str] = set()
    for raw in (row["domains"], row["technologies"]):
        try:
            tags.update(json.loads(raw) if raw else [])
        except (TypeError, ValueError):
            pass
    tags.update(analysis.get("domains") or [])
    return tags


def _age_days(row: sqlite3.Row, now: datetime) -> float | None:
    stamp = row["posted_date"] or row["last_seen_at"]
    if not stamp:
        return None
    try:
        dt = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (now - dt).total_seconds() / 86400.0)


# ── bucket definitions ────────────────────────────────────────────────────────────────
# Each is a viewpoint on the same scored set. Predicates keep a bucket honest (a "quick win"
# really is short); sort keys order within it. `_age_days` needs "now", injected at call time.

def _build_buckets(now: datetime) -> list[Bucket]:
    return [
        Bucket(
            "quick_win", "Best quick wins",
            "High-value projects you could realistically ship in under 5 hours.",
            lambda r, a: (_hours(r) or 999) <= 5,
            lambda r, a: (_score(r),),
        ),
        Bucket(
            "under_10h", "Best under 10 hours",
            "The strongest opportunities that still fit in a short build.",
            lambda r, a: (_hours(r) or 999) <= 10,
            lambda r, a: (_score(r),),
        ),
        Bucket(
            "per_hour", "Best value per hour",
            "Ranked purely by payoff per hour of effort — the leverage plays.",
            lambda r, a: _hours(r) is not None,
            lambda r, a: (round(_score(r) / (_hours(r) or 1), 3), _score(r)),
        ),
        Bucket(
            "monetization", "Best money-makers",
            "Opportunities with a real price attached or strong paid potential.",
            lambda r, a: (r["reward_usd"] or 0) > 0 or _rating(a, "monetization") >= 4,
            lambda r, a: (_rating(a, "monetization"), r["reward_usd"] or 0.0, _score(r)),
        ),
        Bucket(
            "showcase", "Best showcase projects",
            "Most impressive as a technical showcase — the ones worth demoing.",
            lambda r, a: _rating(a, "portfolio") >= 3,
            lambda r, a: (_rating(a, "portfolio"), _score(r)),
        ),
        Bucket(
            "learning", "Best for learning",
            "Highest skill-growth per project.",
            lambda r, a: _rating(a, "learning") >= 3,
            lambda r, a: (_rating(a, "learning"), _score(r)),
        ),
        Bucket(
            "reusable", "Best reusable building blocks",
            "Things you build once and reuse across future projects.",
            lambda r, a: _rating(a, "reuse") >= 3,
            lambda r, a: (_rating(a, "reuse"), _score(r)),
        ),
        Bucket(
            "ai_agents", "Best AI & agent projects",
            "Top opportunities in AI, ML, RAG, and agents.",
            lambda r, a: bool(_tags(r, a) & _AI_DOMAINS),
            lambda r, a: (_score(r),),
        ),
        Bucket(
            "n8n", "Best n8n & automation projects",
            "Top workflow-automation builds, n8n especially.",
            lambda r, a: bool(_tags(r, a) & {"n8n", "automation"}),
            lambda r, a: (_score(r),),
        ),
        Bucket(
            "cybersecurity", "Best cybersecurity projects",
            "Top security-focused builds.",
            lambda r, a: "cybersecurity" in _tags(r, a),
            lambda r, a: (_score(r),),
        ),
        Bucket(
            "this_week", "Freshest this week",
            "Strong opportunities seen in the last 7 days.",
            lambda r, a: (_age_days(r, now) or 999) <= 7,
            lambda r, a: (_score(r),),
        ),
    ]


def _card(row: sqlite3.Row, analysis: dict) -> dict:
    """Compact opportunity summary for a recommendation list (API + CLI share it)."""
    return {
        "id": row["id"],
        "title": row["title"],
        "url": row["canonical_url"],
        "problem": row["problem"] or analysis.get("what_to_build") or "",
        "opportunity_score": _score(row),
        "est_hours": row["est_hours"],
        "difficulty": row["difficulty"],
        "reward_usd": row["reward_usd"],
        "reward_amount": row["reward_amount"],
        "reward_currency": row["reward_currency"],
        "domains": sorted(_tags(row, analysis)),
    }


def recommendations(conn: sqlite3.Connection, *, per_bucket: int = DEFAULT_PER_BUCKET) -> list[dict]:
    """All non-empty recommendation buckets, each a dict {key, title, description, items[]}."""
    now = datetime.now(timezone.utc)
    parsed: list[tuple[sqlite3.Row, dict]] = []
    for row in db.analyzed_items(conn):
        try:
            analysis = json.loads(row["analysis_json"])
        except (TypeError, ValueError):
            analysis = {}
        if not isinstance(analysis, dict):
            analysis = {}
        # Skip completed "not a buildable opportunity" verdicts. They're analyzed and stored
        # (so they're never re-sent to the model), but a non-opportunity is by definition not
        # "what to build next" — keep it out of every bucket, not just ranked low.
        if analysis.get("is_opportunity") is False:
            continue
        parsed.append((row, analysis))

    out: list[dict] = []
    for bucket in _build_buckets(now):
        picks = [(r, a) for r, a in parsed if bucket.predicate(r, a)]
        picks.sort(key=lambda ra: bucket.sort_key(ra[0], ra[1]), reverse=True)
        items = [_card(r, a) for r, a in picks[:per_bucket]]
        if items:
            out.append({
                "key": bucket.key, "title": bucket.title,
                "description": bucket.description, "items": items,
            })
    return out


def run_recommend(*, per_bucket: int = DEFAULT_PER_BUCKET) -> list[dict]:
    """CLI entrypoint: print the recommendation buckets. Nudges toward `analyze` when the DB
    has no scored opportunities yet (the common first-run state before an API key is added)."""
    conn = db.connect()
    db.init_schema(conn)
    try:
        buckets = recommendations(conn, per_bucket=per_bucket)
    finally:
        conn.close()

    if not buckets:
        print("(no analyzed opportunities yet — run `python -m app.cli analyze` "
              "after setting LLM_PROVIDER + an API key)")
        return buckets

    for b in buckets:
        print(f"\n=== {b['title']} — {b['description']}")
        for it in b["items"]:
            hours = f"{it['est_hours']:g}h" if it["est_hours"] else "?h"
            reward = ""
            if it["reward_amount"]:
                reward = f"  {it['reward_currency'] or '?'} {it['reward_amount']:g}"
            print(f"  [{it['opportunity_score']:>5.1f}] {hours:>4} {it['difficulty'] or '?':<6} "
                  f"#{it['id']} {it['title'][:64]}{reward}")
            if it["problem"]:
                print(f"          → {it['problem'][:80]}")
    return buckets
