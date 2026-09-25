"""Superteam Earn source (Wave 9) — paid dev/design bounties and projects, keyless public API.

Direct tasks: read the brief, build it, submit — no bidding, no client interview. The sponsor pays a
fixed reward in a USD stablecoin (USDC/USDT/USDG), which is an earnable reward. The listing feed has no
description, so the top few kept listings get one detail fetch (fail-soft). Only build-type work is kept
(video / tweet / translation / meme content bounties are dropped).
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import norm_date, strip_html
from .base import Source

_LIST = "https://earn.superteam.fun/api/listings/"
_DETAIL = "https://earn.superteam.fun/api/listings/details/"
_PAGE = "https://earn.superteam.fun/listing/"
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
       "Accept": "application/json"}
_STABLE = {"USDC", "USDT", "USDG", "USD", "PYUSD", "DAI"}
_BUILD_RE = re.compile(
    r"\b(build|develop|website|web app|landing page|app|bot|agent|ai|script|dashboard|tool|api|code|"
    r"frontend|backend|integration|automation|scraper|plugin|extension|mvp|hackathon|sdk|cli|"
    r"design|ui|ux|prototype)\b", re.IGNORECASE)
_CONTENT_RE = re.compile(
    r"\b(video|tweet|thread|meme|translat\w+|social media|podcast|article|blog|infographic|animation|"
    r"ambassador|quiz|survey)\b", re.IGNORECASE)


def to_item(raw: dict, description: str | None = None) -> RawItem | None:
    """One listing dict → RawItem, or None when not a paid build task (pure; unit-tested)."""
    if not isinstance(raw, dict) or not raw.get("title") or not raw.get("slug"):
        return None
    if (raw.get("status") or "OPEN").upper() != "OPEN" or raw.get("isWinnersAnnounced"):
        return None
    title = raw["title"].strip()
    if _CONTENT_RE.search(title) or not _BUILD_RE.search(title):
        return None
    token = (raw.get("token") or "").upper()
    amount = raw.get("rewardAmount")
    if token not in _STABLE or not amount or amount < settings.superteam_min_usd:
        return None
    sponsor = (raw.get("sponsor") or {}).get("name") or "a sponsor"
    kind = "bounty" if raw.get("type") == "bounty" else "project"
    submissions = (raw.get("_count") or {}).get("Submission") or (raw.get("_count") or {}).get("Comments") or 0
    head = (f"Superteam Earn {kind} from {sponsor}: fixed reward ${int(amount):,} ({token}). "
            f"Build it and submit - no bidding. {submissions} submissions so far. ")
    desc = head + (strip_html(description, 1500) if description else "")
    url = _PAGE + raw["slug"]
    return RawItem(
        source_name="superteam", source_url=url, canonical_url=url, title=title,
        default_category="freelance-gig" if kind == "project" else "opensource",
        description=desc[:1900], raw_tags=[kind, sponsor],
        raw_reward_text=f"${int(amount):,} {token}", reward_amount=float(amount), reward_currency="USD",
        reward_rank=2, application_deadline=norm_date(raw.get("deadline")),
    )


class SuperteamSource(Source):
    name = "superteam"
    default_category = "freelance-gig"
    section = "ideas"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.superteam_enabled:
            return
        seen: set[str] = set()
        kept = 0
        try:
            for kind in ("bounty", "project"):
                try:
                    rows = self._client.get_json(_LIST, headers=_UA, params={
                        "type": kind, "take": settings.superteam_max_items, "status": "open"})
                except Exception as exc:
                    print(f"[scrape] source={self.name}: {kind} skipped ({type(exc).__name__}: {exc})")
                    continue
                for raw in rows if isinstance(rows, list) else []:
                    if kept >= settings.superteam_max_items:
                        break
                    if to_item(raw) is None or raw["slug"] in seen:
                        continue
                    seen.add(raw["slug"])
                    description = None
                    try:
                        detail = self._client.get_json(_DETAIL + raw["slug"], headers=_UA)
                        description = (detail or {}).get("description")
                    except Exception:
                        pass  # the title + reward alone are enough to list it
                    item = to_item(raw, description)
                    if item:
                        kept += 1
                        yield item
        finally:
            if self._owns_client:
                self._client.close()
