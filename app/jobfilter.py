"""Deterministic job-eligibility pre-filter (Wave 7) — the cheap gate before any résumé-match token.

The Jobs tab targets a 2027 new-grad with no professional experience, so the pipeline drops the
UNAMBIGUOUS disqualifiers here — senior/leadership titles and explicit multi-year experience
floors — before jobmatch.py spends an LLM call rating them. Conservative by design: anything
borderline (a plain "Software Engineer", "1–2 years preferred") is KEPT and the résumé matcher
makes the fine-grained eligibility call with the user's grad year and résumé in hand.

Kept separate from classify.py on purpose: classify is the Ideas market-signal classifier; jobs
are a different axis with their own gate. Mirrors the is_noise / is_seeking_work deterministic style.
"""

from __future__ import annotations

import re

# Job-title level words that mean "not a new-grad/intern role" on their own. "manager" is
# deliberately absent — "Associate Product Manager" is a real new-grad path — so manager roles that
# truly need experience are caught by the years-floor below or by the LLM, never dropped blind.
_SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|lead|principal|staff|director|vp|vice\s+president|"
    r"chief|head\s+of|architect|expert)\b",
    re.IGNORECASE,
)

# An explicit experience floor of 3+ years — clearly beyond a fresh graduate. Matches "3 years",
# "5+ years", "3-5 years" (via its "5 years" tail), "10 years", "20 years". A 1–2-year ask is left
# for the LLM (some new grads have qualifying internships), matching the conservative default.
# The alternation orders single-digit 3–9, then 10–19, then 20–99, so a leading "1"/"2" of a
# two-digit number isn't mistaken for a <3 single digit.
_EXPERIENCE_FLOOR_RE = re.compile(
    r"\b([3-9]|1\d|[2-9]\d)\s*\+?\s*years?\b",
    re.IGNORECASE,
)


# Level III+ / grade 3+ titles and senior grade codes are experienced hires ("SDE III", "Software
# Engineer 3", "Product Security Engineer 5", Salesforce "LMTS"/"SMTS"). Level II is left to ranking —
# at Google "Software Engineer II" is the new-grad level.
_LEVEL_RE = re.compile(
    r"\b(iii|iv|vi|lmts|smts|pmts|mts\s*[3-9])\b|"
    r"\b(engineer|developer|sde|swe|analyst|scientist|architect|consultant|specialist)\s*[-,]?\s*([3-9])\b|"
    r"\bl[5-9]\b", re.IGNORECASE)

# "Engineering Manager", "Manager, Data Science", "Program Manager" need experience; the entry-level
# manager paths (Associate / Assistant / Junior Product Manager, APM, trainee) are kept.
_MANAGER_RE = re.compile(r"\bmanager\b", re.IGNORECASE)
_ENTRY_MANAGER_RE = re.compile(r"\b(associate|assistant|junior|trainee|intern|graduate|apm)\b", re.IGNORECASE)


def job_ineligible(title: str, description: str = "") -> tuple[bool, str]:
    """Return (drop, reason) for a job posting.

    drop=True ONLY for unambiguous disqualifiers a 2027 new-grad could never get: a senior/
    leadership title, or an explicit 3+-year experience floor anywhere in the title/description.
    Everything else is kept for the résumé matcher to judge. `reason` is a short slug for run logs.
    """
    title = (title or "").replace("_", " ")  # "IN_RBAI_Senior Engineer" must still read as senior
    if _SENIOR_TITLE_RE.search(title):
        return True, "senior-title"
    if _MANAGER_RE.search(title) and not _ENTRY_MANAGER_RE.search(title):
        return True, "manager-title"
    if _LEVEL_RE.search(title) and not re.search(r"\bintern", title, re.IGNORECASE):
        return True, "level-title"
    if _EXPERIENCE_FLOOR_RE.search(f"{title or ''} {description or ''}"):
        return True, "experience-floor"
    return False, ""
