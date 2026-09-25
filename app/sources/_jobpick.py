"""Shared pre-cap selection for big job feeds (Wave 10).

Company boards and career APIs return hundreds of roles in their own order (mostly senior, mostly
abroad). Capping that raw order wastes the per-source budget, so every big source first drops the roles
a 2027 graduate can never get, then keeps the most relevant ones: India / remote first, early-career
titles first, newest first.
"""

from __future__ import annotations

import re

from ..models import RawItem
from ._jobutil import is_techish, location_rank

_EARLY_RE = re.compile(
    r"\b(intern|internship|trainee|graduate|new[- ]?grad|fresher|entry[- ]level|early[- ]career|junior|"
    r"associate|apprentice|campus|university|student|sde[- ]?(1|i)|engineer[- ]?(1|i)|analyst|2026|2027)\b",
    re.IGNORECASE)


def is_early_title(title: str) -> bool:
    return bool(_EARLY_RE.search(title or ""))


def eligible(item: RawItem, *, require_tech: bool = True) -> bool:
    from ..jobfilter import job_ineligible
    from ..jobquality import non_tech_role

    if job_ineligible(item.title or "", item.description or "")[0] or non_tech_role(item.title or ""):
        return False
    return not require_tech or is_techish(f"{item.title} {' '.join(item.raw_tags or [])}")


def pick(items: list[RawItem], cap: int, *, require_tech: bool = True) -> list[RawItem]:
    """Eligible items, best-first (India/remote, early-career title, newest), capped."""
    ok = [it for it in items if eligible(it, require_tech=require_tech)]
    ok.sort(key=lambda it: (location_rank(it.location, it.work_mode),
                            0 if is_early_title(it.title) else 1,
                            _neg_date(it.posted_date)))
    return ok[:cap]


def _neg_date(d: str | None) -> str:
    # Sort newest first with an ascending key: invert each digit of the ISO date; unknown dates last.
    s = (d or "")[:10]
    if len(s) != 10:
        return "~"
    return "".join(str(9 - int(ch)) if ch.isdigit() else ch for ch in s)
