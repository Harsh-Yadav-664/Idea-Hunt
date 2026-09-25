"""LinkedIn job source (Wave 7) — the keyless guest job-search endpoint.

LinkedIn exposes a no-login HTML fragment endpoint that its own "see more jobs" button calls:
`linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search`. It accepts keywords, a location, an
experience filter (`f_E`), and a start offset, and returns a list of job cards as HTML — no auth, no
Obscura. We request experience levels **internship (1) + entry level (2)** so the results already
skew to what a 2027 new-grad can get, and parse each card's title / company / location / date / view
link. Fail-soft: LinkedIn may throttle a datacenter IP (HTTP 429/999) — on any error the source logs
and yields nothing, so a scan never breaks. On a normal residential run it returns real, live cards.
"""

from __future__ import annotations

from collections.abc import Iterator
from html.parser import HTMLParser

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import clean_ws, norm_date, work_mode_from
from .base import Source

_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
_PAGE_SIZE = 10  # the guest endpoint returns ~10 cards per start offset


def _classes(attrs: dict) -> set[str]:
    return set((attrs.get("class") or "").split())


class _CardParser(HTMLParser):
    """Extract job cards from the guest endpoint's HTML fragment.

    Each card opens with an `<a class="base-card__full-link">` (the view URL); the title, company,
    location, and date follow in known-classed elements. We treat the full-link anchor as the card
    boundary, accumulate the labelled fields into the current card, and flush on the next card / EOF.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._cur: dict | None = None
        self._cap: str | None = None  # which field we're currently accumulating text into

    def handle_starttag(self, tag, attrs):
        ad = dict(attrs)
        cls = _classes(ad)
        if tag == "a" and "base-card__full-link" in cls:
            self._flush()
            self._cur = {"href": (ad.get("href") or "").strip(),
                         "title": "", "company": "", "location": "", "date": ""}
        elif tag == "h3" and "base-search-card__title" in cls:
            self._cap = "title"
        elif tag == "h4" and "base-search-card__subtitle" in cls:
            self._cap = "company"
        elif tag == "span" and "job-search-card__location" in cls:
            self._cap = "location"
        elif tag == "time":
            dt = (ad.get("datetime") or "").strip()
            if dt and self._cur is not None:
                self._cur["date"] = dt

    def handle_data(self, data):
        if self._cap and self._cur is not None:
            self._cur[self._cap] += data

    def handle_endtag(self, tag):
        if self._cap and tag in ("h3", "h4", "span"):
            self._cap = None

    def _flush(self):
        if self._cur and self._cur.get("href"):
            self.cards.append(self._cur)
        self._cur = None

    def close(self):
        super().close()
        self._flush()


class LinkedInSource(Source):
    name = "linkedin"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.linkedin_enabled:
            print(f"[scrape] source={self.name}: disabled (set LINKEDIN_ENABLED=true) — skipping")
            return
        seen: set[str] = set()
        emitted = 0
        try:
            from ._jobutil import job_queries

            for query in job_queries(settings.linkedin_queries):
                for page in range(settings.linkedin_max_pages):
                    if emitted >= settings.linkedin_max_items:
                        return
                    params = {
                        "keywords": query,
                        "location": settings.linkedin_location,
                        "f_E": "1,2",             # internship + entry level
                        "f_TPR": "r2592000",      # posted in the last 30 days (fresh listings only)
                        "start": page * _PAGE_SIZE,
                    }
                    try:
                        html_doc = self._client.get_text(_API_URL, params=params)
                    except Exception as exc:  # 429/999 throttle etc. — fail soft, stop this query
                        print(f"[scrape] source={self.name}: '{query}' throttled ({type(exc).__name__}) — skipping")
                        break
                    if not html_doc.strip():
                        break  # empty page → no more results for this query
                    cards = self._parse(html_doc)
                    if not cards:
                        break
                    for card in cards:
                        if emitted >= settings.linkedin_max_items:
                            return
                        item = self._to_item(card, seen)
                        if item is not None:
                            emitted += 1
                            yield item
        finally:
            if self._owns_client:
                self._client.close()

    @staticmethod
    def _parse(html_doc: str) -> list[dict]:
        parser = _CardParser()
        try:
            parser.feed(html_doc)
            parser.close()
        except Exception:  # malformed fragment must never abort the scan
            return parser.cards
        return parser.cards

    def _to_item(self, card: dict, seen: set[str]) -> RawItem | None:
        href = (card.get("href") or "").strip()
        title = clean_ws(card.get("title") or "")
        if not href.startswith("http") or not title:
            return None
        canonical = href.split("?")[0]  # drop LinkedIn's tracking query so dedup is stable
        if canonical in seen:
            return None
        seen.add(canonical)

        company = clean_ws(card.get("company") or "") or None
        location = clean_ws(card.get("location") or "") or None
        return RawItem(
            source_name=self.name,
            source_url=href,
            canonical_url=canonical,
            title=title,
            default_category=self.default_category,
            description=None,  # the card fragment carries no body; jobmatch works from title+company
            company=company,
            location=location,
            work_mode=work_mode_from(location, title),
            posted_date=norm_date(card.get("date")),
        )
