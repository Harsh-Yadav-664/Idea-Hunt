"""Kaggle competitions source (Phase 5) — the third feed onto the same funnel.

Hits Kaggle's public API directly (PRD §5/§6: "for sources with their own clean
public API … hit those APIs directly"): `GET /api/v1/competitions/list`, HTTP Basic
auth with the username + key from a downloaded `kaggle.json`. Each competition becomes
one RawItem with `default_category = "competition"`.

Nothing here is new architecturally — a competition with a cash prize (`reward` like
`"$25,000"`) parses into `reward_amount`/`reward_currency`, gets priced in the pipeline
seam, and the §9 reward-first rule promotes it to `paid-bounty`; a `"Knowledge"` /
`"Swag"` competition parses to no amount and stays `competition`. Because the prize is a
*dedicated field* (not scraped from a title), its reward outranks GitHub's title-parse
(`reward_rank = 2` vs 1) and would win a cross-source merge.

Credentials are optional at the process level: with either half blank the source prints
a one-line notice and yields nothing, so a GitHub-only run isn't polluted by a 401.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_reward
from .base import Source

LIST_URL = "https://www.kaggle.com/api/v1/competitions/list"
KAGGLE_WEB = "https://www.kaggle.com"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
REWARD_RANK = 2         # dedicated prize field > GitHub's title-parsed reward (rank 1)


class KaggleSource(Source):
    name = "kaggle"
    default_category = "competition"
    section = "competitions"

    def __init__(
        self,
        client: RateLimitedClient | None = None,
        username: str | None = None,
        key: str | None = None,
    ):
        # Credentials fall back to config, but stay injectable so tests need no real .env.
        self._username = settings.kaggle_username if username is None else username
        self._key = settings.kaggle_key if key is None else key
        # Own the client if none is injected, so we can close it after fetching.
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def _auth_headers(self) -> dict:
        token = base64.b64encode(f"{self._username}:{self._key}".encode()).decode()
        return {"Authorization": f"Basic {token}", "Accept": "application/json"}

    def fetch(self) -> Iterator[RawItem]:
        if not (self._username and self._key):
            print(
                f"[scrape] source={self.name}: no credentials "
                f"(set KAGGLE_USERNAME/KAGGLE_KEY in .env) — skipping"
            )
            return

        try:
            for page in range(1, settings.kaggle_max_pages + 1):
                data = self._client.get_json(
                    LIST_URL, headers=self._auth_headers(), params={"page": page}
                )
                # The endpoint returns a bare JSON array; tolerate a wrapped shape too.
                rows = data if isinstance(data, list) else (data.get("competitions") or [])
                if not rows:
                    break  # ran off the end of the listing
                for raw in rows:
                    item = self._to_item(raw)
                    if item is not None:  # skip anything we can't give a stable identity
                        yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict) -> RawItem | None:
        # `ref` is Kaggle's stable competition identifier; `url` may already be absolute.
        ref = raw.get("ref")
        url = raw.get("url")
        if not url and isinstance(ref, str) and ref.startswith("http"):
            url = ref
        if not url and ref:
            url = f"{KAGGLE_WEB}/competitions/{ref}"
        if not url:
            return None  # no identity → can't dedup it; drop rather than guess

        title = (raw.get("title") or "").strip()
        reward_text = raw.get("reward")
        amount, currency, _ = parse_reward(reward_text or "")

        body = raw.get("description") or None
        if body:
            body = body[:DESCRIPTION_MAX]

        tags = [
            (t.get("name") if isinstance(t, dict) else str(t))
            for t in (raw.get("tags") or [])
        ]
        tags = [t for t in tags if t]

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title or ref or url,
            default_category=self.default_category,
            description=body,
            raw_tags=tags,
            raw_reward_text=reward_text,
            reward_amount=amount,
            reward_currency=currency,
            reward_rank=REWARD_RANK if amount is not None else 0,
            posted_date=raw.get("enabledDate"),
        )
