"""Himalayas job source (Wave 7) — keyless remote-jobs JSON API at `himalayas.app/jobs/api`.

Himalayas is a large remote-only board with a public, no-auth JSON endpoint. Its exact field names
have shifted over time, so parsing here is deliberately defensive: several key spellings are tried
for the apply URL, company, and dates, and anything without a URL + title is dropped. Every posting
is remote, so work_mode is "remote". Fails soft on any error or unexpected shape — no dead rows.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import norm_date, strip_html
from .base import Source

_API_URL = "https://himalayas.app/jobs/api"
_DESCRIPTION_MAX = 1800


def _first(raw: dict, *keys: str) -> str:
    """First non-empty string among the given keys (tolerates the API's shifting field names)."""
    for k in keys:
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


class HimalayasSource(Source):
    name = "himalayas"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        try:
            data = self._client.get_json(_API_URL, params={"limit": settings.himalayas_max_items})
        except Exception as exc:  # fail soft — yield nothing
            print(f"[scrape] source={self.name}: skipped ({type(exc).__name__}: {exc})")
            return
        finally:
            if self._owns_client:
                self._client.close()

        jobs = []
        if isinstance(data, dict):
            jobs = data.get("jobs") or data.get("data") or data.get("results") or []
        elif isinstance(data, list):
            jobs = data
        seen: set[str] = set()
        count = 0
        for raw in jobs:
            if count >= settings.himalayas_max_items:
                break
            item = self._to_item(raw, seen)
            if item is not None:
                count += 1
                yield item

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        if not isinstance(raw, dict):
            return None
        url = _first(raw, "applicationLink", "url", "applyUrl", "guid", "link")
        title = _first(raw, "title", "name")
        if not url or not title or url in seen:
            return None
        seen.add(url)

        company = _first(raw, "companyName", "company_name", "company") or None
        restrictions = raw.get("locationRestrictions")
        if isinstance(restrictions, list):
            location = ", ".join(str(r) for r in restrictions if r) or None
        else:
            location = _first(raw, "location") or None
        seniority = raw.get("seniority") if isinstance(raw.get("seniority"), list) else []
        cats = raw.get("categories") if isinstance(raw.get("categories"), list) else []

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(_first(raw, "description", "excerpt"), _DESCRIPTION_MAX),
            raw_tags=[str(t) for t in (seniority + cats) if t],
            company=company,
            location=location or "Remote",
            work_mode="remote",
            posted_date=norm_date(_first(raw, "pubDate", "publishedDate", "datePosted", "createdAt")),
        )
