"""Upwork freelance-gig source (Wave 4) — via the Obscura headless bridge, **OFF by default**.

Upwork's public RSS feeds are dead — `upwork.com/ab/feed/jobs/rss` → 410 and the newer
`/nx/jobs/search/rss` → 403 (Cloudflare). So this source renders the JS search page through
Obscura (`app/headless.render`, stealth mode past Cloudflare) and parses the settled DOM for
job cards. It stays disabled unless `UPWORK_ENABLED=true`, and even then self-skips cleanly
when no Obscura binary is present — the bridge returns "" and we yield nothing, so a scan
never breaks and no dead links land.

Money model (Wave-3 consistent): a gig's free-text budget is **valuation** (grey market
evidence of what the work is worth), never an earnable reward — it seeds `valuation_amount`
with `reward_rank=0`. The AI pass turns the raw gig into a generalizable build-this idea and
decides what's actually earnable. Section stays the default `ideas` (a gig is a thing to build).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from html.parser import HTMLParser
from urllib.parse import urlencode

from .. import headless
from ..config import settings
from ..models import RawItem
from ..rewards import parse_any_amount
from .base import Source

# JS-rendered search results (the RSS feeds this source used to read are gone).
_SEARCH_URL = "https://www.upwork.com/nx/search/jobs/"
_JOB_BASE = "https://www.upwork.com"
_DESCRIPTION_MAX = 1800
_WS_RE = re.compile(r"\s{2,}")

# Each query spawns a headless browser (seconds-slow), and the whole source runs in ONE
# Phase-1 fetch worker, so its queries are sequential. Bound the browser spawns per scan so
# Upwork can't dominate the "slowest single source" wall-clock; truncation is logged, not silent.
_SOFT_QUERY_CEILING = 5

# HTML entities are decoded by HTMLParser (convert_charrefs); we only collapse whitespace.
_HTML_UNSAFE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


class _JobTileParser(HTMLParser):
    """Extract Upwork job cards from rendered search HTML.

    Upwork wraps each result in a tile element (`data-test="JobTile"` / `class="job-tile"`).
    We walk the tile, capturing the first `/jobs/…` anchor (title + url) and the tile's text
    (for budget + snippet). Void elements are not depth-counted, so the tile closes on its own
    end tag rather than being held open forever by an `<img>`. If no tiles are recognised (Upwork
    reshuffles its markup often), the caller falls back to bare job anchors.
    """

    _VOID = frozenset(
        {"area", "base", "br", "col", "embed", "hr", "img", "input",
         "link", "meta", "param", "source", "track", "wbr"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tiles: list[dict] = []          # {"href": str|None, "title": str, "text": str}
        self.anchors: list[tuple[str, str]] = []  # (href, title) — document-order fallback
        self._in_tile = False
        self._depth = 0
        self._cur: dict | None = None
        self._title_parts: list[str] = []
        self._text_parts: list[str] = []
        self._capturing_title = False
        # Fallback anchor capture (works whether or not we're inside a recognised tile).
        self._anchor_href: str | None = None
        self._anchor_parts: list[str] = []

    @staticmethod
    def _is_tile(attrs: dict) -> bool:
        dt = (attrs.get("data-test") or "").lower()
        cls = (attrs.get("class") or "").lower()
        return "jobtile" in dt or "job-tile" in cls

    @staticmethod
    def _is_job_href(href: str) -> bool:
        return "/jobs/" in href

    def handle_startendtag(self, tag, attrs):  # <img/> style — no matching end tag to balance
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag, attrs):
        ad = dict(attrs)

        if not self._in_tile and self._is_tile(ad):
            self._in_tile = True
            self._depth = 1
            self._cur = {"href": None, "title": "", "text": ""}
            self._title_parts = []
            self._text_parts = []
        elif self._in_tile and tag not in self._VOID:
            self._depth += 1

        if tag == "a":
            href = (ad.get("href") or "").strip()
            if href and self._is_job_href(href):
                self._anchor_href = href
                self._anchor_parts = []
                if self._in_tile and self._cur is not None and not self._cur["href"]:
                    self._cur["href"] = href
                    self._capturing_title = True

    def handle_data(self, data):
        if self._anchor_href is not None:
            self._anchor_parts.append(data)
        if self._in_tile:
            self._text_parts.append(data)
            if self._capturing_title:
                self._title_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._anchor_href is not None:
            title = _clean("".join(self._anchor_parts))
            if title:
                self.anchors.append((self._anchor_href, title))
            self._anchor_href = None
            self._anchor_parts = []
            self._capturing_title = False

        if self._in_tile and tag not in self._VOID:
            self._depth -= 1
            if self._depth <= 0:
                if self._cur is not None:
                    self._cur["title"] = _clean("".join(self._title_parts))
                    self._cur["text"] = _clean("".join(self._text_parts))
                    self.tiles.append(self._cur)
                self._in_tile = False
                self._cur = None
                self._title_parts = []
                self._text_parts = []


class UpworkSource(Source):
    """Renders the Upwork job search through Obscura and yields freelance-gig ideas.

    Disabled unless `UPWORK_ENABLED=true`; self-skips (no crash, no dead links) when Obscura
    isn't available. Runs as one source inside the pipeline's concurrent Phase-1 pool, so its
    per-query browser latency overlaps the fast httpx sources.
    """

    name = "upwork"
    default_category = "freelance"  # → classifier's build_request base signal
    # section inherited from Source: "ideas" (a gig is a thing to build).

    def __init__(self, client=None):
        # Kept for a uniform Source(client=None) constructor; Upwork fetches via the Obscura
        # subprocess bridge, not an httpx client, so the argument is unused.
        self._client = client

    def fetch(self) -> Iterator[RawItem]:
        if not settings.upwork_enabled:
            print(
                f"[scrape] source={self.name}: disabled "
                f"(set UPWORK_ENABLED=true and install Obscura to enable) — skipping"
            )
            return
        if not headless.is_available():
            print(
                f"[scrape] source={self.name}: Obscura binary not found "
                f"(set OBSCURA_BIN or put `obscura` on PATH) — skipping"
            )
            return

        queries = settings.upwork_queries
        if len(queries) > _SOFT_QUERY_CEILING:
            print(
                f"[scrape] source={self.name}: {len(queries)} queries configured; "
                f"rendering only the first {_SOFT_QUERY_CEILING} to bound browser spawns"
            )
            queries = queries[:_SOFT_QUERY_CEILING]

        seen: set[str] = set()
        for query in queries:
            yield from self._fetch_query(query, seen)

    def _fetch_query(self, query: str, seen: set[str]) -> Iterator[RawItem]:
        url = f"{_SEARCH_URL}?{urlencode({'q': query, 'sort': 'recency'})}"
        html_doc = headless.render(url, dump="html", timeout=60)
        if not html_doc:
            print(f"[scrape] source={self.name}: query '{query}' rendered empty — skipping")
            return

        parser = _JobTileParser()
        try:
            parser.feed(html_doc)
        except Exception as exc:  # noqa: BLE001 — malformed DOM must not abort the scan
            print(f"[scrape] source={self.name}: parse error for '{query}' ({exc})", file=sys.stderr)
            return

        cards = self._cards_from(parser)
        count = 0
        for href, title, text in cards:
            if count >= settings.upwork_max_per_query:
                break
            link = self._absolutize(href)
            if not link or not title or link in seen:
                continue
            seen.add(link)

            # Budget → valuation (grey), never an earnable reward. parse_any_amount skips
            # hourly/salary framing ("$50/hr"), so only fixed-price figures seed valuation.
            amount, currency, reward_text = parse_any_amount(text or title)
            snippet = self._snippet(text, title)

            yield RawItem(
                source_name=self.name,
                source_url=link,
                canonical_url=link,
                title=title,
                default_category=self.default_category,
                description=snippet,
                raw_reward_text=reward_text,
                valuation_amount=amount,
                valuation_currency=currency,
                reward_rank=0,
            )
            count += 1

    @staticmethod
    def _cards_from(parser: _JobTileParser) -> list[tuple[str, str, str]]:
        """(href, title, text) per card — recognised tiles first, else bare job anchors."""
        cards: list[tuple[str, str, str]] = []
        for tile in parser.tiles:
            href = tile.get("href")
            title = tile.get("title") or ""
            if href and title:
                cards.append((href, title, tile.get("text") or ""))
        if cards:
            return cards
        # Fallback: Upwork changed its tile markup — use raw job anchors (title only, no budget).
        return [(href, title, "") for href, title in parser.anchors]

    @staticmethod
    def _absolutize(href: str) -> str:
        if href.startswith("http://") or href.startswith("https://"):
            return href
        if href.startswith("/"):
            return _JOB_BASE + href
        return ""

    @staticmethod
    def _snippet(text: str, title: str) -> str | None:
        if not text:
            return None
        body = text
        if title and body.startswith(title):
            body = body[len(title):].strip()
        body = _clean(body)[:_DESCRIPTION_MAX]
        return body or None
