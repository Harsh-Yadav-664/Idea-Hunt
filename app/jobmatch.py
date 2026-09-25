"""Résumé-matched job matching — Wave 7 (the Jobs-tab counterpart to analyze.py).

Where `analyze.py` turns a listing into "what to build", this turns a job posting into "should
YOU apply, and how well does it fit your résumé". It is a PARALLEL pipeline on purpose — the Ideas
analyzer's prompt explicitly rejects jobs and its relevance floor drops them — so jobmatch has its
own candidate query (`db.jobs_needing_match`, no relevance floor), its own prompt, and its own
write-back (`db.save_jobmatch`). It does NOT touch scoring/recommend (jobs are ranked by match_score).

Shaped exactly like `OpportunityAnalyzer`:
  * Lazy + injected provider seam — tests inject a provider over a `FakeLLMClient`; no real tokens.
  * Fail-soft — one bad/timed-out response is logged and skipped; a run never aborts. No provider
    configured → self-disables with a clear message (ingestion/eligibility filtering still worked).
  * Concurrent — LLM calls fan out across a bounded pool; every DB write stays on the main thread.

The user is a final-year BTech CSE student graduating in a known year (profile.grad_year, default
2027) doing campus placements, with NO professional experience. Eligibility is a hard gate: no
experience-required or senior roles, nothing aimed only at 1st–3rd-year students, and timing that
actually fits their batch. Among eligible jobs, match_score (0–100, résumé-weighted) rates fit.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db, jobquality
from .sources._jobutil import location_rank
from .config import settings
from .llm import LLMError, LLMProvider, get_provider_for

_ROLE_TYPES = ("internship", "new-grad", "full-time", "other")
_COMPANY_TIERS = ("big", "mid", "small", "startup")
_MATCH_TIERS = ("strong", "good", "medium", "weak")
# How workable the role is for an India-based candidate. Drives the score + card badge, NOT
# eligibility (the user wants foreign roles shown, just ranked below and labelled).
_LOCATION_FITS = ("india", "remote", "foreign")

# Salary/stipend currencies we'll store (rides valuation_amount/currency; a wage is never a reward).
_SUPPORTED_CCY = ("USD", "INR", "EUR", "GBP")

_MAX_DESC_CHARS = 1500     # bound prompt cost; longer postings are truncated
_MAX_RESUME_CHARS = 6000   # a résumé past this is truncated (keeps the prompt affordable)

# match_score → match_tier. Derived deterministically so the tier a card shows always agrees with
# its numeric score (the LLM's own tier label is only a fallback when it omits a usable score).
_TIER_CUTOFFS = ((80, "strong"), (60, "good"), (40, "medium"), (0, "weak"))

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")  # accept an ISO date (optionally with a time suffix)


def _build_system_prompt(grad_year: int, today_str: str, preferred_roles: str = "", expected_salary: str = "") -> str:
    """The résumé-matcher system turn, parameterized by the user's graduation year (constant across
    a run, so it's built once). Encodes the hard eligibility gate + the 0–100 match rubric."""
    gy = grad_year or 2027
    roles_rule = f"   • PREFERRED ROLES: The student specifically wants: {preferred_roles}. If a role completely mismatches these domains, heavily penalize the match score.\n" if preferred_roles else ""
    salary_rule = f"   • EXPECTED SALARY: The student expects: {expected_salary}. If the posting explicitly lists a salary that is definitively LOWER than this expectation, set eligible=false and reason 'Salary below expectation'. If no salary is listed, KEEP it eligible.\n" if expected_salary else ""
    
    return (
        "You are a placement advisor for a final-year BTech Computer Science student in India who "
        f"graduates in {gy} and has NO professional work experience (only college projects / "
        "internships). You are given ONE job or internship posting. Decide (a) whether they are "
        "ELIGIBLE to apply and (b) how well it MATCHES their résumé. Be strict on eligibility and "
        "honest on fit — this is a career-critical decision, not a volume exercise.\n\n"
        "ELIGIBLE (eligible=true) ONLY IF ALL hold:\n"
        "   • Requires NO prior professional experience (0 years, or 'freshers welcome', or an "
        "internship). Treat 'internship experience' / college projects as fine.\n"
        f"   • The timing fits a {gy} graduate: an INTERNSHIP they can do while studying (incl. "
        f"summer {gy-1}/{gy}), OR a new-grad / entry-level / graduate-engineer / full-time role "
        f"open to the {gy} batch (typically starting mid-{gy} or later), OR one that explicitly "
        f"accepts {gy} graduates.\n"
        "   • It is open to final-year students / new graduates — NOT restricted to 1st, 2nd, or "
        "3rd-year students only.\n\n"
        "NOT ELIGIBLE (eligible=false, give a one-line reason) IF ANY hold:\n"
        "   • Requires prior full-time experience (e.g. '2+ years', 'experienced', senior/lead/"
        "manager/principal/staff/architect).\n"
        f"   • A full-time role that needs an ALREADY-COMPLETED degree and starts BEFORE the {gy} "
        f"graduation (i.e. it targets an earlier batch) — reason 'starts before graduation'.\n"
        "   • Aimed only at 1st/2nd/3rd-year students (pre-final-year), or a different field "
        "(non-software) they don't qualify for.\n"
        "   • Clearly expired / closed.\n"
        f"   • AGE LIMIT BY COMPANY TIER: The current date is {today_str}. "
        f"For a 'big' company (FAANG/large MNC), accept postings up to {settings.jobs_max_age_big_days} days old. "
        "For 'startup', 'small', or 'mid' companies, they should be recent (posted within the last "
        f"{settings.jobs_max_age_other_days} days) — if they are older, set eligible=false and reason "
        "'Too old for a non-big company'. A posting with a future application deadline is never too old, "
        "and campus / new-grad hiring drives stay open longer than normal postings.\n"
        f"{salary_rule}\n"
        "MATCH SCORE (0–100) — for BOTH eligible and ineligible postings, rate résumé fit so the "
        "user can compare; an ineligible one is hidden by default but still scored:\n"
        f"{roles_rule}"
        "   • Weight the résumé's skills/projects/tech against the role's requirements MOST; then "
        "role quality for a first job (learning, brand, growth); then LOCATION FIT (see below).\n"
        "   • If NO résumé text is provided, score general fit for a strong CS new-grad and say so "
        "in 'reason'. Do not invent résumé details.\n"
        "   • NON-SOFTWARE roles (marketing, communications, sales, HR, support, content, admin, "
        "operations-only) do not use a CS degree: role_type 'other' and match_score ≤ 25.\n"
        f"   • INTERNSHIPS: the student is in the final year, so an internship during the final semester "
        f"(winter / January–June {gy}, often 6 months) or one that mentions a PPO / full-time conversion "
        f"is valuable — say so in timing_note. A summer-{gy} internship usually needs the student to "
        f"return to college afterwards (it targets the next batch) — say so and score it lower. An "
        f"eligible full-time / new-grad role ranks above an otherwise equal internship.\n"
        "   • 80–100 strong (excellent, apply now), 60–79 good, 40–59 medium, 0–39 weak.\n"
        "   • matched_skills = résumé skills the role wants; skill_gaps = things to shore up.\n\n"
        "LOCATION FIT — the student is based in INDIA and targets the locations in their profile. "
        "This affects the SCORE and the location_fit label, NOT eligibility:\n"
        "   • location_fit='india' → the role is located in India. 'remote' → genuinely remote and "
        "workable FROM India (no region lock). 'foreign' → onsite in another country, OR remote but "
        "locked to another region ('Remote — US only'), OR it needs citizenship / work "
        "authorization / a security clearance the student does not have (e.g. US-only, ITAR).\n"
        "   • A 'foreign' role is one this fresh grad realistically CANNOT take (no visa sponsorship "
        "or relocation for a new grad) — CAP its match_score in the WEAK band (0–39) and say why in "
        "'reason'. But NEVER set eligible=false for location alone: the user still wants to see it, "
        "just ranked below the India/remote roles.\n\n"
        "Also extract, when stated (else null): role_type, experience_required_years (0 if none), "
        "work_mode (remote/hybrid/onsite), company_tier (big=FAANG-scale/large MNC, mid=established "
        "mid-size, small=small company, startup), application_deadline (the CLOSE/last date to "
        "apply, as YYYY-MM-DD — NOT the posting date), a stipend/salary figure, and a one-line "
        f"timing_note on {gy}-batch relevance (open now & closing soon? hiring for {gy}? apply "
        "window?).\n\n"
        "Reply with ONLY a JSON object, no prose, exactly this shape:\n"
        "{\n"
        '  "eligible": true|false,\n'
        '  "reason": "one line: why eligible or not, for this specific student",\n'
        f'  "role_type": one of {list(_ROLE_TYPES)},\n'
        '  "experience_required_years": number,\n'
        '  "work_mode": "remote"|"hybrid"|"onsite"|null,\n'
        f'  "location_fit": one of {list(_LOCATION_FITS)},\n'
        f'  "company_tier": one of {list(_COMPANY_TIERS)}|null,\n'
        '  "match_score": 0-100,\n'
        f'  "match_tier": one of {list(_MATCH_TIERS)},\n'
        '  "matched_skills": ["skill", "skill"],\n'
        '  "skill_gaps": ["skill", "skill"],\n'
        '  "application_deadline": "YYYY-MM-DD"|null,\n'
        '  "timing_note": "one line on batch/timing relevance",\n'
        f'  "salary": {{"amount": number|null, "currency": one of {list(_SUPPORTED_CCY)}|null, "period": "year"|"month"|"stipend"|null}}\n'
        "}\n"
        "match_score is a plain integer 0–100. Amounts are plain numbers (no symbols/commas). "
        "Use null where a value is not stated — never guess a deadline or salary."
    )


class JobMatcher:
    """Matches open job listings against the saved résumé/profile with the configured LLM provider,
    writing the verdict back to the DB. Construct with an explicit `provider` (tests inject one over
    a `FakeLLMClient`); the API/CLI pass `get_provider_for("analyze")`, which is `None` when no LLM
    is configured — `run()` then no-ops with a clear message (eligibility pre-filtering already ran
    at ingest, so the feed still shows fresh, non-senior listings)."""

    def __init__(self, conn: sqlite3.Connection, provider: LLMProvider | None,
                 profile: dict | None = None):
        self._conn = conn
        self._provider = provider
        self._profile = profile  # resolved from the DB in run() when not injected

    def close(self) -> None:
        if self._provider is not None:
            self._provider.close()

    def __enter__(self) -> "JobMatcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def run(self, *, limit: int | None = None, force: bool = False) -> dict:
        """Match up to `limit` open, not-yet-matched jobs concurrently. Returns a stats dict; never
        raises. Reads the profile once (résumé + grad_year + prefs) and shares it across workers."""
        if self._provider is None:
            print(
                "[jobmatch] LLM disabled — set LLM_PROVIDER and an API key in .env to rate job "
                "matches. Eligibility pre-filtering still ran, so fresh listings are shown unrated.",
                file=sys.stderr,
            )
            return {"matched": 0, "failed": 0, "candidates": 0, "disabled": True, "has_resume": False}

        today_str = datetime.date.today().isoformat()
        profile = self._profile if self._profile is not None else db.get_profile(self._conn)
        system = _build_system_prompt(
            profile.get("grad_year") or 2027, 
            today_str,
            profile.get("preferred_roles") or "",
            profile.get("expected_salary") or ""
        )
        cap = limit if limit is not None else settings.llm_max_analyze_per_run
        # Free-tier budget goes to the most promising jobs first: rank the whole unmatched pool by
        # India/remote first, then free résumé-overlap prescore (+ full-time preference), THEN cap.
        pool = db.jobs_needing_match(self._conn, force=force, limit=None)
        resume = profile.get("resume_text") or ""
        prefs = profile.get("preferred_roles") or ""
        pool = sorted(
            pool,
            key=lambda r: (location_rank(r["location"], r["work_mode"]),
                           -(jobquality.prescore(r["title"], r["description"] or "", resume, prefs)
                             + jobquality.rank_adjust(None, r["title"]))),
        )
        candidates = pool[:cap]

        matched = failed = 0
        if candidates:
            workers = max(1, min(settings.llm_analyze_concurrency, len(candidates)))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jobmatch") as pool:
                fut_to_row = {
                    pool.submit(self._fetch_match, row, system, profile): row for row in candidates
                }
                for fut in as_completed(fut_to_row):
                    row = fut_to_row[fut]
                    match, err = fut.result()  # _fetch_match never raises
                    if err is not None:
                        failed += 1
                        print(f"[jobmatch] item #{row['id']} skipped ({err})", file=sys.stderr)
                        continue
                    db.save_jobmatch(
                        self._conn, row["id"],
                        eligible=match["eligible"],
                        match_tier=match["match_tier"],
                        match_score=match["match_score"],
                        role_type=match["role_type"],
                        experience_required_years=match["experience_required_years"],
                        company_tier=match["company_tier"],
                        analysis_json=json.dumps(match, ensure_ascii=False),
                        work_mode=match["work_mode"],
                        application_deadline=match["application_deadline"],
                        salary=match["salary"],
                    )
                    self._conn.commit()  # per item: an independent, token-costly result
                    matched += 1

        return {"matched": matched, "failed": failed, "candidates": len(candidates),
                "disabled": False, "has_resume": bool(profile.get("has_resume"))}

    # ── single-item match (thread-safe half: prompt → LLM → coerce; NO DB) ──────────────

    def _fetch_match(self, row: sqlite3.Row, system: str,
                     profile: dict) -> tuple[dict | None, str | None]:
        """Network + normalization only, so it runs on a worker thread. Returns (match, None) on
        success or (None, reason) on any failure — never raises, so one bad posting can't abort the
        batch (the main loop logs the reason and moves on)."""
        try:
            user = _build_user_prompt(row, profile)
            raw = self._provider.complete_json(system, user)  # may raise LLMError
            return _coerce_match(raw), None
        except LLMError as exc:
            return None, str(exc)
        except Exception as exc:  # defensive: a worker thread must never surface a raw exception
            return None, f"{type(exc).__name__}: {exc}"


# ── prompt building + response normalization (pure, unit-testable) ─────────────────────

def _build_user_prompt(row: sqlite3.Row, profile: dict) -> str:
    """Render one posting + the user's résumé/prefs into the user turn."""
    resume = (profile.get("resume_text") or "").strip()
    if len(resume) > _MAX_RESUME_CHARS:
        resume = resume[:_MAX_RESUME_CHARS] + " …[truncated]"
    desc = (row["description"] or "").strip()
    if len(desc) > _MAX_DESC_CHARS:
        desc = desc[:_MAX_DESC_CHARS] + " …[truncated]"
    return (
        f"=== CANDIDATE PROFILE ===\n"
        f"Graduation year: {profile.get('grad_year') or 2027}\n"
        f"Work-mode preference: {profile.get('work_mode_pref') or 'remote-preferred'}\n"
        f"Target locations: {profile.get('locations') or 'India, Remote'}\n"
        f"Résumé:\n{resume or '(no résumé provided — score general new-grad fit)'}\n\n"
        f"=== JOB POSTING ===\n"
        f"Title: {row['title']}\n"
        f"Company: {row['company'] or 'unknown'}\n"
        f"Location: {row['location'] or 'unknown'}\n"
        f"Work mode (as listed): {row['work_mode'] or 'unknown'}\n"
        f"Posted: {row['posted_date'] or 'unknown'}\n"
        f"Application deadline (as listed): {row['application_deadline'] or 'not stated'}\n"
        f"Description:\n{desc or '(none provided)'}"
    )


def _coerce_match(raw: dict) -> dict:
    """Normalize a model reply into the stable shape save_jobmatch expects. Missing/garbage fields
    degrade to safe defaults rather than failing — the only hard error is a non-object reply. tier
    is derived from the numeric score so the two never disagree (falling back to the model's own
    label only when it gave no usable score)."""
    if not isinstance(raw, dict):
        raise LLMError("job match is not a JSON object")

    # Unsure → eligible (the deterministic gate already removed the clear seniors/experience roles,
    # so what reaches here is borderline; a weak match_tier sinks a poor fit rather than hiding it).
    eligible = bool(raw.get("eligible", True))
    score = _clamp_score(raw.get("match_score"))
    tier = _tier_from_score(score) if score is not None else _enum(raw.get("match_tier"), _MATCH_TIERS)
    if score is None:
        score = {"strong": 90.0, "good": 70.0, "medium": 50.0, "weak": 20.0}.get(tier or "", 50.0)
        tier = tier or "medium"

    return {
        "eligible": eligible,
        "reason": _clean_str(raw.get("reason")),
        "role_type": _enum(raw.get("role_type"), _ROLE_TYPES) or "other",
        "experience_required_years": _non_neg_num(raw.get("experience_required_years")),
        "work_mode": _enum(raw.get("work_mode"), ("remote", "hybrid", "onsite")),
        "location_fit": _enum(raw.get("location_fit"), _LOCATION_FITS),
        "company_tier": _enum(raw.get("company_tier"), _COMPANY_TIERS),
        "match_score": score,
        "match_tier": tier,
        "matched_skills": _as_str_list(raw.get("matched_skills")),
        "skill_gaps": _as_str_list(raw.get("skill_gaps")),
        "application_deadline": _valid_date(raw.get("application_deadline")),
        "timing_note": _clean_str(raw.get("timing_note")),
        "salary": _coerce_salary(raw.get("salary")),
    }


def _coerce_salary(raw) -> dict:
    """A stipend/salary figure, kept ONLY when paired with a supported currency (an unpriceable
    number is noise). Rides valuation_amount/currency downstream — a wage is never an earnable
    reward. `period` is carried in analysis_json for display but not lifted to a column."""
    raw = raw if isinstance(raw, dict) else {}
    amount = _pos_num(raw.get("amount"))
    currency = _currency(raw.get("currency"))
    if amount is None or currency is None:
        return {"amount": None, "currency": None, "period": None}
    period = raw.get("period") if raw.get("period") in ("year", "month", "stipend") else None
    return {"amount": amount, "currency": currency, "period": period}


def _tier_from_score(score: float) -> str:
    for cutoff, tier in _TIER_CUTOFFS:
        if score >= cutoff:
            return tier
    return "weak"


def _clamp_score(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(100.0, n))


def _non_neg_num(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _pos_num(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _currency(value) -> str | None:
    if isinstance(value, str) and value.strip().upper() in _SUPPORTED_CCY:
        return value.strip().upper()
    return None


def _enum(value, allowed: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and value.strip().lower() in allowed:
        return value.strip().lower()
    return None


def _valid_date(value) -> str | None:
    """Keep an ISO date (YYYY-MM-DD, optional time suffix), normalized to the date part; else None.
    Never fabricate — a malformed/absent deadline stays None so list_jobs won't wrongly expire it."""
    if isinstance(value, str) and _DATE_RE.match(value.strip()):
        return value.strip()[:10]
    return None


def _clean_str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_str_list(value) -> list[str]:
    if isinstance(value, list):
        return [v.strip() for v in value if isinstance(v, str) and v.strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def run_jobmatch(*, limit: int | None = None, force: bool = False) -> dict:
    """CLI/API entrypoint: open the DB, build the analyze provider (dual-LLM MultiProvider), match,
    print a summary. Mirrors analyze.run_analysis but has no section arg (jobs are the only input)."""
    conn = db.connect()
    db.init_schema(conn)
    try:
        with JobMatcher(conn, get_provider_for("analyze")) as matcher:
            stats = matcher.run(limit=limit, force=force)
    finally:
        conn.close()
    if not stats.get("disabled"):
        print(
            f"[jobmatch] done — candidates={stats['candidates']} "
            f"matched={stats['matched']} failed={stats['failed']} "
            f"resume={'yes' if stats['has_resume'] else 'no'}"
        )
    return stats
