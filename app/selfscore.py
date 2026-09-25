"""Deterministic "self score" (Wave 9): a 0-100 opportunity score for EVERY Ideas item, no LLM.

The AI score (`opportunity_score`) only exists for the items the free-tier LLM reached. Self score is
computed for all of them, so the ones the AI never saw still rank sensibly, and the two can be read side
by side (or blended, see db 'radar' sort). It rewards what the owner said matters: real money, DIRECT
work (you take the task, build it, submit it — few middle steps), AI/ML-first fit, a clear brief,
freshness, and little competition. Pure and unit-tested; `run_selfscore` writes it back for stored rows.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timezone

from . import db
from .config import settings

# How direct the path from "see task" to "get paid" is (max 20). Submit-and-get-paid tasks beat things
# that need bidding, interviewing, or pure competition; market-evidence rows (no task) score lowest.
_DIRECTNESS = {
    "superteam": 20, "algora": 19, "opire": 18, "github": 15,
    "freelancer": 14, "reddit": 12, "hackernews": 12, "upwork": 12,
    "devpost": 12, "kaggle": 12, "producthunt": 5,
}
_DEFAULT_DIRECTNESS = 8
_CORE_AI = {"ai", "ml", "rag", "agents"}
_ACTIONABLE = {"build_request", "paid", "paid_bounty", "competition"}

_BIDS_RE = re.compile(r"(\d+)\s+bids?\s+so\s+far", re.IGNORECASE)
_TRYING_RE = re.compile(r"(\d+)\s+people\s+already\s+trying", re.IGNORECASE)
_SUBS_RE = re.compile(r"(\d+)\s+submissions?\s+so\s+far", re.IGNORECASE)


def _loads(raw) -> list:
    try:
        v = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return v if isinstance(v, list) else []


def _age_days(row: dict, now: datetime) -> float | None:
    for key in ("posted_date", "first_seen_at"):
        s = (row.get(key) or "")[:10]
        if len(s) == 10:
            try:
                return max(0.0, (now - datetime.fromisoformat(s).replace(tzinfo=timezone.utc)).days)
            except ValueError:
                continue
    return None


def _money(row: dict) -> float:
    usd = row.get("reward_usd")
    if usd and usd > 0:
        return round(30 * min(1.0, math.log1p(usd / 25.0) / math.log1p(80.0)), 1)
    val = row.get("valuation_amount") or 0
    if val <= 0:
        return 0.0
    # Market value evidence (revenue, sale / asking price) scales like a reward but tops out lower:
    # it proves the idea earns, it isn't money on offer to you. $29 → ~3, $5k → ~11, $50k+ → 15.
    return round(min(15.0, 2.0 + 3.0 * math.log10(max(val, 1.0)) - 1.0), 1)


def _fit(domains: list[str]) -> float:
    ds = set(domains)
    if ds & _CORE_AI:
        return 20.0
    if ds & set(settings.focus_domains):
        return 16.0
    if ds and ds <= set(settings.demote_domains):
        return 2.0
    return 8.0 if ds else 0.0


def _competition(text: str) -> float:
    m = _BIDS_RE.search(text)
    if m:
        n = int(m.group(1))
        return 10.0 if n <= 3 else 8.0 if n <= 10 else 5.0 if n <= 20 else 3.0 if n <= 40 else 1.0
    m = _TRYING_RE.search(text)
    if m:
        n = int(m.group(1))
        return 10.0 if n == 0 else 7.0 if n <= 2 else 4.0 if n <= 5 else 2.0
    m = _SUBS_RE.search(text)
    if m:
        n = int(m.group(1))
        return 10.0 if n <= 5 else 7.0 if n <= 20 else 4.0
    return 6.0  # unknown competition: neutral


def compute(row: dict, sources: list[str], now: datetime | None = None) -> tuple[int, dict]:
    """(score 0-100, breakdown). `row` needs reward_usd, valuation_amount, domains, description, title,
    posted_date/first_seen_at; `sources` = source names that reported the item."""
    now = now or datetime.now(timezone.utc)
    text = f"{row.get('title') or ''} {row.get('description') or ''}"
    direct = max((_DIRECTNESS.get(s, _DEFAULT_DIRECTNESS) for s in sources), default=_DEFAULT_DIRECTNESS)
    kind = row.get("idea_kind")
    if kind == "demand":
        direct = 12 if "yc_rfs" in sources else 9  # a real ask, but nobody is paying yet
    elif kind == "product":
        # A launched product is inspiration; VERIFIED revenue / a real sale price is proof the idea earns.
        # (A Show HN's "$29/mo" plan price is weak evidence, not a valuation.)
        direct = 14 if "trustmrr" in sources else 9 if (row.get("valuation_amount") or 0) >= 1000 else 7
    elif "signals" in row and not (set(_loads(row.get("signals"))) & _ACTIONABLE):
        direct = min(direct, 6)  # a discussion/showcase with no task, reward or contest is not actionable
    n = len(text)
    clarity = 1.0 if n < 80 else 4.0 if n < 200 else 8.0 if n < 600 else 10.0
    age = _age_days(row, now)
    fresh = 4.0 if age is None else 10.0 if age <= 2 else 8.0 if age <= 7 else 6.0 if age <= 14 else 3.0 if age <= 30 else 1.0
    parts = {
        "money": _money(row), "directness": float(direct), "fit": _fit(_loads(row.get("domains"))),
        "clarity": clarity, "freshness": fresh, "competition": _competition(text),
    }
    score = min(100.0, sum(parts.values()))
    if row.get("is_opportunity") == 0:
        score = min(score, 35.0)  # the AI read it and said no — never let the self score oversell it
        parts["ai_rejected_cap"] = 35.0
    return int(round(score)), parts


def run_selfscore(conn: sqlite3.Connection | None = None) -> int:
    """Recompute self_score/self_breakdown for every open non-jobs row. No LLM, no network."""
    own = conn is None
    conn = conn or db.connect()
    if own:
        db.init_schema(conn)
    try:
        rows = conn.execute(
            """SELECT i.id, i.title, i.description, i.domains, i.signals, i.idea_kind, i.is_opportunity, i.reward_usd, i.valuation_amount,
                      i.posted_date, i.first_seen_at,
                      (SELECT GROUP_CONCAT(DISTINCT s.source_name) FROM item_sources s WHERE s.item_id = i.id) AS srcs
                 FROM items i WHERE i.section != 'jobs' AND i.listing_status = 'open'"""
        ).fetchall()
        updates = []
        for r in rows:
            d = {k: r[k] for k in r.keys()}
            score, parts = compute(d, [s for s in (r["srcs"] or "").split(",") if s])
            updates.append((score, json.dumps(parts), r["id"]))
        conn.executemany("UPDATE items SET self_score = ?, self_breakdown = ? WHERE id = ?", updates)
        conn.commit()
        return len(updates)
    finally:
        if own:
            conn.close()
