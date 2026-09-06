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
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import classify, db, scoring
from .config import settings
from .currency import SUPPORTED, CurrencyConverter
from .llm import LLMError, LLMProvider, get_provider_for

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

# Build types: what category of deliverable this project produces. The LLM infers this
# from how the project would be built, NOT from keywords in the listing. Kept to ~15
# meaningful options so filtering stays practical — not so granular it fragments the DB.
_BUILD_TYPES = (
    "n8n-workflow", "python-script", "automation-pipeline", "ai-agent", "saas-app",
    "api-tool", "data-pipeline", "web-scraper", "browser-extension", "discord-bot",
    "telegram-bot", "cli-tool", "no-code", "full-stack", "other",
)

_MAX_DESC_CHARS = 1500  # keep prompts (and cost) bounded; listings past this are truncated

# ── Money model (Wave 3) — the AI is authoritative on earnable-vs-valuation ──────────────
# earnable: money you actually get for building/winning/delivering (drives the green reward).
# valuation: market evidence you do NOT get by building (a sale price, ARR/MRR, a launch).
# potential: what THIS solo builder could realistically earn — the antidote to false hope.
_EARNABLE_KINDS = ("bounty", "competition", "contract", "budget")
_VALUATION_KINDS = ("sold_for", "revenue", "arr", "mrr", "raised", "price", "launch")
_EARNING_MODELS = ("one_off", "recurring", "productizable")

_SYSTEM_PROMPT = (
    "You are a market analyst helping a solo builder pick their next software project (AI/ML "
    "preferred, but any real software build is in scope). You get ONE listing — a forum post, "
    "issue, gig, launch, or competition. First decide whether it carries a real BUILD SIGNAL; "
    "only then describe what to build.\n\n"
    "KEEP (is_opportunity=true) — any genuine market signal:\n"
    "   • a build request or freelance gig (someone wants something built);\n"
    "   • a paid bounty, contract, competition, or hackathon;\n"
    "   • a PAIN POINT or unmet need, even inside a discussion ('X is too painful', 'I wish "
    "there were…', 'we keep doing this by hand', a real limit of an existing tool);\n"
    "   • a product LAUNCH / 'Show HN' / ProductHunt post — treat it as MARKET EVIDENCE that a "
    "category sells; the opportunity is to build your own version or a sharper alternative.\n"
    "When unsure, KEEP — the user browses many and picks; a borderline keep is cheap, a wrongly "
    "dropped idea is invisible.\n\n"
    "REJECT (is_opportunity=false) — set it false, put a one-line reason in 'notes', keep the "
    "other fields brief, and STOP. Reject ONLY true noise:\n"
    "   • a bug report, error, crash, or 'my setup broke / anyone else hit this?' thread;\n"
    "   • a docs / refactor / code-quality / test chore on one specific repo;\n"
    "   • a 'how do I fix / why doesn't this work' support question about a broken setup;\n"
    "   • pure opinion, chit-chat, Q&A, or logistics with NO need and nothing buildable "
    "('do you use a whiteboard?', 'where should I submit my paper?', 'what should I learn?');\n"
    "   • a résumé, '[for hire]', job-seeking, or internship post;\n"
    "   • a personal link list, a news item, or a vision/announcement with no ask.\n"
    "Anti-hallucination: if you cannot name a concrete thing to build that the post asks for, "
    "reveals as a pain, or (for a launch) clearly sells, set is_opportunity=false — do NOT invent "
    "one. A keyword alone ('n8n', 'RAG', 'LLM') is not a signal.\n\n"
    "RULES for a kept opportunity:\n"
    "1. Hiring/employment framing: ignore the role, salary, and seniority; extract the thing "
    "they need BUILT and describe THAT. Salaries and wages are NEVER a reward.\n"
    "2. MATCH THE AMBITION TO THE ASK — do NOT inflate every gig into a SaaS. If the post is a "
    "small, concrete task (a '$30 rename-files script', a one-off scraper, a spreadsheet "
    "automation, a Discord bot), 'what_to_build' is exactly THAT at its natural scale — a "
    "python-script, cli-tool, automation-pipeline, or bot — and 'target_user' is whoever has that "
    "same chore. Only GENERALIZE into a reusable, productizable product (built once, sold/reused "
    "many times) when there is real product surface: the same need clearly recurs across many "
    "people or a broad market would pay. For a launch, 'what_to_build' is your own version / a "
    "sharper alternative. Either way stay concrete — a real thing to build, never a vague theme.\n"
    "3. MONEY — classify each amount:\n"
    "   • earnable = money you receive FOR building/winning/delivering THIS (a claimable bounty, "
    "a prize pool, a client budget/contract). Only when a builder could actually collect it.\n"
    "   • valuation = market evidence you do NOT get by building: a sale price, ARR/MRR/revenue, "
    "funding raised, or ANY launch/showcase figure. A cloned product's revenue is valuation, not "
    "earnable — the builder does not receive it. A showcase's money is ALWAYS valuation.\n"
    "   • potential = a grounded low/high of what THIS solo builder could realistically earn, "
    "and model: 'one_off', 'recurring', or 'productizable'. Honest, not aspirational.\n"
    "   • When unsure, prefer valuation over earnable — a wrong green reward is worse than a "
    "cautious grey one.\n"
    "4. est_hours = realistic solo hours for a portfolio-quality MVP. build_type = how YOU would "
    "build it (from the work required, not listing keywords). Judge demand from substance, not "
    "vote counts (you are not given them on purpose).\n\n"
    "Reply with ONLY a JSON object, no prose, exactly this shape:\n"
    "{\n"
    '  "is_opportunity": true|false,\n'
    '  "what_to_build": "1-2 sentences: the productized, reusable thing to build (not the one-off gig)",\n'
    '  "problem": "one line: the problem it solves",\n'
    '  "target_user": "who needs it and would pay for it (the market, not just the poster)",\n'
    '  "suggested_stack": ["tool", "tool"],\n'
    '  "implementation_approach": "2-4 sentences on how to build it",\n'
    '  "key_features": ["feature", "feature"],\n'
    f'  "difficulty": one of {list(_DIFFICULTIES)},\n'
    '  "est_hours": number,\n'
    f'  "domains": subset of {list(_DOMAIN_SLUGS)},\n'
    f'  "build_type": one of {list(_BUILD_TYPES)},\n'
    '  "money": {\n'
    f'    "earnable": {{"amount": number|null, "currency": one of {list(SUPPORTED)}|null, "kind": one of {list(_EARNABLE_KINDS)}|null}},\n'
    f'    "valuation": {{"amount": number|null, "currency": one of {list(SUPPORTED)}|null, "kind": one of {list(_VALUATION_KINDS)}|null}},\n'
    f'    "potential": {{"low": number|null, "high": number|null, "currency": one of {list(SUPPORTED)}|null, "model": one of {list(_EARNING_MODELS)}|null}},\n'
    '    "note": "one line explaining the money reasoning"\n'
    '  },\n'
    '  "ratings": {"demand":1-5,"monetization":1-5,"buildability":1-5,"learning":1-5,'
    '"portfolio":1-5,"reuse":1-5,"complexity":1-5,"confidence":1-5},\n'
    '  "notes": "optional short caveat"\n'
    "}\n"
    "All ratings are integers 1 (lowest) to 5 (highest). complexity 5 = most complex. "
    "All money amounts are plain numbers (no symbols/commas); use null when not applicable."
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
        self._converter: CurrencyConverter | None = None  # lazy: built only if we price a reward

    def close(self) -> None:
        if self._provider is not None:
            self._provider.close()
        if self._converter is not None:
            self._converter.close()

    def __enter__(self) -> "OpportunityAnalyzer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── candidate selection (§15: cheap filter before any token spend) ────────────────

    def _candidates(self, *, force: bool, min_relevance: int, limit: int,
                    section: str | None = None) -> list[sqlite3.Row]:
        """Open (and, unless force, unanalyzed) items that clear the relevance floor, best-first,
        capped at `limit`. Relevance is re-derived from stored tags via the classifier's own
        formula, so this stays consistent with the ingest-time gate. `section` scopes the pool to
        one section's items, so a section scan only analyzes what it just fetched (Wave 4)."""
        rows = db.items_needing_analysis(self._conn, force=force, section=section)
        scored: list[tuple[int, float, int, sqlite3.Row]] = []
        for row in rows:
            rel = classify.relevance_of(
                domains=_loads(row["domains"]),
                technologies=_loads(row["technologies"]),
                signals=_loads(row["signals"]),
                reward_amount=row["reward_amount"],
                valuation_amount=row["valuation_amount"],
            )
            if rel >= min_relevance:
                scored.append((rel, row["reward_usd"] or 0.0, row["source_count"] or 0, row))
        # Highest relevance first, then priced, then most-corroborated (source_count as
        # supporting evidence only — never the demand judgment itself, per scope adjustment #5).
        scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        return [t[3] for t in scored[:limit]]

    # ── run ───────────────────────────────────────────────────────────────────────────

    def run(self, *, limit: int | None = None, force: bool = False,
            min_relevance: int | None = None, section: str | None = None) -> dict:
        """Analyze up to `limit` candidates concurrently. Returns a stats dict; never raises.

        Wave 4 — the LLM calls fan out across a bounded `ThreadPoolExecutor`
        (`LLM_ANALYZE_CONCURRENCY` workers; each provider holds its own httpx client, so the
        network half is thread-safe). FX pricing (`CurrencyConverter` is NOT thread-safe) and
        every DB write stay on THIS thread as futures complete — SQLite keeps a single writer and
        per-item commit crash-safety is preserved. `section` scopes the pool to a scanned section.
        """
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
        candidates = self._candidates(force=force, min_relevance=floor, limit=cap, section=section)

        analyzed = failed = 0
        if candidates:
            # One worker per candidate up to the configured ceiling — a single-item run stays
            # single-threaded (so a fake-provider test makes exactly one call, in order).
            workers = max(1, min(settings.llm_analyze_concurrency, len(candidates)))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="analyze") as pool:
                fut_to_row = {pool.submit(self._fetch_analysis, row): row for row in candidates}
                for fut in as_completed(fut_to_row):
                    row = fut_to_row[fut]
                    analysis, err = fut.result()  # _fetch_analysis never raises
                    if err is not None:
                        failed += 1
                        print(f"[analyze] item #{row['id']} skipped ({err})", file=sys.stderr)
                        continue
                    # Main thread only: FX pricing (converter isn't thread-safe) + the DB write.
                    self._price_money(analysis.get("money"))
                    db.save_analysis(
                        self._conn, row["id"],
                        problem=analysis.get("problem") or analysis.get("what_to_build"),
                        est_hours=analysis.get("est_hours"),
                        difficulty=analysis.get("difficulty"),
                        build_type=analysis.get("build_type"),
                        analysis_json=json.dumps(analysis, ensure_ascii=False),
                        money=analysis.get("money"),
                        is_opportunity=analysis.get("is_opportunity"),
                    )
                    # Commit per item: each analysis is an independent, token-costly result — a
                    # crash mid-run must not throw away the ones already done.
                    self._conn.commit()
                    analyzed += 1

        # Phase 9: deterministically score everything analyzed so far (no LLM). Cheap, and it
        # means `analyze` leaves the DB fully ranked without a separate `rescore` step.
        scored = scoring.rescore(self._conn) if analyzed else 0

        return {"analyzed": analyzed, "failed": failed, "candidates": len(candidates),
                "scored": scored, "disabled": False}

    # ── single-item analysis ────────────────────────────────────────────────────────

    def _fetch_analysis(self, row: sqlite3.Row) -> tuple[dict | None, str | None]:
        """Thread-safe half of analysis: prompt → LLM → coerce. Does only the network call and
        pure normalization (NO pricing, NO DB), so it runs on a worker thread. Returns
        `(analysis, None)` on success or `(None, reason)` on any failure — it never raises, so one
        bad item can't abort the concurrent batch (the main loop logs the reason and moves on)."""
        try:
            user = _build_user_prompt(row)
            raw = self._provider.complete_json(_SYSTEM_PROMPT, user)  # may raise LLMError
            return _coerce_analysis(raw), None
        except LLMError as exc:
            return None, str(exc)
        except Exception as exc:  # defensive: a worker thread must never surface a raw exception
            return None, f"{type(exc).__name__}: {exc}"

    def _price_money(self, money: dict | None) -> None:
        """Price an AI-confirmed *earnable* amount into USD/INR in place, reusing the same
        cached rates as ingest. Valuation/potential are shown as-listed and need no pricing.
        `save_analysis` reads earnable.usd/inr, so this must run before the write."""
        if not money:
            return
        earnable = money.get("earnable")
        if not isinstance(earnable, dict) or earnable.get("amount") is None:
            return
        if self._converter is None:
            self._converter = CurrencyConverter(self._conn)
        usd, inr = self._converter.convert(earnable.get("amount"), earnable.get("currency"))
        earnable["usd"] = usd
        earnable["inr"] = inr


# ── prompt building + response normalization (pure, unit-testable) ─────────────────────

def _build_user_prompt(row: sqlite3.Row) -> str:
    """Render a listing into the user turn. Deliberately excludes source_count / any vote
    count so the model can't mistake popularity for demand (scope adjustment #5).

    Shows both the deterministically-parsed reward and valuation *as listed* and tells the
    model they may be wrong: free-text amounts now arrive as grey valuation, and only the
    model may promote one to a green earnable reward (or demote a mislabeled paid-bounty)."""
    reward = _money_as_listed(row["reward_amount"], row["reward_currency"])
    valuation = _money_as_listed(row["valuation_amount"], row["valuation_currency"])
    desc = (row["description"] or "").strip()
    if len(desc) > _MAX_DESC_CHARS:
        desc = desc[:_MAX_DESC_CHARS] + " …[truncated]"
    return (
        f"Title: {row['title']}\n"
        f"Source category: {row['category']}\n"
        f"Detected domains: {', '.join(_loads(row['domains'])) or 'none'}\n"
        f"Detected technologies: {', '.join(_loads(row['technologies'])) or 'none'}\n"
        f"Existing market signals: {', '.join(_loads(row['signals'])) or 'none'}\n"
        f"Reward as listed (may be wrong — decide earnable vs valuation yourself): {reward}\n"
        f"Valuation as listed (market evidence, not necessarily earnable): {valuation}\n"
        f"Description:\n{desc or '(none provided)'}"
    )


def _money_as_listed(amount, currency) -> str:
    if amount is None:
        return "none stated"
    return f"{currency or '?'} {amount:g}"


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
    build_type_raw = _clean_str(raw.get("build_type")).lower()
    build_type = build_type_raw if build_type_raw in _BUILD_TYPES else "other"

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
        "build_type": build_type,
        "money": _coerce_money(raw.get("money")),
        "ratings": ratings,
        "notes": notes,
    }


def _coerce_money(raw) -> dict:
    """Normalize the model's money judgment into a stable, safe shape (the Wave 3 headline).

    Everything degrades to null rather than failing. An earnable or valuation amount is kept
    ONLY when paired with a SUPPORTED currency — an unpriceable green reward is exactly the
    false-hope noise this whole change removes, so we drop it rather than surface it. Kinds and
    the earning model must come from the known enums. USD/INR pricing of a confirmed earnable
    amount is added afterward by the analyzer (it holds the CurrencyConverter, this is pure)."""
    raw = raw if isinstance(raw, dict) else {}
    e = raw.get("earnable") if isinstance(raw.get("earnable"), dict) else {}
    v = raw.get("valuation") if isinstance(raw.get("valuation"), dict) else {}
    p = raw.get("potential") if isinstance(raw.get("potential"), dict) else {}

    e_amount, e_currency = _paired_money(e.get("amount"), e.get("currency"))
    v_amount, v_currency = _paired_money(v.get("amount"), v.get("currency"))

    # Potential is informational (never scored) so it stays visible even if the model omits a
    # currency — default to USD, the app's reference currency, when a bound is present.
    low, high = _pos_num(p.get("low")), _pos_num(p.get("high"))
    p_currency = _currency(p.get("currency")) or ("USD" if (low or high) else None)

    return {
        "earnable": {"amount": e_amount, "currency": e_currency,
                     "kind": _enum(e.get("kind"), _EARNABLE_KINDS)},
        "valuation": {"amount": v_amount, "currency": v_currency,
                      "kind": _enum(v.get("kind"), _VALUATION_KINDS)},
        "potential": {"low": low, "high": high, "currency": p_currency,
                      "model": _enum(p.get("model"), _EARNING_MODELS)},
        "note": _clean_str(raw.get("note")),
    }


def _paired_money(amount, currency) -> tuple[float | None, str | None]:
    """(amount, currency) kept together or dropped together — a monetary figure we can't price
    into USD/INR is not trustworthy enough to store."""
    amt, cur = _pos_num(amount), _currency(currency)
    if amt is None or cur is None:
        return None, None
    return amt, cur


def _pos_num(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _currency(value) -> str | None:
    if isinstance(value, str) and value.strip().upper() in SUPPORTED:
        return value.strip().upper()
    return None


def _enum(value, allowed: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and value.strip().lower() in allowed:
        return value.strip().lower()
    return None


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


def run_analysis(*, limit: int | None = None, force: bool = False,
                 section: str | None = None) -> dict:
    """CLI/API entrypoint: open the DB, build the configured provider, analyze, print a summary.

    `section` scopes analysis to one section's items (Wave 4) so a section scan only spends
    tokens on the candidates it just fetched; None analyzes across all sections (the CLI default).
    """
    conn = db.connect()
    db.init_schema(conn)
    try:
        with OpportunityAnalyzer(conn, get_provider_for("analyze")) as analyzer:
            stats = analyzer.run(limit=limit, force=force, section=section)
    finally:
        conn.close()
    if not stats.get("disabled"):
        print(
            f"[analyze] done — candidates={stats['candidates']} "
            f"analyzed={stats['analyzed']} failed={stats['failed']}"
        )
    return stats
