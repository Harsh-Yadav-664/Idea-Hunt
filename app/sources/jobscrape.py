"""Best-effort JS-site job scrapers (Wave 7) — Naukri, Wellfound, Cutshort, Indeed via Obscura.

These sites have no usable public API and gate their listings behind heavy JavaScript + anti-bot, so
they're rendered through the Obscura headless bridge (`app/headless.render`) and parsed for job-link
anchors. They are an **honest bonus on top of the reliable API/board sources**: gated behind
`JOB_SCRAPERS_ENABLED=true` AND the presence of an Obscura binary, so by default they self-skip with
a notice and a scan runs entirely off the keyless APIs + ATS boards + LinkedIn. When enabled, parsing
is deliberately conservative — only anchors whose href matches the site's job-link shape become
items, each with a real absolute apply URL and a non-trivial title — so no dead or garbage rows land.

One `_ObscuraJobSource` base carries the enable/skip/render/harvest loop; each subclass only supplies
its search URL and the substring that marks a real job link. Section is `jobs`; these carry title +
apply link (and location/work_mode when inferable) — the résumé matcher fills in the rest.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from html.parser import HTMLParser
from urllib.parse import quote_plus, urlencode

from .. import headless
from ..config import settings
from ..models import RawItem
from ._jobutil import clean_ws, work_mode_from
from .base import Source

# Rendering each query spawns a headless browser (seconds-slow) and the whole source is one
# Phase-1 fetch worker, so bound the browser spawns per scan (mirrors Upwork's soft ceiling).
_SOFT_QUERY_CEILING = 4
_MIN_TITLE_LEN = 6  # anchor text shorter than this is chrome ("Apply", "View"), not a job title


class _JobAnchorParser(HTMLParser):
    """Collect (href, text) for anchors whose href contains a site-specific job-link needle.

    A generic, markup-agnostic harvester: it survives the frequent DOM reshuffles these sites do,
    because it keys only off the href shape (e.g. Naukri's `/job-listings-`), not brittle class
    names. Anchor text becomes the candidate title; the caller cleans and length-filters it.
    """

    def __init__(self, needle: str) -> None:
        super().__init__(convert_charrefs=True)
        self._needle = needle
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = (dict(attrs).get("href") or "").strip()
        if href and self._needle in href:
            self._href = href
            self._parts = []

    def handle_data(self, data):
        if self._href is not None:
            self._parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.anchors.append((self._href, clean_ws("".join(self._parts))))
            self._href = None
            self._parts = []


class _ObscuraJobSource(Source):
    default_category = "company-job"
    section = "jobs"

    #: subclasses set these
    _base_url: str = ""     # scheme+host for absolutizing relative hrefs
    _needle: str = ""       # substring that identifies a real job link on this site

    def __init__(self, client=None):
        # Uniform Source(client=None) constructor; rendering goes through the Obscura subprocess,
        # not an httpx client, so the argument is unused (kept for the registry's factory call).
        self._client = client

    # ── subclass hook ────────────────────────────────────────────────────────────────
    def _search_url(self, query: str) -> str:
        raise NotImplementedError

    # ── shared loop ──────────────────────────────────────────────────────────────────
    def fetch(self) -> Iterator[RawItem]:
        if not settings.job_scrapers_enabled:
            print(f"[scrape] source={self.name}: disabled (set JOB_SCRAPERS_ENABLED=true) — skipping")
            return
        if not headless.is_available():
            print(
                f"[scrape] source={self.name}: Obscura binary not found "
                f"(set OBSCURA_BIN or put `obscura` on PATH) — skipping"
            )
            return

        queries = settings.job_scrape_queries[:_SOFT_QUERY_CEILING]
        seen: set[str] = set()
        for query in queries:
            yield from self._fetch_query(query, seen)

    def _fetch_query(self, query: str, seen: set[str]) -> Iterator[RawItem]:
        html_doc = headless.render(self._search_url(query), dump="html", timeout=60)
        if not html_doc:
            print(f"[scrape] source={self.name}: query '{query}' rendered empty — skipping")
            return
        parser = _JobAnchorParser(self._needle)
        try:
            parser.feed(html_doc)
        except Exception as exc:  # noqa: BLE001 — malformed DOM must not abort the scan
            print(f"[scrape] source={self.name}: parse error for '{query}' ({exc})", file=sys.stderr)
            return

        count = 0
        for href, title in parser.anchors:
            if count >= settings.job_scrape_max_per_query:
                break
            link = self._absolutize(href)
            if not link or len(title) < _MIN_TITLE_LEN or link in seen:
                continue
            seen.add(link)
            count += 1
            yield RawItem(
                source_name=self.name,
                source_url=link,
                canonical_url=link.split("?")[0],
                title=title,
                default_category=self.default_category,
                description=None,
                work_mode=work_mode_from(title),
            )

    def _absolutize(self, href: str) -> str:
        if href.startswith("http://") or href.startswith("https://"):
            return href
        if href.startswith("/"):
            return self._base_url + href
        return ""


class NaukriSource(_ObscuraJobSource):
    name = "naukri"
    _base_url = "https://www.naukri.com"
    _needle = "/job-listings-"

    def _search_url(self, query: str) -> str:
        # Naukri encodes the query into the path; experience=0 targets freshers.
        slug = query.strip().lower().replace(" ", "-")
        return f"{self._base_url}/{quote_plus(slug, safe='-')}-jobs?experience=0"


class WellfoundSource(_ObscuraJobSource):
    name = "wellfound"
    _base_url = "https://wellfound.com"
    _needle = "/jobs/"

    def _search_url(self, query: str) -> str:
        slug = query.strip().lower().replace(" ", "-")
        return f"{self._base_url}/role/r/{quote_plus(slug, safe='-')}"


class CutshortSource(_ObscuraJobSource):
    name = "cutshort"
    _base_url = "https://cutshort.io"
    _needle = "/job/"

    def _search_url(self, query: str) -> str:
        slug = query.strip().lower().replace(" ", "-")
        return f"{self._base_url}/jobs/{quote_plus(slug, safe='-')}-jobs"


class IndeedSource(_ObscuraJobSource):
    name = "indeed"
    _base_url = "https://in.indeed.com"
    _needle = "viewjob?jk="

    def _search_url(self, query: str) -> str:
        params = urlencode({"q": query, "explvl": "entry_level", "fromage": 14})
        return f"{self._base_url}/jobs?{params}"
