"""Arbeitnow job source (Wave 7) — keyless JSON API at `arbeitnow.com/api/job-board-api`.

A free, no-auth job board (EU-heavy but with many remote-worldwide roles). Response is
`{data: [...], links, meta}`; each job carries `remote` (bool), `job_types`, `tags`, an absolute
`url`, and a unix `created_at`. Remote roles are tagged work_mode="remote", others inferred from the
location. Salary is rarely present; when a figure appears in the text it rides valuation. Fetches a
bounded number of pages so one source can't dominate the scan. Fails soft on any error.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobutil import epoch_to_iso, strip_html, work_mode_from
from .base import Source

_API_URL = "https://www.arbeitnow.com/api/job-board-api"
_DESCRIPTION_MAX = 1800


class ArbeitnowSource(Source):
    name = "arbeitnow"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()
        emitted = 0
        try:
            for page in range(1, settings.arbeitnow_max_pages + 1):
                try:
                    data = self._client.get_json(_API_URL, params={"page": page})
                except Exception as exc:  # fail soft per page
                    print(f"[scrape] source={self.name}: page {page} skipped ({type(exc).__name__}: {exc})")
                    break
                jobs = (data.get("data") or []) if isinstance(data, dict) else []
                if not jobs:
                    break
                for raw in jobs:
                    if emitted >= settings.arbeitnow_max_items:
                        return
                    item = self._to_item(raw, seen)
                    if item is not None:
                        emitted += 1
                        yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        if not isinstance(raw, dict):
            return None
        url = (raw.get("url") or "").strip()
        title = (raw.get("title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        location = (raw.get("location") or "").strip() or None
        is_remote = bool(raw.get("remote"))
        tags = [t for t in (raw.get("tags") or []) if isinstance(t, str)]
        job_types = [t for t in (raw.get("job_types") or []) if isinstance(t, str)]
        amount, currency, reward_text = parse_any_amount(raw.get("salary") or "")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(raw.get("description"), _DESCRIPTION_MAX),
            raw_tags=([raw.get("company_name")] if raw.get("company_name") else []) + tags + job_types,
            raw_reward_text=reward_text,
            valuation_amount=amount,
            valuation_currency=currency,
            reward_rank=0,
            company=(raw.get("company_name") or "").strip() or None,
            location=location or ("Remote" if is_remote else None),
            work_mode="remote" if is_remote else work_mode_from(location, " ".join(job_types)),
            posted_date=epoch_to_iso(raw.get("created_at")),
        )
