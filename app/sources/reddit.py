"""Reddit market-demand source (re-scope Phase 3) — a feed of real build *requests*
(r/forhire "[Hiring] build an n8n workflow — $100", r/automation "need someone to…"),
not GitHub issues.

Uses Reddit's **OAuth** API (`https://oauth.reddit.com`), not the anonymous
`www.reddit.com/…/.json` endpoint. The anonymous endpoint is no longer dependable:
Reddit's edge IP-blocks it with a 403 after only a handful of requests regardless of
User-Agent, which is exactly the flaky/dead behaviour this project forbids. App-only
OAuth (a free "script" app → client id + secret, `grant_type=client_credentials`) is
the supported path and gives a reliable 100 req/min with no edge-blocking, with no user
password involved. Credentials are optional at the process level: with either half blank
the source prints a one-line notice and yields nothing (like Kaggle), so a run without
Reddit creds still works and is never polluted by 403s.

The `new` listing keeps every permalink live (no dead 404s). Signal/domain tagging and
the quality gate are NOT done here — that's the classifier's job in the pipeline seam.
This source only normalises Reddit's shape into a RawItem and parses any reward from the
title/body/flair; the classifier then drops "[For Hire] logo design" as off-scope.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

import httpx

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_reward
from .base import Source

REDDIT_WEB = "https://www.reddit.com"
OAUTH_API = "https://oauth.reddit.com"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description


class RedditSource(Source):
    name = "reddit"
    default_category = "freelance-gig"   # base signal build_request; classifier refines

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def _get_token(self) -> str | None:
        """App-only OAuth token via client_credentials (no user password). One call per run;
        returns None (with a printed reason) on any failure so fetch() can skip cleanly."""
        try:
            resp = httpx.post(
                TOKEN_URL,
                data={"grant_type": "client_credentials"},
                auth=(settings.reddit_client_id, settings.reddit_client_secret),
                headers={"User-Agent": settings.reddit_user_agent},
                timeout=30.0,
            )
        except httpx.HTTPError as exc:
            print(f"[scrape] source={self.name}: token request failed ({type(exc).__name__}: {exc})")
            return None
        if resp.status_code != 200:
            print(f"[scrape] source={self.name}: token request returned {resp.status_code} — skipping")
            return None
        return resp.json().get("access_token")

    def fetch(self) -> Iterator[RawItem]:
        if not (settings.reddit_client_id and settings.reddit_client_secret):
            print(
                f"[scrape] source={self.name}: no OAuth credentials "
                f"(set REDDIT_CLIENT_ID/REDDIT_CLIENT_SECRET in .env) — skipping"
            )
            return
        token = self._get_token()
        if not token:
            return

        # bearer token + descriptive UA on every OAuth-API request.
        headers = {
            "Authorization": f"bearer {token}",
            "User-Agent": settings.reddit_user_agent,
            "Accept": "application/json",
        }
        try:
            for sub in settings.reddit_subreddits:
                url = f"{OAUTH_API}/r/{sub}/{settings.reddit_listing}"
                data = self._client.get_json(
                    url,
                    headers=headers,
                    params={"limit": settings.reddit_max_per_sub, "raw_json": 1},
                )
                children = (data.get("data") or {}).get("children") or []
                for child in children:
                    item = self._to_item(child.get("data") or {})
                    if item is not None:
                        yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, post: dict) -> RawItem | None:
        if post.get("stickied") or post.get("over_18"):
            return None  # pinned mod posts / NSFW are never build opportunities
        permalink = post.get("permalink")
        title = (post.get("title") or "").strip()
        if not permalink or not title:
            return None
        url = REDDIT_WEB + permalink

        body = post.get("selftext") or None
        if body:
            body = body[:DESCRIPTION_MAX]

        flair = post.get("link_flair_text")
        tags = [t for t in (post.get("subreddit"), flair) if t]

        amount, currency, reward_text = parse_reward(title, body or "", flair or "")

        created = post.get("created_utc")
        posted = None
        if isinstance(created, (int, float)):
            posted = datetime.fromtimestamp(created, tz=timezone.utc).isoformat(timespec="seconds")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=tags,
            raw_reward_text=reward_text,
            reward_amount=amount,
            reward_currency=currency,
            # Reward parsed from free text → least-reliable tier, same as GitHub (§8 step 2).
            reward_rank=1 if amount is not None else 0,
            posted_date=posted,
        )
