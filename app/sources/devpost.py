"""Devpost hackathons source (Wave 3) — real, open, cash-prize competitions.

Devpost exposes a **keyless JSON** listing at `https://devpost.com/api/hackathons`
(the same feed its own browse page consumes), filterable by `status[]=open`. Each row
is a live hackathon with a title, a public URL, an organiser, themes (→ tags), and a
prize pool. Validated live during planning (§20): ~55 open at any time, AI/ML-heavy,
real money, always-live links.

A hackathon prize pool is a **structured earnable competition reward** — the same tier
as a Kaggle prize (`reward_rank=2`), so it outranks any title-parsed amount on a merge
and the §9 reward-first rule promotes it to `paid-bounty`. The catch is that Devpost
returns `prize_amount` as a pre-rendered HTML fragment, e.g.
`'<span data-currency-value>25,000</span><span ...>in prizes</span>'`, so we unescape it
and pull the first `data-currency-value` number out. Currency is USD (Devpost quotes
prize pools in USD). A `"Knowledge"`/no-cash hackathon parses to no amount and stays a
plain `competition`.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from .base import Source

LIST_URL = "https://devpost.com/api/hackathons"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
REWARD_RANK = 2         # dedicated prize pool > a title-parsed reward (rank 1)

# Devpost renders the prize as HTML: "<span data-currency-value>25,000</span>…in prizes".
# Pull the number attached to the data-currency-value marker (the pool total).
_PRIZE_RE = re.compile(r"data-currency-value[^>]*>\s*([\d,]+)", re.IGNORECASE)


class DevpostSource(Source):
    name = "devpost"
    default_category = "competition"
    section = "competitions"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()
        try:
            for page in range(1, settings.devpost_max_pages + 1):
                data = self._client.get_json(
                    LIST_URL,
                    params={
                        "status[]": "open",
                        "order_by": "recently-added",
                        "page": page,
                    },
                )
                rows = data.get("hackathons") if isinstance(data, dict) else None
                if not rows:
                    break  # ran off the end of the open listing
                for raw in rows:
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

        amount = _parse_prize(raw.get("prize_amount"))

        org = (raw.get("organization_name") or "").strip()
        themes = [t.get("name") for t in (raw.get("themes") or []) if isinstance(t, dict) and t.get("name")]
        tags = [t for t in ([org] + themes) if t]

        body = (raw.get("tagline") or "").strip() or None
        if body:
            body = body[:DESCRIPTION_MAX]

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=tags,
            raw_reward_text=raw.get("prize_amount") if amount is not None else None,
            reward_amount=amount,
            reward_currency="USD" if amount is not None else None,
            reward_rank=REWARD_RANK if amount is not None else 0,
            posted_date=raw.get("submission_period_dates"),
        )


def _parse_prize(prize_html: str | None) -> float | None:
    """Pull the prize-pool total out of Devpost's HTML `prize_amount` fragment."""
    if not prize_html:
        return None
    m = _PRIZE_RE.search(html.unescape(prize_html))
    if not m:
        return None
    try:
        amount = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return amount if amount > 0 else None
