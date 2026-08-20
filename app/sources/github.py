"""GitHub Search API source (Phase 1).

Searches public issues by label (`bounty`, `help wanted`, …), one query per label,
and yields them as RawItems. Reward is parsed roughly from the title/labels.

Category is left at the source default (`opensource`); the reward-first override
that promotes bounty issues to `paid-bounty` is Phase 4 (§9). `canonical_url` is the
issue's `html_url`, which already equals §8's constructed form for GitHub issues.
"""

from __future__ import annotations

from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_reward
from .base import Source

SEARCH_URL = "https://api.github.com/search/issues"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description


class GitHubSource(Source):
    name = "github"
    default_category = "opensource"

    def __init__(self, client: RateLimitedClient | None = None):
        # Own the client if none is injected, so we can close it after fetching.
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def _headers(self) -> dict:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if settings.github_token:
            headers["Authorization"] = f"Bearer {settings.github_token}"
        return headers

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()  # avoid yielding the same issue twice across label queries
        try:
            for label in settings.github_labels:
                query = f'label:"{label}" state:open type:issue'
                data = self._client.get_json(
                    SEARCH_URL,
                    headers=self._headers(),
                    params={
                        "q": query,
                        "per_page": min(settings.github_max_per_label, 100),
                        "sort": "created",
                        "order": "desc",
                    },
                )
                for raw in data.get("items", []):
                    if "pull_request" in raw:  # search returns PRs too; we only want issues
                        continue
                    url = raw.get("html_url")
                    if not url or url in seen:
                        continue
                    seen.add(url)
                    yield self._to_item(raw)
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, raw: dict) -> RawItem:
        title = (raw.get("title") or "").strip()
        labels = [lbl.get("name", "") for lbl in raw.get("labels", []) if lbl.get("name")]
        amount, currency, reward_text = parse_reward(title, *labels)

        body = raw.get("body") or None
        if body:
            body = body[:DESCRIPTION_MAX]

        url = raw["html_url"]
        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=labels,
            raw_reward_text=reward_text,
            reward_amount=amount,
            reward_currency=currency,
            # Reward was *parsed* from free-text title/labels, not a structured field —
            # the least reliable tier (§8 step 2). rank 1 only when we actually found one;
            # a future source with a real reward field would use a higher rank and win merges.
            reward_rank=1 if amount is not None else 0,
            posted_date=raw.get("created_at"),
        )
