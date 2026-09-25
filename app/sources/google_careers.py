"""Google Careers (Wave 10) — early-career + intern roles in India, keyless, server-rendered.

The results page (`/about/careers/applications/jobs/results?location=India&target_level=EARLY&...`)
embeds its job list as JSON in `AF_initDataCallback({key: 'ds:1', ... data: [...]})`. Each job array:
0 id · 1 title · 3 responsibilities · 4 qualifications · 7 company · 9 locations · 12 created [epoch s].
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime, timezone

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ._jobutil import strip_html, work_mode_from
from .base import Source

_URL = "https://www.google.com/about/careers/applications/jobs/results"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
       "Accept-Language": "en-US,en;q=0.9"}


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")


def parse(page_html: str) -> tuple[list[RawItem], int | None]:
    """Page → (items, total result count). Pure; unit-tested with a fixture."""
    i = page_html.find("AF_initDataCallback({key: 'ds:1'")
    if i < 0:
        return [], None
    j = page_html.find("data:", i)
    k = page_html.find(", sideChannel", j)
    try:
        data = json.loads(page_html[j + 5:k])
    except ValueError:
        return [], None
    jobs = data[0] if data and isinstance(data[0], list) else []
    total = data[2] if len(data) > 2 and isinstance(data[2], int) else None
    out = []
    for job in jobs:
        try:
            jid, title = str(job[0]), job[1]
        except (IndexError, TypeError):
            continue
        locs = [loc[0] for loc in (job[9] or []) if isinstance(loc, list) and loc and loc[0]]
        created = job[12][0] if len(job) > 12 and isinstance(job[12], list) and job[12] else None
        resp = strip_html((job[3] or [None, ""])[1], 700) or ""
        quals = strip_html((job[4] or [None, ""])[1], 900) or ""
        loc = "; ".join(locs[:3]) or "India"
        out.append(RawItem(
            source_name="google", source_url=f"{_URL}/{jid}-{_slug(title)}",
            canonical_url=f"{_URL}/{jid}-{_slug(title)}", title=title, default_category="company-job",
            section="jobs", description=f"{quals} Responsibilities: {resp}"[:1800],
            company=job[7] if len(job) > 7 and job[7] else "Google", location=loc,
            work_mode=work_mode_from(loc) or "onsite",
            posted_date=datetime.fromtimestamp(created, tz=timezone.utc).date().isoformat() if created else None,
        ))
    return out, total


class GoogleCareersSource(Source):
    name = "google"
    default_category = "company-job"
    section = "jobs"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        if not settings.google_careers_enabled:
            return
        seen: set[str] = set()
        try:
            for page in range(1, 4):
                try:
                    html = self._client.get_text(_URL, headers=_UA, params=[
                        ("location", "India"), ("target_level", "EARLY"),
                        ("target_level", "INTERN_AND_APPRENTICE"), ("sort_by", "date"), ("page", str(page))])
                except Exception as exc:
                    print(f"[scrape] source={self.name}: page {page} skipped ({type(exc).__name__}: {exc})")
                    break
                items, total = parse(html)
                for it in items:
                    if it.canonical_url not in seen:
                        seen.add(it.canonical_url)
                        yield it
                if not items or (total is not None and len(seen) >= total):
                    break
        finally:
            if self._owns_client:
                self._client.close()
