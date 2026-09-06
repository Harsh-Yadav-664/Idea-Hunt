"""Remotive remote-jobs source (Wave 3) — **OFF by default**.

Remotive exposes a keyless JSON API (`https://remotive.com/api/remote-jobs?search=<q>`)
of real remote job posts with real pay strings (validated live during planning, §20).
Employment is *not* the radar's target — a salaried role isn't a thing you build and earn
from — so this source is the seed for the **future Jobs tab**, not the current opportunity
feed, and stays disabled unless `REMOTIVE_ENABLED=true`.

When enabled, a job's free-text `salary` is treated as **valuation** (grey market evidence
of what the skill is worth), never an earnable reward: it seeds `valuation_amount` with
`reward_rank=0`, exactly like other free-text money under the Wave-3 money model.
`default_category='company-job'` (→ the classifier's `company_requirement` base signal).
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from .base import Source

LIST_URL = "https://remotive.com/api/remote-jobs"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s{2,}")


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    clean = _TAG_RE.sub(" ", text.replace("</p>", "\n").replace("<p>", "\n"))
    return _WS_RE.sub(" ", html.unescape(clean)).strip()


class RemotiveSource(Source):
    name = "remotive"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.remotive_enabled:
            print(
                f"[scrape] source={self.name}: disabled "
                f"(set REMOTIVE_ENABLED=true to seed the future Jobs tab) — skipping"
            )
            return
        seen: set[str] = set()
        try:
            for query in settings.remotive_queries:
                try:
                    data = self._client.get_json(
                        LIST_URL, params={"search": query, "limit": settings.remotive_max_per_query}
                    )
                except Exception as exc:  # fail soft per query
                    print(f"[scrape] source={self.name}: query '{query}' skipped ({type(exc).__name__}: {exc})")
                    continue
                for raw in (data.get("jobs") or []) if isinstance(data, dict) else []:
                    item = self._to_item(raw, seen)
                    if item is not None:
                        yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict, seen: set[str]) -> RawItem | None:
        url = (raw.get("url") or "").strip()
        title = (raw.get("title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        body = _strip_html(raw.get("description"))[:DESCRIPTION_MAX] or None
        company = (raw.get("company_name") or "").strip()
        category = (raw.get("category") or "").strip()
        tags = [t for t in ([company, category] + list(raw.get("tags") or [])) if t]

        # Salary → valuation (grey market evidence of the skill's worth), never earnable.
        amount, currency, reward_text = parse_any_amount(raw.get("salary") or "")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=tags,
            raw_reward_text=reward_text,
            valuation_amount=amount,
            valuation_currency=currency,
            reward_rank=0,
            posted_date=raw.get("publication_date"),
        )
