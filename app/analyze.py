"""Opportunity analysis — Phase 8 (§7, §8, §15).

Turns a raw listing into "here's what you could actually build": a concrete build spec,
the underlying problem, a suggested stack, an effort estimate, and a set of 1–5 sub-ratings
(demand, monetization, buildability, learning, portfolio, reuse, complexity, confidence)
that Phase 9 scoring combines into an `opportunity_score`.

Shaped exactly like `currency.py`:
  * Lazy + injected seam — takes a provider (which itself takes an injected HTTP client),
    so the whole thing runs offline in tests against a `FakeLLMClient`; no real tokens.
  * Fail-soft — a bad/timed-out response for one item is logged and skipped; the run never
    aborts. When no provider is configured the layer self-disables (like Reddit/Kaggle),
    so ingestion never depends on an LLM.
  * Token-frugal (§15) — only open, not-yet-analyzed items that clear a relevance floor are
    sent, best-first, capped at `LLM_MAX_ANALYZE_PER_RUN`. "Don't spend $100 analyzing garbage."

Not a job-finder: the prompt forces the model to extract the *build requirement* from any
employment framing and to treat salaries/wages as never being a project reward.
"""

from __future__ import annotations

import json
import sqlite3
import sys

from . import classify, db, scoring
from .config import settings
from .llm import LLMError, LLMProvider, get_provider

# The eight subjective sub-ratings the model returns (1–5). Phase 9 scoring reads these by
# name, so the set is defined once here and coercion guarantees all are present and in range.
RATING_KEYS = (
    "demand", "monetization", "buildability", "learning",
    "portfolio", "reuse", "complexity", "confidence",
)

_DIFFICULTIES = ("easy", "medium", "hard")
# Rough solo-build hours per difficulty — the fallback when the model omits est_hours (and,
# inverted, how we infer difficulty from a bare hour estimate). Deliberately coarse.
_DIFFICULTY_HOURS = {"easy": 6.0, "medium": 20.0, "hard": 50.0}

# Domains the classifier knows (scope §4). The model is told to pick from these so analysis
# domains stay consistent with the deterministic tags the UI filters on.
_DOMAIN_SLUGS = ("ai", "ml", "rag", "agents", "automation", "n8n",
                 "cybersecurity", "devops", "data", "scripts", "tools")

_MAX_DESC_CHARS = 1500  # keep prompts (and cost) bounded; listings past this are truncated

_SYSTEM_PROMPT = (
    "You are a market analyst helping a solo builder decide what AI/ML, cybersecurity, "
    "automation, n8n, agent, script, or tool project to build next. Given ONE raw listing, "
    "judge whether it implies a concrete, buildable software project, and if so specify it.\n\n"
    "CRITICAL RULES:\n"
    "1. If the listing is an employment/hiring post (a role, salary, seniority, 'we're hiring'), "
    "do NOT treat being hired as the opportunity. Instead extract the underlying thing they need "
    "BUILT and describe that as the project. Ignore title, seniority, and compensation.\n"
    "2. Salaries, hourly wages, and annual compensation are NEVER a project reward — only an "
    "actual build/bounty/product price counts. Do not mention salary as a reward.\n"
    "3. If there is no buildable project (a pure resume, a job with no concrete build, or "
    "off-topic), set is_opportunity to false and keep other fields brief.\n"
    "4. Judge demand from the substance of the request itself, NOT from any popularity or vote "
    "count (you are not given those on purpose).\n"
    "5. est_hours is a realistic estimate for one developer to build a portfolio-quality MVP.\n\n"
    "Reply with ONLY a JSON object, no prose, exactly this shape:\n"
    "{\n"
    '  "is_opportunity": true|false,\n'
    '  "what_to_build": "1-2 sentence concrete build spec",\n'
    '  "problem": "one line: the problem it solves",\n'
    '  "target_user": "who wants this",\n'
    '  "suggested_stack": ["tool", "tool"],\n'
    '  "implementation_approach": "2-4 sentences on how to build it",\n'
    '  "key_features": ["feature", "feature"],\n'
    f'  "difficulty": one of {list(_DIFFICULTIES)},\n'
    '  "est_hours": number,\n'
    f'  "domains": subset of {list(_DOMAIN_SLUGS)},\n'
    '  "ratings": {"demand":1-5,"monetization":1-5,"buildability":1-5,"learning":1-5,'
    '"portfolio":1-5,"reuse":1-5,"complexity":1-5,"confidence":1-5},\n'
    '  "notes": "optional short caveat"\n'
    "}\n"
    "All ratings are integers 1 (lowest) to 5 (highest). complexity 5 = most complex."
)


class OpportunityAnalyzer:
    """Analyzes open listings with the configured LLM provider, writing results back to the DB.

    Construct with an explicit `provider` (tests inject one built over a `FakeLLMClient`); the
    CLI passes `get_provider()`, which is `None` when analysis is disabled — `run()` then no-ops
    with a clear message and exit-0 semantics.
    """

    def __init__(self, conn: sqlite3.Connection, provider: LLMProvider | None):
        self._conn = conn
        self._provider = provider

    def close(self) -> None:
        if self._provider is not None:
            self._provider.close()

    def __enter__(self) -> "OpportunityAnalyzer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── candidate selection (§15: cheap filter before any token spend) ────────────────

    def _candidates(self, *, force: bool, min_relevance: int, limit: int) -> list[sqlite3.Row]:
        """Open (and, unless force, unanalyzed) items that clear the relevance floor, best-first,
        capped at `limit`. Relevance is re-derived from stored tags via the classifier's own
        formula, so this stays consistent with the ingest-time gate."""
        rows = db.items_needing_analysis(self._conn, force=force)
        scored: list[tuple[int, float, int, sqlite3.Row]] = []
        for row in rows:
            rel = classify.relevance_of(
                domains=_loads(row["domains"]),
                technologies=_loads(row["technologies"]),
                signals=_loads(row["signals"]),
                reward_amount=row["reward_amount"],
            )
            if rel >= min_relevance:
                scored.append((rel, row["reward_usd"] or 0.0, row["source_count"] or 0, row))
        # Highest relevance first, then priced, then most-corroborated (source_count as
        # supporting evidence only — never the demand judgment itself, per scope adjustment #5).
        scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        return [t[3] for t in scored[:limit]]

    # ── run ───────────────────────────────────────────────────────────────────────────

    def run(self, *, limit: int | None = None, force: bool = False,
            min_relevance: int | None = None) -> dict:
        """Analyze up to `limit` candidates. Returns a stats dict; never raises."""
        if self._provider is None:
            print(
                "[analyze] LLM disabled — set LLM_PROVIDER and an API key in .env "
                "(e.g. LLM_PROVIDER=groq + GROQ_API_KEY=...). Ingestion still works without it.",
                file=sys.stderr,
            )
            return {"analyzed": 0, "failed": 0, "candidates": 0, "disabled": True}

        cap = limit if limit is not None else settings.llm_max_analyze_per_run
        floor = (min_relevance if min_relevance is not None
                 else settings.llm_min_relevance_to_analyze)
        candidates = self._candidates(force=force, min_relevance=floor, limit=cap)

        analyzed = failed = 0
        for row in candidates:
            try:
                analysis = self._analyze_one(row)
            except LLMError as exc:
                failed += 1
                print(f"[analyze] item #{row['id']} skipped ({exc})", file=sys.stderr)
                continue
            db.save_analysis(
                self._conn, row["id"],
                problem=analysis.get("problem") or analysis.get("what_to_build"),
                est_hours=analysis.get("est_hours"),
                difficulty=analysis.get("difficulty"),
                analysis_json=json.dumps(analysis, ensure_ascii=False),
            )
            # Commit per item: each analysis is an independent, token-costly result — a crash
            # mid-run must not throw away the ones already done (mirrors currency's own commit).
            self._conn.commit()
            analyzed += 1

        # Phase 9: deterministically score everything analyzed so far (no LLM). Cheap, and it
        # means `analyze` leaves the DB fully ranked without a separate `rescore` step.
        scored = scoring.rescore(self._conn) if analyzed else 0

        return {"analyzed": analyzed, "failed": failed, "candidates": len(candidates),
                "scored": scored, "disabled": False}

    # ── single-item analysis ────────────────────────────────────────────────────────

    def _analyze_one(self, row: sqlite3.Row) -> dict:
        user = _build_user_prompt(row)
        raw = self._provider.complete_json(_SYSTEM_PROMPT, user)  # may raise LLMError
        return _coerce_analysis(raw)


# ── prompt building + response normalization (pure, unit-testable) ─────────────────────

def _build_user_prompt(row: sqlite3.Row) -> str:
    """Render a listing into the user turn. Deliberately excludes source_count / any vote
    count so the model can't mistake popularity for demand (scope adjustment #5)."""
    reward = "none stated"
    if row["reward_amount"] is not None:
        reward = f"{row['reward_currency'] or '?'} {row['reward_amount']:g}"
    desc = (row["description"] or "").strip()
    if len(desc) > _MAX_DESC_CHARS:
        desc = desc[:_MAX_DESC_CHARS] + " …[truncated]"
    return (
        f"Title: {row['title']}\n"
        f"Source category: {row['category']}\n"
        f"Detected domains: {', '.join(_loads(row['domains'])) or 'none'}\n"
        f"Detected technologies: {', '.join(_loads(row['technologies'])) or 'none'}\n"
        f"Existing market signals: {', '.join(_loads(row['signals'])) or 'none'}\n"
        f"Reward as listed: {reward}\n"
        f"Description:\n{desc or '(none provided)'}"
    )


def _coerce_analysis(raw: dict) -> dict:
    """Normalize a model reply into the stable shape the rest of the app relies on.

    Missing/garbage fields degrade to sane defaults rather than failing. A confident *negative*
    verdict (is_opportunity=false) legitimately carries no build spec — that's a completed
    judgment ("this is a finished product / a job / off-topic"), not a failure, so it's kept and
    the item is marked analyzed (never re-sent to the model). Only a *positive* reply with no
    build spec at all is malformed → LLMError, so the caller skips and re-tries it next run."""
    if not isinstance(raw, dict):
        raise LLMError("analysis is not a JSON object")

    is_opportunity = bool(raw.get("is_opportunity", True))
    what = _clean_str(raw.get("what_to_build"))
    problem = _clean_str(raw.get("problem"))
    notes = _clean_str(raw.get("notes"))
    if not what and not problem:
        if is_opportunity:
            raise LLMError("analysis missing both what_to_build and problem")
        # Negative verdict with no spec is expected — carry the model's reason so the stored
        # row stays legible. Scoring sinks it (§9 penalty) and recommendations exclude it.
        what = problem = notes or "Model judged this not a buildable opportunity."

    ratings_in = raw.get("ratings") if isinstance(raw.get("ratings"), dict) else {}
    ratings = {k: _clamp_rating(ratings_in.get(k)) for k in RATING_KEYS}

    difficulty, est_hours = _difficulty_and_hours(raw.get("difficulty"), raw.get("est_hours"))

    domains = [d for d in _as_str_list(raw.get("domains")) if d in _DOMAIN_SLUGS]

    return {
        "is_opportunity": is_opportunity,
        "what_to_build": what or problem,
        "problem": problem or what,
        "target_user": _clean_str(raw.get("target_user")),
        "suggested_stack": _as_str_list(raw.get("suggested_stack")),
        "implementation_approach": _clean_str(raw.get("implementation_approach")),
        "key_features": _as_str_list(raw.get("key_features")),
        "difficulty": difficulty,
        "est_hours": est_hours,
        "domains": domains,
        "ratings": ratings,
        "notes": notes,
    }


def _difficulty_and_hours(difficulty, est_hours) -> tuple[str, float]:
    """Reconcile difficulty + est_hours, filling either from the other when one is missing."""
    diff = str(difficulty).strip().lower() if difficulty else ""
    if diff not in _DIFFICULTIES:
        diff = ""

    hours: float | None
    try:
        hours = float(est_hours)
        if hours <= 0:
            hours = None
    except (TypeError, ValueError):
        hours = None

    if not diff:
        diff = _infer_difficulty(hours) if hours is not None else "medium"
    elif hours is not None:
        # Both were given. If the hour estimate implies a *harder* tier than the label
        # (e.g. 200h tagged "medium"), trust the concrete hours and upgrade — est_hours
        # drives the effort score, so the shown difficulty must never understate it. Only
        # upgrade, never downgrade: a model may rate low-hour work "hard" for real reasons
        # (novel/risky), and that judgment is kept.
        implied = _infer_difficulty(hours)
        if _DIFFICULTIES.index(implied) > _DIFFICULTIES.index(diff):
            diff = implied
    if hours is None:
        hours = _DIFFICULTY_HOURS[diff]
    return diff, round(hours, 1)


def _infer_difficulty(hours: float) -> str:
    if hours <= 10:
        return "easy"
    if hours <= 30:
        return "medium"
    return "hard"


def _clamp_rating(value) -> int:
    """Coerce any model output for a rating into an int in [1, 5]; default 3 when unusable."""
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return 3
    return max(1, min(5, n))


def _clean_str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_str_list(value) -> list[str]:
    if isinstance(value, list):
        return [v.strip() for v in value if isinstance(v, str) and v.strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _loads(text) -> list[str]:
    """Parse a stored JSON array column into a list, tolerating NULL/garbage."""
    if not text:
        return []
    try:
        val = json.loads(text)
    except (TypeError, ValueError):
        return []
    return val if isinstance(val, list) else []


def run_analysis(*, limit: int | None = None, force: bool = False) -> dict:
    """CLI entrypoint: open the DB, build the configured provider, analyze, print a summary."""
    conn = db.connect()
    db.init_schema(conn)
    try:
        with OpportunityAnalyzer(conn, get_provider()) as analyzer:
            stats = analyzer.run(limit=limit, force=force)
    finally:
        conn.close()
    if not stats.get("disabled"):
        print(
            f"[analyze] done — candidates={stats['candidates']} "
            f"analyzed={stats['analyzed']} failed={stats['failed']}"
        )
    return stats
