"""Buildability + ROI scoring — Phase 9 (§9).

Pure, deterministic, config-weighted. The LLM (Phase 8) supplies subjective 1–5 sub-ratings;
this stage combines them with the hard signals we already store — a real priced reward, how
many sources corroborate a listing, how fresh it is, and the estimated build hours — into a
single `opportunity_score` in [0, 100], **weighted toward value-per-effort**. That tilt is the
whole point of §9: a 6-hour high-reuse n8n job should be able to outrank a 40-hour SaaS build.

Two deliberate properties:
  * **No LLM calls.** Scoring reads stored ratings, so weights can change and everything
    re-scores with `python -m app.cli rescore` — instant, free, repeatable.
  * **Transparent.** `compute()` returns the score *and* a breakdown, which the runner folds
    into `analysis_json` so the detail page can explain "why this score".

Scope adjustment #5: `source_count` / duplicate-links are treated as *supporting evidence*
only — a small, capped corroboration bump. Demand itself is the LLM's `demand` rating, never
the raw popularity count.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone

from . import db

# ── weights (the "config"): edit + `rescore` to re-apply, no LLM needed ────────────────
# The six benefit dimensions the LLM rates 1–5. Weights sum to 1.0, so their weighted average
# is a clean value in [0,1] before the effort tilt and evidence bumps are applied.
BENEFIT_WEIGHTS: dict[str, float] = {
    "demand": 0.26,        # is it actually wanted? — the single most important factor
    "monetization": 0.15,  # can it make money / is it paid?
    "reuse": 0.15,         # leverage: reusable across future builds (§9 value-per-effort)
    "learning": 0.14,      # skill growth
    "portfolio": 0.15,     # showcase strength (kept as a factor; not a portfolio *manager*)
    "buildability": 0.15,  # can a solo dev realistically finish it?
}

# Effort tilt. `REF_HOURS` is the "neutral" build size (multiplier ≈ 1.0); shorter jobs are
# rewarded, longer ones discounted, but bounded so effort tilts — never dictates — the score.
REF_HOURS = 15.0
EFFORT_EXPONENT = 0.35
EFFORT_MULT_MIN, EFFORT_MULT_MAX = 0.5, 1.4

# Complexity (1–5) inflates the *effective* hours, so a complex 20h task costs more than a
# simple one — this is how the `complexity` sub-rating enters the score without double-counting.
COMPLEXITY_HOURS_FACTOR = {1: 0.85, 2: 0.95, 3: 1.05, 4: 1.20, 5: 1.40}

# Evidence corroboration caps (kept small on purpose — adjustment #5).
REWARD_BONUS_MAX = 0.08     # a real priced reward, log-scaled
SOURCE_BONUS_PER_EXTRA = 0.03
SOURCE_BONUS_MAX = 0.06
DUPLICATE_BONUS = 0.03      # flagged as echoing another listing → mild demand corroboration

# Confidence (1–5) scales the whole value: low confidence discounts up to 40%.
CONFIDENCE_FLOOR = 0.6

# Recency: fresh listings keep full value; old ones decay to this floor over the window.
RECENCY_FLOOR = 0.9
RECENCY_WINDOW_DAYS = 90.0

NON_OPPORTUNITY_PENALTY = 0.2  # is_opportunity=false → keep it rankable but far down


def _norm(rating: int) -> float:
    """1–5 → 0–1 (linear: 1→0.0, 5→1.0)."""
    return (max(1, min(5, rating)) - 1) / 4.0


def _effort_multiplier(est_hours: float | None, complexity: int) -> float:
    """value-per-effort tilt: shorter (and simpler) builds score higher, within bounds."""
    hours = est_hours if (est_hours and est_hours > 0) else REF_HOURS
    hours *= COMPLEXITY_HOURS_FACTOR.get(int(max(1, min(5, complexity))), 1.0)
    raw = (REF_HOURS / max(hours, 2.0)) ** EFFORT_EXPONENT
    return max(EFFORT_MULT_MIN, min(EFFORT_MULT_MAX, raw))


def _reward_bonus(reward_usd: float | None) -> float:
    """A real priced reward is a hard monetization signal on top of the LLM's rating.
    Log-scaled so $10k saturates the bump rather than dwarfing everything else."""
    if not reward_usd or reward_usd <= 0:
        return 0.0
    return REWARD_BONUS_MAX * min(1.0, math.log10(1 + reward_usd) / 4.0)


def _evidence_bonus(source_count: int, possible_duplicate_of) -> float:
    """Supporting evidence only (adjustment #5): more corroborating sources / a duplicate
    link nudge the score up, capped low so they never stand in for real demand."""
    extra = max(0, (source_count or 1) - 1)
    bonus = min(SOURCE_BONUS_MAX, extra * SOURCE_BONUS_PER_EXTRA)
    if possible_duplicate_of:
        bonus += DUPLICATE_BONUS
    return bonus


def _recency_factor(age_days: float | None) -> float:
    if age_days is None or age_days <= 0:
        return 1.0
    decay = 1.0 - (age_days / RECENCY_WINDOW_DAYS) * (1.0 - RECENCY_FLOOR)
    return max(RECENCY_FLOOR, min(1.0, decay))


def compute(
    analysis: dict,
    *,
    reward_usd: float | None = None,
    source_count: int = 1,
    possible_duplicate_of=None,
    age_days: float | None = None,
) -> dict:
    """Score one analyzed item. Returns {"score": float 0–100, "breakdown": {...}}.

    Pure and side-effect free — the same inputs always give the same score, which is what
    makes `rescore` trustworthy and the detail page's explanation honest."""
    ratings = analysis.get("ratings") or {}

    def r(key: str) -> int:
        try:
            return int(ratings.get(key, 3))
        except (TypeError, ValueError):
            return 3

    value = sum(w * _norm(r(dim)) for dim, w in BENEFIT_WEIGHTS.items())

    confidence_factor = CONFIDENCE_FLOOR + (1 - CONFIDENCE_FLOOR) * _norm(r("confidence"))
    value *= confidence_factor

    reward_bonus = _reward_bonus(reward_usd)
    evidence_bonus = _evidence_bonus(source_count, possible_duplicate_of)
    value = min(1.0, value + reward_bonus + evidence_bonus)

    recency = _recency_factor(age_days)
    effort_mult = _effort_multiplier(analysis.get("est_hours"), r("complexity"))

    if not analysis.get("is_opportunity", True):
        value *= NON_OPPORTUNITY_PENALTY

    score = 100.0 * value * recency * effort_mult
    score = round(max(0.0, min(100.0, score)), 1)

    return {
        "score": score,
        "breakdown": {
            "base_value": round(value, 3),
            "confidence_factor": round(confidence_factor, 3),
            "reward_bonus": round(reward_bonus, 3),
            "evidence_bonus": round(evidence_bonus, 3),
            "recency_factor": round(recency, 3),
            "effort_multiplier": round(effort_mult, 3),
        },
    }


# ── DB-facing runner (rescore) ──────────────────────────────────────────────────────

def _age_days(row: sqlite3.Row, now: datetime) -> float | None:
    """Days since the listing's posted_date (falling back to last_seen_at)."""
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


def rescore(conn: sqlite3.Connection) -> int:
    """Recompute `opportunity_score` for every open analyzed item and fold the score +
    breakdown back into its `analysis_json`. No LLM. Returns the number of items scored."""
    now = datetime.now(timezone.utc)
    rows = db.analyzed_items(conn)
    n = 0
    for row in rows:
        try:
            analysis = json.loads(row["analysis_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(analysis, dict):
            continue
        result = compute(
            analysis,
            reward_usd=row["reward_usd"],
            source_count=row["source_count"],
            possible_duplicate_of=row["possible_duplicate_of"],
            age_days=_age_days(row, now),
        )
        analysis["score"] = result["score"]
        analysis["score_breakdown"] = result["breakdown"]
        db.save_score(
            conn, row["id"],
            opportunity_score=result["score"],
            analysis_json=json.dumps(analysis, ensure_ascii=False),
        )
        n += 1
    conn.commit()
    return n


def run_rescore() -> int:
    """CLI entrypoint: open the DB and re-score every analyzed item, then print a summary."""
    conn = db.connect()
    db.init_schema(conn)
    try:
        n = rescore(conn)
        from .selfscore import run_selfscore

        m = run_selfscore(conn)
    finally:
        conn.close()
    print(f"[rescore] done — AI-scored {n} analyzed item(s); self-scored {m} item(s)")
    return n
