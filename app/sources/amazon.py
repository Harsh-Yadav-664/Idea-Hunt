"""Amazon Jobs (Wave 10) — amazon.jobs public search JSON, keyless, India-filtered.

`https://www.amazon.jobs/en/search.json?base_query=<q>&normalized_country_code[]=IND&sort=recent`
returns Amazon / AWS / Audible India roles with posting date and qualifications. Senior / manager roles
are dropped by the shared picker; early-career titles and the newest postings are kept first.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobpick import pick
from ._jobutil import strip_html, work_mode_from
from .base import Source

_API = "https://www.amazon.jobs/en/search.json"
_BASE = "https://www.amazon.jobs"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
       "Accept": "application/json"}


def _date(text: str | None) -> str | None:
    try:
        return datetime.strptime((text or "").strip(), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def to_item(j: dict) -> RawItem | None:
    if not isinstance(j, dict) or not j.get("title") or not j.get("job_path"):
        return None
    loc = j.get("normalized_location") or j.get("location") or "India"
    quals = strip_html(j.get("basic_qualifications"), 700) or ""
    short = strip_html(j.get("description_short") or j.get("description"), 900) or ""
    sched = j.get("job_schedule_type") or ""
    desc = (f"{sched.title()}. " if sched else "") + short + (f" Basic qualifications: {quals}" if quals else "")
    return RawItem(
        source_name="amazon", source_url=_BASE + j["job_path"], canonical_url=_BASE + j["job_path"],
        title=j["title"].strip(), default_category="company-job", section="jobs",
        # company_name is the legal entity ("ADCI - Tamil Nadu", "Amazon Dev Center India - Hyderabad"):
        # normalize so the same role in several cities collapses into one card.
        description=desc[:1800], company="AWS" if "web services" in (j.get("company_name") or "").lower()
        else "Amazon", location=loc,
        work_mode=work_mode_from(loc, j.get("title")) or "onsite", posted_date=_date(j.get("posted_date")),
        raw_tags=[t for t in (j.get("job_category"), j.get("business_category")) if t],
    )


class AmazonSource(Source):
    name = "amazon"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.amazon_enabled:
            return
        pool: dict[str, RawItem] = {}
        try:
            for q in settings.amazon_queries:
                try:
                    data = self._client.get_json(_API, headers=_UA, params={
                        "base_query": q, "normalized_country_code[]": "IND", "result_limit": 50,
                        "sort": "recent", "offset": 0})
                except Exception as exc:
                    print(f"[scrape] source={self.name}: query {q!r} skipped ({type(exc).__name__}: {exc})")
                    continue
                for j in (data or {}).get("jobs") or []:
                    item = to_item(j)
                    if item and item.canonical_url not in pool:
                        pool[item.canonical_url] = item
        finally:
            if self._owns_client:
                self._client.close()
        yield from pick(list(pool.values()), settings.amazon_max_items)
