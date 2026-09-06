"""ProductHunt source (Wave 3) — freshly launched products as *market evidence*, never
an earnable reward.

ProductHunt publishes a **keyless Atom feed** at `https://www.producthunt.com/feed`
(validated live during planning, §20). Each entry is a product someone just launched:
proof that a given kind of tool has real demand and an audience — exactly the "people are
building and shipping this" signal the radar wants — but it is emphatically **not** money
you earn by building. So these items carry no reward and no valuation amount at all; they
land as `showcase` (→ the classifier's `service_for_sale` base signal) and exist to inform
"what's worth building", not "what pays". A free static dev-token GraphQL upgrade
(votes/topics) is deferred; the RSS feed is the v1 path and needs no credentials.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from .base import Source

FEED_URL = "https://www.producthunt.com/feed"
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
_NS = {"atom": "http://www.w3.org/2005/Atom"}
_TAG_RE = re.compile(r"<[^>]+>")


def _text(html_body: str | None) -> str:
    """ProductHunt <content> is escaped HTML — flatten to plain text for the description."""
    if not html_body:
        return ""
    t = html_body.replace("</p>", "\n").replace("<p>", "\n")
    t = _TAG_RE.sub("", t)
    return html.unescape(t).strip()


class ProductHuntSource(Source):
    name = "producthunt"
    default_category = "showcase"   # market evidence / inspiration; never earnable

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()
        try:
            body = self._client.get_text(FEED_URL, headers={"Accept": "application/atom+xml"})
            if not body:
                return
            try:
                root = ET.fromstring(body)
            except ET.ParseError:
                return
            count = 0
            for entry in root.findall("atom:entry", _NS):
                if count >= settings.producthunt_max_items:
                    break
                item = self._to_item(entry, seen)
                if item is not None:
                    count += 1
                    yield item
        finally:
            if self._owns_client:
                self._client.close()

    def _to_item(self, entry: ET.Element, seen: set[str]) -> RawItem | None:
        link_el = entry.find("atom:link", _NS)
        url = (link_el.get("href") if link_el is not None else "") or ""
        title = (self._el_text(entry, "atom:title") or "").strip()
        if not url or not title or url in seen:
            return None
        seen.add(url)

        body = _text(self._el_text(entry, "atom:content"))[:DESCRIPTION_MAX] or None
        posted = self._el_text(entry, "atom:published") or self._el_text(entry, "atom:updated")

        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=body,
            raw_tags=["producthunt"],
            reward_rank=0,   # never earnable — pure market evidence
            posted_date=posted or None,
        )

    @staticmethod
    def _el_text(el: ET.Element, tag: str) -> str | None:
        child = el.find(tag, _NS)
        if child is not None and child.text:
            return child.text.strip()
        return None
