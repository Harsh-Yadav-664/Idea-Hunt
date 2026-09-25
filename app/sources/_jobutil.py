"""Shared helpers for the Wave-7 job sources.

The existing Ideas sources each carry their own tiny `_strip_html`; the jobs sources are many
(RemoteOK, Arbeitnow, The Muse, Himalayas, the ATS boards, Adzuna, Jooble, the Obscura scrapers)
and all need the same four things — strip HTML to a bounded snippet, collapse whitespace, normalize
a date/epoch to an ISO day, and infer remote/hybrid/onsite from free text. Factoring them here keeps
each source file focused on its API's shape, not boilerplate. Nothing here touches the DB or network.
"""

from __future__ import annotations

import html
import re

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s{2,}")
_ISO_DAY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")

_REMOTE_RE = re.compile(r"\b(remote|work\s*from\s*home|wfh|anywhere|distributed)\b", re.IGNORECASE)
_HYBRID_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_ONSITE_RE = re.compile(r"\b(on[-\s]?site|in[-\s]?office|in[-\s]?person)\b", re.IGNORECASE)

_DEFAULT_DESC_MAX = 1800  # PRD §7: truncate raw description; jobs use a slightly tighter bound


def clean_ws(text: str) -> str:
    """Collapse runs of whitespace to a single space and trim."""
    return _WS_RE.sub(" ", text or "").strip()


def strip_html(text: str | None, max_len: int = _DEFAULT_DESC_MAX) -> str | None:
    """HTML → plain text, entity-decoded, whitespace-collapsed, truncated. None when empty."""
    if not text:
        return None
    if "&lt;" in text:  # entity-encoded HTML (Greenhouse `content`): decode first so the tags can be removed
        text = html.unescape(text)
    clean = _TAG_RE.sub(" ", text.replace("</p>", "\n").replace("<p>", "\n").replace("<br>", "\n"))
    out = clean_ws(html.unescape(clean))[:max_len]
    return out or None


def norm_date(value) -> str | None:
    """Best-effort ISO day (YYYY-MM-DD) from a date/datetime string. None if no date is present.
    Keeps only the date part so posted_date/application_deadline compare cleanly as strings."""
    if not isinstance(value, str):
        return None
    m = _ISO_DAY_RE.search(value)
    return m.group(1) if m else None


def epoch_to_iso(value) -> str | None:
    """Convert a unix timestamp (seconds or milliseconds) to an ISO day. None on bad input.

    Uses datetime.utcfromtimestamp via a fixed UTC tz. A value ≥ 1e12 is treated as milliseconds
    (Lever's createdAt is ms). Guarded so a garbage value never aborts a source."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n >= 1e12:  # milliseconds (e.g. Lever createdAt)
        n /= 1000.0
    from datetime import datetime, timezone
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def work_mode_from(*texts: str | None) -> str | None:
    """Infer remote / hybrid / onsite from any of the given strings (title, location, tags, body).
    Hybrid wins over remote when both appear ("hybrid remote"), onsite is the weakest signal.
    Returns None when nothing matches, so the source leaves work_mode unset rather than guessing."""
    blob = " ".join(t for t in texts if t)
    if not blob:
        return None
    if _HYBRID_RE.search(blob):
        return "hybrid"
    if _REMOTE_RE.search(blob):
        return "remote"
    if _ONSITE_RE.search(blob):
        return "onsite"
    return None


# India-locale tokens for ranking a listing by how workable it is for an India-based candidate.
# This is RANKING/LABELING only — never a hide gate (the user asked to see foreign roles too, just
# ranked below and clearly labeled). "india"/"bharat" plus the major placement cities; word bounds
# keep it from firing on substrings (e.g. "Indiana" is excluded by the negative-lookahead on india).
_INDIA_RE = re.compile(
    r"\b(india(?!na)|bharat|bengaluru|bangalore|mumbai|new\s+delhi|delhi|ncr|hyderabad|"
    r"pune|chennai|gurgaon|gurugram|noida|kolkata|ahmedabad|jaipur|indore|coimbatore|"
    r"kochi|cochin|thiruvananthapuram|trivandrum|chandigarh|nagpur|vizag|visakhapatnam)\b",
    re.IGNORECASE,
)


def location_is_india(location: str | None) -> bool:
    """True when the free-text location names India or a major Indian city."""
    return bool(location and _INDIA_RE.search(location))


def location_rank(location: str | None, work_mode: str | None) -> int:
    """Applicability rank for an India-based candidate — LOWER sorts FIRST.

    0 = remote (workable from India) or an India location; 1 = everything else (foreign onsite).
    Deterministic (reads only the stored location/work_mode), so it ranks freshly-scraped rows the
    same before and after the LLM match. Ranking only: nothing is hidden by this.
    """
    if location_is_india(location):
        return 0
    if (work_mode or "").strip().lower() == "remote" and not remote_region_locked(location):
        return 0
    return 1


# "Remote in USA", "Remote - US only", "Remote (Canada)": remote, but not workable from India.
_REGION_LOCK_RE = re.compile(
    r"\b(usa|u\.s\.a?|us only|united states|us-based|north america|canada|mexico|brazil|latam|uk|"
    r"united kingdom|europe|eu only|germany|france|spain|netherlands|poland|ireland|australia|"
    r"new zealand|japan|singapore|emea only|americas|us)\b|remote in [a-z]{2}\b|,\s*[A-Z]{2}\b",
    re.IGNORECASE)
_REGION_OPEN_RE = re.compile(r"\b(worldwide|anywhere|global|apac|asia|india)\b", re.IGNORECASE)


_REMOTE_WORDS_RE = re.compile(r"\b(remote|work from home|wfh|fully|100%|first|friendly|only|job|position|"
                              r"role|in|from|based|n/?a|the|any\s*where)\b|[^a-z]+", re.IGNORECASE)


def remote_region_locked(location: str | None) -> bool:
    """True when a 'remote' role is tied to a place other than India / worldwide: "Remote - US",
    "Remote in USA", "Seattle" (a remote-friendly US role). Plain "Remote" / "Remote (Anywhere)" /
    "Remote, APAC" stay open."""
    loc = location or ""
    if _REGION_OPEN_RE.search(loc) or location_is_india(loc):
        return False
    if _REGION_LOCK_RE.search(loc):
        return True
    return bool(_REMOTE_WORDS_RE.sub("", loc).strip())  # any leftover place name = a specific region


def location_label(location: str | None, work_mode: str | None) -> str:
    """A short applicability tag for the Jobs card badge: 'india' | 'remote' | 'foreign'.
    India wins over remote when both apply (a remote-in-India role reads as 'india')."""
    if location_is_india(location):
        return "india"
    if (work_mode or "").strip().lower() == "remote" and not remote_region_locked(location):
        return "remote"
    return "foreign"


_TECH_RE = re.compile(
    r"\b(software|developer|engineer(?:ing)?|sde|swe|programmer|coding|data|analyst|analytics|"
    r"machine learning|ml|ai|artificial intelligence|python|java|javascript|react|node|full[- ]?stack|"
    r"back[- ]?end|front[- ]?end|web|android|ios|mobile|devops|cloud|aws|azure|cyber|security|"
    r"qa|testing|tester|research|scientist|nlp|llm|automation|database|sql|blockchain|computer)\b",
    re.IGNORECASE,
)


def is_techish(text: str) -> bool:
    """Cheap 'is this a tech/CS role?' test for boards that can't filter by field server-side."""
    return bool(_TECH_RE.search(text or ""))


# Profile-driven search terms (Wave 10). scan.scrape() sets these from the saved profile's preferred
# roles before a jobs scan, so every query-based source also searches for what the owner asked for.
EXTRA_QUERIES: list[str] = []


def job_queries(base: list[str], limit: int = 8) -> list[str]:
    """The source's configured queries plus the profile's preferred roles, de-duplicated, capped."""
    seen: dict[str, None] = {}
    for q in list(base or []) + list(EXTRA_QUERIES):
        q = (q or "").strip()
        if q and q.lower() not in {k.lower() for k in seen}:
            seen[q] = None
    return list(seen)[:limit]


# Experience asks live deep in long descriptions ("About us" first, requirements last), past the stored
# truncation. Read them from the FULL text and put a short note first, so the eligibility filter and the
# ranking see them.
_YEARS_REQ_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|-|–|to)?\s*(?:\d{1,2}\s*)?\+?\s*(?:years?|yrs?)['’]?\s*(?:of\s+)?"
    r"(?:(?:professional|relevant|industry|industrial|work|working|hands[- ]on|full[- ]time|proven|prior)\s+)*"
    r"(?:experience|exp)\b", re.IGNORECASE)


def min_years_required(text: str | None) -> int | None:
    years = [int(m.group(1)) for m in _YEARS_REQ_RE.finditer(text or "") if int(m.group(1)) <= 20]
    return min(years) if years else None


def with_requirements(full: str | None, max_len: int = 1800) -> str | None:
    """Plain, truncated description prefixed with 'Requires N+ years experience.' when the FULL text
    states a minimum. Accepts HTML or text."""
    text = strip_html(full, 60_000)
    if not text:
        return None
    years = min_years_required(text)
    prefix = f"Requires {years}+ years experience. " if years else ""
    return (prefix + text)[:max_len]
