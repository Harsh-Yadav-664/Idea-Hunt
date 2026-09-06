"""The Muse job source (Wave 7) — keyless JSON API at `themuse.com/api/public/jobs`.

The Muse is ideal for a new-grad search because it exposes an explicit **experience level** filter:
we request `level=Entry Level` so the API returns entry-level roles only — exactly the eligibility
the Jobs tab wants, before any LLM spend. Response is `{page, page_count, results: [...]}`; each
result has company, a list of locations, a `refs.landing_page` apply URL, and an HTML `contents`
body. We page through a bounded number of pages and can bias toward software categories. Keyless
(The Muse recommends an API key for higher limits, but the public endpoint works without one).
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import norm_date, strip_html, work_mode_from
from .base import Source

_API_URL = "https://www.themuse.com/api/public/jobs"
_DESCRIPTION_MAX = 1800


class TheMuseSource(Source):
    name = "themuse"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()
        emitted = 0
        # The public endpoint filters by experience level and (optionally) category server-side —
        # httpx repeats a list-valued param, so multiple categories become category=A&category=B.
        params: dict = {"level": "Entry Level", "page": 0}
        if settings.themuse_categories:
            params["category"] = settings.themuse_categories
        try:
            for page in range(settings.themuse_max_pages):
                params["page"] = page
                try:
                    data = self._client.get_json(_API_URL, params=params)
                except Exception as exc:  # fail soft per page
                    print(f"[scrape] source={self.name}: page {page} skipped ({type(exc).__name__}: {exc})")
                    break
                results = (data.get("results") or []) if isinstance(data, dict) else []
                if not results:
                    break
                for raw in results:
                    if emitted >= settings.themuse_max_items:
                        return
                    item = self._to_item(raw, seen)
                    if item is not None:
                        emitted += 1
                        yield item
                if page + 1 >= (data.get("page_count") or 1):
                    break
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        if not isinstance(raw, dict):
            return None
        url = ((raw.get("refs") or {}).get("landing_page") or "").strip()
        title = (raw.get("name") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        company = ((raw.get("company") or {}).get("name") or "").strip() or None
        locs = [(l.get("name") or "").strip() for l in (raw.get("locations") or []) if isinstance(l, dict)]
        locs_str = ", ".join(l for l in locs if l)
        low = locs_str.lower()
        mode = "remote" if ("remote" in low or "flexible" in low) else work_mode_from(locs_str)
        levels = [(lv.get("name") or "") for lv in (raw.get("levels") or []) if isinstance(lv, dict)]
        cats = [(c.get("name") or "") for c in (raw.get("categories") or []) if isinstance(c, dict)]

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(raw.get("contents"), _DESCRIPTION_MAX),
            raw_tags=[t for t in (levels + cats) if t],
            company=company,
            location=locs_str or None,
            work_mode=mode,
            posted_date=norm_date(raw.get("publication_date")),
        )
