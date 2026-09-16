"""Adzuna job source (Wave 7) — key-gated aggregator, India-focused by default.

Adzuna aggregates listings from many boards (including Indeed-style coverage) behind one free API
(`api.adzuna.com/v1/api/jobs/<country>/search/<page>`). It needs a free `app_id` + `app_key`
(adzuna.com/developer) — both blank → the source self-skips cleanly, so a no-key scan still works
off the keyless sources. Country defaults to `in` (India), matching the placement search. Structured
salary numbers ride `valuation_amount` (INR for /in/) as grey-market worth, never an earnable reward.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import norm_date, strip_html, work_mode_from
from .base import Source

_DESCRIPTION_MAX = 1800
# Adzuna quotes salaries in the country's own currency; we scan /in/ by default.
_COUNTRY_CCY = {"in": "INR", "gb": "GBP", "us": "USD", "de": "EUR", "fr": "EUR"}


class AdzunaSource(Source):
    name = "adzuna"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not (settings.adzuna_app_id and settings.adzuna_app_key):
            print(
                f"[scrape] source={self.name}: no API credentials "
                f"(set ADZUNA_APP_ID and ADZUNA_APP_KEY — free at adzuna.com/developer) — skipping"
            )
            return
        country = settings.adzuna_country
        ccy = _COUNTRY_CCY.get(country, "USD")
        common = {
            "app_id": settings.adzuna_app_id,
            "app_key": settings.adzuna_app_key,
            "results_per_page": settings.adzuna_results_per_page,
            "max_days_old": settings.adzuna_max_days_old,
            "content-type": "application/json",
        }
        seen: set[str] = set()
        try:
            for query in settings.adzuna_queries:
                for page in range(1, 4):
                    base = f"https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
                    try:
                        data = self._client.get_json(base, params={**common, "what": query})
                    except Exception as exc:  # fail soft per query
                        print(f"[scrape] source={self.name}: query '{query}' page {page} skipped ({type(exc).__name__}: {exc})")
                        continue
                    results = (data.get("results") or []) if isinstance(data, dict) else []
                    if not results:
                        break
                    for raw in results:
                        item = self._to_item(raw, ccy, seen)
                        if item is not None:
                            yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict, ccy: str, seen: set[str]) -> RawItem | None:
        if not isinstance(raw, dict):
            return None
        url = (raw.get("redirect_url") or "").strip()
        title = (raw.get("title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        company = ((raw.get("company") or {}).get("display_name") or "").strip() or None
        location = ((raw.get("location") or {}).get("display_name") or "").strip() or None
        contract = (raw.get("contract_time") or "").strip()  # full_time / part_time
        category = ((raw.get("category") or {}).get("label") or "").strip()
        smin = raw.get("salary_min")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(raw.get("description"), _DESCRIPTION_MAX),
            raw_tags=[t for t in (category, contract) if t],
            raw_reward_text=(f"{ccy} {smin:g}" if isinstance(smin, (int, float)) and smin else None),
            valuation_amount=float(smin) if isinstance(smin, (int, float)) and smin else None,
            valuation_currency=ccy if isinstance(smin, (int, float)) and smin else None,
            reward_rank=0,
            company=company,
            location=location,
            work_mode=work_mode_from(location, title, contract),
            posted_date=norm_date(raw.get("created")),
        )
