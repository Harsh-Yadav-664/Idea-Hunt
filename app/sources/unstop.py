"""Unstop job source (Wave 8) — a major Indian campus-hiring / fresher board, keyless public JSON.

`/api/public/opportunity/search-result?opportunity=jobs|internships&oppstatus=open` lists live
opportunities. The API can't filter by field, so we page a few results and keep only tech-relevant,
fresher-eligible ones (an 'Experienced Professionals'-only posting is dropped). The registration
deadline becomes application_deadline. Pay rides `valuation_amount` (grey reference). Fails soft.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import is_techish, norm_date, strip_html
from .base import Source

_API = "https://unstop.com/api/public/opportunity/search-result"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"}
_PER_PAGE = 30
_WORK_MODE = {"in_office": "onsite", "onsite": "onsite", "remote": "remote", "wfh": "remote",
              "hybrid": "hybrid"}
_PERIOD = {"annually": "year", "monthly": "month", "weekly": "week"}


def _filter_names(raw: dict) -> set[str]:
    return {f.get("name", "") for f in (raw.get("filters") or []) if isinstance(f, dict)}


def to_item(raw: dict, kind: str) -> RawItem | None:
    """One Unstop opportunity dict → RawItem, or None when it isn't a fit (pure; unit-tested)."""
    if not isinstance(raw, dict):
        return None
    title = (raw.get("title") or "").strip()
    url = (raw.get("seo_url") or "").strip()
    if not title or not url:
        return None
    names = _filter_names(raw)
    if "Experienced Professionals" in names and "Fresher" not in names:
        return None
    skill_list = [(s.get("skill") or "").strip() for s in (raw.get("required_skills") or [])
                  if isinstance(s, dict) and s.get("skill")]
    skills = " ".join(skill_list)
    if not is_techish(f"{title} {skills}"):
        return None
    jd = raw.get("jobDetail") or {}
    reg = raw.get("regnRequirements") or {}
    org = (raw.get("organisation") or {}).get("name")
    locs = jd.get("locations") or [l.get("city") if isinstance(l, dict) else l
                                   for l in (raw.get("locations") or [])]
    location = ", ".join(str(l) for l in locs if l) or None
    mode = _WORK_MODE.get((jd.get("type") or "").lower())
    if kind == "internships" and "intern" not in title.lower():
        title = f"{title} (Internship)"
    lo = jd.get("min_salary") if jd.get("show_salary") and not jd.get("not_disclosed") else None
    is_inr = "rupee" in (jd.get("currency") or "") or not jd.get("currency")
    per = _PERIOD.get((jd.get("pay_in") or "").lower())
    head = ["Internship" if kind == "internships" else "Job"]
    if lo:
        head.append(f"Pay {'₹' if is_inr else ''}{int(lo):,}" + (f"/{per}" if per else ""))
    if skill_list:
        head.append("Skills: " + ", ".join(skill_list[:10]))
    desc = ". ".join(head) + ". " + (strip_html(raw.get("details"), 1400) or "")
    return RawItem(
        source_name="unstop", source_url=url, canonical_url=url, title=title,
        default_category="company-job", section="jobs", description=desc[:1800],
        valuation_amount=float(lo) if lo else None,
        valuation_currency=("INR" if is_inr else "USD") if lo else None, reward_rank=0,
        company=org, location=location, work_mode=mode,
        application_deadline=norm_date(reg.get("end_regn_dt") or raw.get("end_date")),
        posted_date=norm_date(reg.get("start_regn_dt") or raw.get("approved_date")),
    )


class UnstopSource(Source):
    name = "unstop"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.unstop_enabled:
            return
        seen: set[str] = set()
        try:
            for kind in ("jobs", "internships"):  # jobs first: preferred in 7th sem
                for page in range(1, settings.unstop_max_pages + 1):
                    try:
                        data = self._client.get_json(_API, headers=_UA, params={
                            "opportunity": kind, "oppstatus": "open",
                            "per_page": _PER_PAGE, "page": page})
                    except Exception as exc:
                        print(f"[scrape] source={self.name}: {kind} p{page} skipped "
                              f"({type(exc).__name__}: {exc})")
                        break
                    rows = ((data or {}).get("data") or {}).get("data") or []
                    if not rows:
                        break
                    for raw in rows:
                        item = to_item(raw, kind)
                        if item and item.canonical_url not in seen:
                            seen.add(item.canonical_url)
                            yield item
        finally:
            if self._owns_client:
                self._client.close()
