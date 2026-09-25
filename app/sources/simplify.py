"""SimplifyJobs lists (Wave 10) — curated new-grad + internship postings, raw JSON on GitHub.

The SimplifyJobs repos (`New-Grad-Positions`, `Summer2026-Internships`) are the most-used community
lists of live early-career roles: each entry has company, title, locations, posting time, an `active`
flag, sponsorship info and — for internships — the term ("Winter 2027", "Spring 2027", "Summer 2027").
Mostly US roles, so this is the International / remote vein: only active, recent, software/AI/data roles
are read, remote and India ones first, and a foreign role is kept only when it offers visa sponsorship
(a new grad from India can't take it otherwise). Summer-2027 internships usually target 2028 grads, so
winter / spring / fall terms are preferred.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import location_is_india, remote_region_locked, work_mode_from
from .base import Source

_LISTS = (
    ("new_grad", "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"),
    ("internship", "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json"),
)
_CATS = {"software", "software engineering", "ai/ml/data", "data science, ai & machine learning", "quant"}
_GOOD_TERMS = ("winter", "spring", "fall")


def to_item(x: dict, kind: str, now: float | None = None) -> RawItem | None:
    """One listing → RawItem, or None when not a fit (pure; unit-tested)."""
    if not isinstance(x, dict) or not x.get("active") or x.get("is_visible") is False:
        return None
    if (x.get("category") or "").strip().lower() not in _CATS:
        return None
    now = now if now is not None else time.time()
    posted = x.get("date_posted") or x.get("date_updated") or 0
    if not posted or (now - posted) > settings.simplify_max_days * 86400:
        return None
    locs = [l for l in (x.get("locations") or []) if isinstance(l, str)]
    # "Remote in USA" is remote only for US residents — treat it like a foreign onsite role.
    remote = any("remote" in l.lower() and not remote_region_locked(l) for l in locs)
    india = any(location_is_india(l) for l in locs)
    sponsor = (x.get("sponsorship") or "").strip()
    # A foreign role that rules out visa sponsorship / requires citizenship can never be taken.
    if not (remote or india) and re.search(r"does not offer|citizenship|clearance", sponsor, re.IGNORECASE):
        return None
    terms = [t for t in (x.get("terms") or []) if isinstance(t, str)]
    title = (x.get("title") or "").strip()
    if kind == "internship" and "intern" not in title.lower():
        title += " (Internship)"
    facts = ["New-grad role" if kind == "new_grad" else "Internship"]
    if terms:
        facts.append("Term: " + ", ".join(terms))
    if sponsor:
        facts.append(f"Visa: {sponsor}")
    if x.get("degrees"):
        facts.append("Degrees: " + ", ".join(x["degrees"]))
    loc = "; ".join(locs[:3]) or ("Remote" if remote else "")
    return RawItem(
        source_name="simplify", source_url=x["url"], canonical_url=x["url"], title=title,
        default_category="company-job", section="jobs", description=". ".join(facts) + ".",
        company=x.get("company_name"), location=loc,
        work_mode="remote" if remote and not india else work_mode_from(loc) or "onsite",
        posted_date=time.strftime("%Y-%m-%d", time.gmtime(posted)),
        raw_tags=[t for t in [x.get("category"), *terms] if t],
    )


class SimplifySource(Source):
    name = "simplify"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds, timeout=60.0)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.simplify_enabled:
            return
        try:
            for kind, url in _LISTS:
                try:
                    rows = self._client.get_json(url)
                except Exception as exc:
                    print(f"[scrape] source={self.name}: {kind} skipped ({type(exc).__name__}: {exc})")
                    continue
                items = [it for it in (to_item(x, kind) for x in rows if isinstance(rows, list)) if it]
                # Remote / India first, then sponsorship roles; winter/spring/fall terms before summer; newest.
                items.sort(key=lambda it: (
                    0 if (it.work_mode == "remote" or location_is_india(it.location)) else 1,
                    0 if any(t.lower().startswith(_GOOD_TERMS) for t in it.raw_tags) else 1,
                    "".join(chr(255 - ord(c)) for c in (it.posted_date or ""))))
                yield from items[: settings.simplify_max_per_list]
        finally:
            if self._owns_client:
                self._client.close()
