"""Jooble job source (Wave 7) — key-gated aggregator (POST API), India-focused by default.

Jooble aggregates listings from across the web behind one free API: POST to
`jooble.org/api/<key>` with `{keywords, location, page}` and get `{totalCount, jobs: [...]}` back.
A free key (jooble.org/api/about) is required — blank → the source self-skips. Free-text `salary`
rides `valuation_amount` (grey-market worth), never an earnable reward. Fails soft per query.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobutil import norm_date, strip_html, work_mode_from
from .base import Source

_DESCRIPTION_MAX = 1800


class JoobleSource(Source):
    name = "jooble"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.jooble_key:
            print(
                f"[scrape] source={self.name}: no API key "
                f"(set JOOBLE_KEY — free at jooble.org/api/about) — skipping"
            )
            return
        url = f"https://jooble.org/api/{settings.jooble_key}"
        seen: set[str] = set()
        try:
            for keywords in settings.jooble_keywords:
                count = 0
                for page in range(1, 4):
                    if count >= settings.jooble_max_per_query:
                        break
                    body = {"keywords": keywords, "location": settings.jooble_location, "page": page}
                    try:
                        data = self._client.post_json(url, json=body)
                    except Exception as exc:  # fail soft per query
                        print(f"[scrape] source={self.name}: query '{keywords}' page {page} skipped ({type(exc).__name__}: {exc})")
                        continue
                    jobs = (data.get("jobs") or []) if isinstance(data, dict) else []
                    if not jobs:
                        break
                    for raw in jobs:
                        if count >= settings.jooble_max_per_query:
                            break
                        item = self._to_item(raw, seen)
                        if item is not None:
                            count += 1
                            yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        if not isinstance(raw, dict):
            return None
        url = (raw.get("link") or "").strip()
        title = (raw.get("title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        location = (raw.get("location") or "").strip() or None
        job_type = (raw.get("type") or "").strip()
        amount, currency, reward_text = parse_any_amount(raw.get("salary") or "")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(raw.get("snippet"), _DESCRIPTION_MAX),
            raw_tags=[t for t in (raw.get("company"), job_type) if t],
            raw_reward_text=reward_text,
            valuation_amount=amount,
            valuation_currency=currency,
            reward_rank=0,
            company=(raw.get("company") or "").strip() or None,
            location=location,
            work_mode=work_mode_from(location, title, job_type),
            posted_date=norm_date(raw.get("updated")),
        )
