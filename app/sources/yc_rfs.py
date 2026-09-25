"""YC Requests for Startups (Wave 10) — ycombinator.com/rfs, keyless server-rendered HTML.

A short, curated list of problems YC explicitly wants founders to build ("A Cloud for Small Software",
"Self-Maintaining APIs", "AI for the Aging Population"...). Evergreen market-demand ideas for the
startup / portfolio angle. Each section has an anchor id; the canonical URL carries it as a query
parameter so each request is its own row (fragments are dropped by dedup normalization).
"""

from __future__ import annotations

import html as htmllib
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import clean_ws
from .base import Source

_URL = "https://www.ycombinator.com/rfs"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
_SECTION_RE = re.compile(r'<div id="([a-z0-9-]+)"><div class="border-t')
_H3_RE = re.compile(r"<h3[^>]*>(.*?)<", re.S)
_PROSE_RE = re.compile(r'<div class="prose[^"]*"[^>]*>(.*?)</div>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_BY_RE = re.compile(r">By<.*?</div>", re.S)


def _text(fragment: str) -> str:
    return clean_ws(htmllib.unescape(_TAG_RE.sub(" ", fragment)))


def parse(page_html: str) -> list[RawItem]:
    """RFS page → one RawItem per request section (pure; unit-tested)."""
    marks = list(_SECTION_RE.finditer(page_html))
    items: list[RawItem] = []
    for idx, m in enumerate(marks):
        end = marks[idx + 1].start() if idx + 1 < len(marks) else len(page_html)
        block = page_html[m.start():end]
        h3 = _H3_RE.search(block)
        prose = _PROSE_RE.search(block)
        if not h3 or not prose:
            continue
        title = _text(h3.group(1))
        body = _text(prose.group(1))
        if not title or len(body) < 200:
            continue
        author = re.search(r"By\s*(?:<[^>]+>\s*)*([A-Z][\w.'-]+(?:\s*(?:<[^>]+>\s*)*[A-Z][\w.'-]+)?)", block)
        who = _text(author.group(1)) if author else "YC"
        slug = m.group(1)
        items.append(RawItem(
            source_name="yc_rfs", source_url=f"{_URL}?topic={slug}#{slug}",
            canonical_url=f"{_URL}?topic={slug}", title=f"YC wants startups for: {title}",
            default_category="freelance-gig",
            description=f"Y Combinator Request for Startups (by {who}). {body}"[:1900],
            raw_tags=["yc-rfs", "startup-idea"],
        ))
    return items


class YCRFSSource(Source):
    name = "yc_rfs"
    default_category = "freelance-gig"
    section = "ideas"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.yc_rfs_enabled:
            return
        try:
            page = self._client.get_text(_URL, headers=_UA)
        except Exception as exc:
            print(f"[scrape] source={self.name}: skipped ({type(exc).__name__}: {exc})")
            return
        finally:
            if self._owns_client:
                self._client.close()
        yield from parse(page)
