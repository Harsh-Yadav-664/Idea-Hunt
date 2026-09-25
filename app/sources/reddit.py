"""Reddit market-demand source (re-scope Phase 3, Wave 3) — a feed of real build
*requests* (r/forhire "[Hiring] build an n8n workflow — $100", r/automation "need
someone to…"), not GitHub issues.

**No API, no OAuth, no app registration.** Reddit publishes a public Atom feed for
every listing at `https://www.reddit.com/r/<sub>/<listing>.rss`. That endpoint is served
from Reddit's CDN and — unlike the anonymous `.json` API, which 403-blocks after a few
calls — stays reachable as long as we send a descriptive, non-default `User-Agent` and
poll politely (the pipeline's global request delay handles the pacing). Each sub is
fetched independently and fails soft: a 403/404/429 on one sub yields nothing for it and
never aborts the run, so a flaky sub can't produce dead links or kill the scan.

Per the Wave-3 money model, a bare "$100" in a Reddit title/body is **not** a trustworthy
earnable reward — the poster may be quoting what a finished tool *sold* for, or a budget
that's already spoken for. So free-text money seeds `valuation_amount` (grey market
evidence, `reward_rank=0`); the Phase-8 AI decides earnable-vs-valuation later. Signal/
domain tagging and the quality gate are the classifier's job in the pipeline seam — this
source only normalises Reddit's Atom shape into RawItems.
"""

from __future__ import annotations

import html
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import datetime, timezone

import httpx

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from .base import Source

REDDIT_WEB = "https://www.reddit.com"
# Anonymous RSS has a small per-IP budget; pace subs well apart so a scan doesn't exhaust it mid-way.
_REDDIT_MIN_DELAY = 5.0
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
_NS = {"atom": "http://www.w3.org/2005/Atom"}
_TAG_RE = re.compile(r"<[^>]+>")


def _text(html_body: str | None) -> str:
    """Reddit's <content> is escaped HTML — flatten it to plain text for the description."""
    if not html_body:
        return ""
    t = html_body.replace("</p>", "\n").replace("<p>", "\n")
    t = _TAG_RE.sub("", t)
    return html.unescape(t).strip()


class RedditSource(Source):
    name = "reddit"
    default_category = "freelance-gig"   # base signal build_request; classifier refines

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(max(settings.request_delay_seconds, _REDDIT_MIN_DELAY))
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()  # dedup permalinks across subs (crossposts, multireddits)
        headers = {
            "User-Agent": settings.reddit_user_agent,
            "Accept": "application/atom+xml",
        }
        try:
            for sub in settings.reddit_subreddits:
                url = f"{REDDIT_WEB}/r/{sub}/{settings.reddit_listing}.rss"
                # get_text returns "" on 401/403/404/410 (fail-soft) and retries 429/5xx.
                # A persistent 429 after those retries still raises, though — and Reddit
                # throttles by IP, so once one sub is limited the rest will be too. Catch it,
                # never abort the run (the documented contract), and stop hammering the others.
                try:
                    body = self._client.get_text(
                        url, headers=headers, params={"limit": settings.reddit_max_per_sub}
                    )
                except httpx.HTTPStatusError as exc:
                    print(f"[reddit] throttled at r/{sub} (HTTP {exc.response.status_code}); "
                          f"skipping Reddit this scan", file=sys.stderr)
                    return
                except httpx.HTTPError as exc:  # transient network error on this sub — skip it
                    print(f"[reddit] r/{sub} fetch failed ({type(exc).__name__}); skipping",
                          file=sys.stderr)
                    continue
                if not body:
                    continue
                try:
                    root = ET.fromstring(body)
                except ET.ParseError:
                    continue  # malformed feed for this sub — skip it, keep the others
                count = 0
                for entry in root.findall("atom:entry", _NS):
                    if count >= settings.reddit_max_per_sub:
                        break
                    item = self._to_item(entry, sub, seen)
                    if item is not None:
                        count += 1
                        yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, entry: ET.Element, sub: str, seen: set[str]) -> RawItem | None:
        link_el = entry.find("atom:link", _NS)
        url = (link_el.get("href") if link_el is not None else "") or ""
        url = url.replace("://old.reddit.com/", "://www.reddit.com/")  # one identity per post, whichever host served it
        title = (self._el_text(entry, "atom:title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        body = _text(self._el_text(entry, "atom:content"))[:DESCRIPTION_MAX] or None

        author_el = entry.find("atom:author/atom:name", _NS)
        author = (author_el.text or "").strip() if author_el is not None else ""
        tags = [t for t in (f"r/{sub}", author) if t]

        # Free-text money → valuation (grey), never an earnable reward (Wave-3 money model).
        amount, currency, reward_text = parse_any_amount(title, body or "")

        posted = self._el_text(entry, "atom:published") or self._el_text(entry, "atom:updated")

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
            reward_rank=0,   # free-text amount is market evidence, not a confirmed reward
            posted_date=posted or None,
        )

    @staticmethod
    def _el_text(el: ET.Element, tag: str) -> str | None:
        child = el.find(tag, _NS)
        if child is not None and child.text:
            return child.text.strip()
        return None
