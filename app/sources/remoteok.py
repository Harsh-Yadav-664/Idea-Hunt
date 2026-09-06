"""RemoteOK job source (Wave 7) — keyless JSON API at `https://remoteok.com/api`.

Returns a JSON array of remote tech jobs; the first element is a legal/metadata notice (no
`position`), which we skip. Every posting is remote by construction, so work_mode is "remote".
A salary figure (salary_min/max, USD) rides `valuation_amount` — grey-market evidence of worth,
never an earnable reward. Runs only in a jobs-section scan (it's in JOB_SOURCES), so it never
touches an Ideas scan; fails soft if RemoteOK blocks the request (no dead rows).
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobutil import norm_date, strip_html
from .base import Source

_API_URL = "https://remoteok.com/api"
_DESCRIPTION_MAX = 1800


class RemoteOKSource(Source):
    name = "remoteok"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        try:
            data = self._client.get_json(_API_URL)
        except Exception as exc:  # blocked / transient — fail soft, yield nothing
            print(f"[scrape] source={self.name}: skipped ({type(exc).__name__}: {exc})")
            return
        finally:
            if self._owns_client:
                self._client.close()

        rows = data if isinstance(data, list) else []
        seen: set[str] = set()
        count = 0
        for raw in rows:
            if count >= settings.remoteok_max_items:
                break
            if not isinstance(raw, dict) or not raw.get("position"):
                continue  # skips the leading legal/metadata element
            item = self._to_item(raw, seen)
            if item is not None:
                count += 1
                yield item

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        url = (raw.get("url") or "").strip()
        title = (raw.get("position") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        smin, smax = raw.get("salary_min"), raw.get("salary_max")
        comp = f"${smin} - ${smax}" if smin else ""
        amount, currency, reward_text = parse_any_amount(comp)
        tags = [t for t in (raw.get("tags") or []) if isinstance(t, str)]

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=strip_html(raw.get("description"), _DESCRIPTION_MAX),
            raw_tags=[raw.get("company")] + tags if raw.get("company") else tags,
            raw_reward_text=reward_text,
            valuation_amount=amount,
            valuation_currency=currency,
            reward_rank=0,
            company=(raw.get("company") or "").strip() or None,
            location=(raw.get("location") or "").strip() or "Remote",
            work_mode="remote",
            posted_date=norm_date(raw.get("date")),
        )
