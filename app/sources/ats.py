"""ATS company-board job sources (Wave 7) — Greenhouse, Lever, Ashby.

These are the highest-signal jobs vein for a placement search: a company's *own* applicant-tracking
board is always current (the company closes reqs the moment they fill), the links are the real apply
pages, and the set spans big → startup by simply choosing whose boards to read. There is no global
feed — you curate a list of board *slugs* per provider in `.env` (like ALGORA_ORGS), and a wrong or
retired slug 404s and is skipped, so no dead rows ever land.

One `_AtsBoardSource` base carries the fetch/skip/dedup/cap loop; the three provider subclasses only
know their board URL and JSON shape. Each registers as its own source (its own per-source cap and
log line). Section is `jobs`; a listed compensation figure rides `valuation_amount` (a wage is never
an earnable reward, per the money model), never a reward. Deadlines: ATS boards rarely publish one,
so `application_deadline` stays None and the listing-lifecycle sweep handles staleness instead.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from ._jobpick import pick
from ._jobutil import epoch_to_iso, norm_date, strip_html, with_requirements, work_mode_from
from .base import Source

_DESCRIPTION_MAX = 1800


def _company_label(slug: str) -> str:
    """A human company name from a board slug ('ramp-com' → 'Ramp Com'). The apply URL carries the
    real identity; this is just a readable label when the API doesn't return the company name."""
    return " ".join(part for part in slug.replace("_", "-").replace(".", "-").split("-") if part).title()


class _AtsBoardSource(Source):
    """Shared fetch loop for the ATS providers. Subclasses supply the board URL and a parser.

    Each configured slug is fetched independently and fails soft (a 404/blocked board is logged and
    skipped, never aborting the scan), items are de-duplicated by apply URL, and each board is capped
    so one big company can't crowd out the rest before the pipeline's own per-source cap.
    """

    default_category = "company-job"
    section = "jobs"

    #: subclasses set these
    _slugs: list[str] = []
    _max_per_board: int = 20

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    # ── subclass hooks ───────────────────────────────────────────────────────────────
    def _board_url(self, slug: str) -> str:
        raise NotImplementedError

    def _iter_raw(self, data) -> list[dict]:
        """Pull the list of raw job dicts out of one board's JSON response."""
        raise NotImplementedError

    def _parse_one(self, raw: dict, slug: str) -> RawItem | None:
        raise NotImplementedError

    # ── shared loop ──────────────────────────────────────────────────────────────────
    def fetch(self) -> Iterator[RawItem]:
        if not self._slugs:
            print(f"[scrape] source={self.name}: no boards configured — skipping")
            return
        seen: set[str] = set()
        try:
            for slug in self._slugs:
                try:
                    data = self._client.get_json(self._board_url(slug))
                except Exception as exc:  # wrong/retired slug or transient error — fail soft per board
                    print(f"[scrape] source={self.name}: board '{slug}' skipped ({type(exc).__name__}: {exc})")
                    continue
                board: list[RawItem] = []
                for raw in self._iter_raw(data):
                    item = self._parse_one(raw, slug)
                    if item is not None and item.canonical_url not in seen:
                        board.append(item)
                # Big boards list hundreds of mostly senior / foreign roles: keep the ones a 2027
                # graduate can apply to (India/remote, early-career, newest) BEFORE the per-board cap.
                for item in pick(board, self._max_per_board):
                    seen.add(item.canonical_url)
                    yield item
        finally:
            if self._owns_client:
                self._client.close()

    # ── shared build helper ────────────────────────────────────────────────────────────
    def _item(self, *, slug: str, url: str, title: str, description: str | None,
              company: str | None, location: str | None, work_mode: str | None,
              posted_date: str | None, comp_text: str | None,
              tags: list[str] | None = None) -> RawItem | None:
        url = (url or "").strip()
        title = (title or "").strip()
        if not url or not title:
            return None
        amount, currency, reward_text = parse_any_amount(comp_text or "")  # salary → valuation (grey)
        return RawItem(
            source_name=self.name,
            source_url=url,
            canonical_url=url,
            title=title,
            default_category=self.default_category,
            description=description,
            raw_tags=[t for t in (tags or []) if t],
            raw_reward_text=reward_text,
            valuation_amount=amount,
            valuation_currency=currency,
            reward_rank=0,
            company=(company or _company_label(slug)).strip() or None,
            location=(location or None),
            work_mode=work_mode,
            posted_date=posted_date,
        )


class GreenhouseSource(_AtsBoardSource):
    """Greenhouse boards — `boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true`."""

    name = "greenhouse"

    def __init__(self, client: RateLimitedClient | None = None):
        super().__init__(client)
        self._slugs = settings.greenhouse_boards
        self._max_per_board = settings.ats_max_per_board

    def _board_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    def _iter_raw(self, data) -> list[dict]:
        return data.get("jobs") or [] if isinstance(data, dict) else []

    def _parse_one(self, raw: dict, slug: str) -> RawItem | None:
        loc = ((raw.get("location") or {}).get("name") if isinstance(raw.get("location"), dict) else None)
        return self._item(
            slug=slug,
            url=raw.get("absolute_url") or "",
            title=raw.get("title") or "",
            description=with_requirements(raw.get("content"), _DESCRIPTION_MAX),
            company=(raw.get("company_name") or None),
            location=loc,
            work_mode=work_mode_from(loc, raw.get("title")),
            posted_date=norm_date(raw.get("updated_at") or raw.get("first_published")),
            comp_text=raw.get("content"),
        )


class LeverSource(_AtsBoardSource):
    """Lever postings — `api.lever.co/v0/postings/<slug>?mode=json` (returns a JSON array)."""

    name = "lever"

    def __init__(self, client: RateLimitedClient | None = None):
        super().__init__(client)
        self._slugs = settings.lever_boards
        self._max_per_board = settings.ats_max_per_board

    def _board_url(self, slug: str) -> str:
        return f"https://api.lever.co/v0/postings/{slug}?mode=json"

    def _iter_raw(self, data) -> list[dict]:
        return data if isinstance(data, list) else []  # Lever returns a bare array

    def _parse_one(self, raw: dict, slug: str) -> RawItem | None:
        cats = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
        loc = cats.get("location")
        workplace = raw.get("workplaceType") or ""  # "remote" / "hybrid" / "on-site"
        body = raw.get("descriptionPlain") or raw.get("description")
        return self._item(
            slug=slug,
            url=raw.get("hostedUrl") or raw.get("applyUrl") or "",
            title=raw.get("text") or "",
            description=with_requirements(body, _DESCRIPTION_MAX),
            company=None,
            location=loc,
            work_mode=work_mode_from(workplace, loc, cats.get("commitment")),
            posted_date=epoch_to_iso(raw.get("createdAt")),
            comp_text=raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"),
            tags=[t for t in (cats.get("team"), cats.get("department"), cats.get("commitment")) if t],
        )


class AshbySource(_AtsBoardSource):
    """Ashby boards — `api.ashbyhq.com/posting-api/job-board/<slug>?includeCompensation=true`."""

    name = "ashby"

    def __init__(self, client: RateLimitedClient | None = None):
        super().__init__(client)
        self._slugs = settings.ashby_boards
        self._max_per_board = settings.ats_max_per_board

    def _board_url(self, slug: str) -> str:
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

    def _iter_raw(self, data) -> list[dict]:
        return data.get("jobs") or [] if isinstance(data, dict) else []

    def _parse_one(self, raw: dict, slug: str) -> RawItem | None:
        is_remote = raw.get("isRemote")
        loc = raw.get("location") or raw.get("locationName")
        mode = "remote" if is_remote else work_mode_from(loc, raw.get("employmentType"))
        return self._item(
            slug=slug,
            url=raw.get("jobUrl") or raw.get("applyUrl") or "",
            title=raw.get("title") or "",
            description=with_requirements(raw.get("descriptionHtml") or raw.get("descriptionPlain"), _DESCRIPTION_MAX),
            company=(raw.get("organizationName") or raw.get("teamName") or None),
            location=loc,
            work_mode=mode,
            posted_date=norm_date(raw.get("publishedAt") or raw.get("updatedAt")),
            comp_text=raw.get("compensationTierSummary"),
            tags=[t for t in (raw.get("department"), raw.get("team"), raw.get("employmentType")) if t],
        )


class SmartRecruitersSource(_AtsBoardSource):
    """SmartRecruiters company postings — `api.smartrecruiters.com/v1/companies/<id>/postings`, keyless.
    Filtered server-side to India (country=in). The list has no body, so the experience level and
    employment type are written into the description for the deterministic fit/grad checks."""

    name = "smartrecruiters"

    def __init__(self, client: RateLimitedClient | None = None):
        super().__init__(client)
        self._slugs = settings.smartrecruiters_companies
        self._max_per_board = settings.ats_max_per_board

    def _board_url(self, slug: str) -> str:
        return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?country=in&limit=100"

    def _iter_raw(self, data) -> list[dict]:
        return data.get("content") or [] if isinstance(data, dict) else []

    def _parse_one(self, raw: dict, slug: str) -> RawItem | None:
        loc = raw.get("location") or {}
        where = loc.get("fullLocation") or ", ".join(p for p in (loc.get("city"), "India") if p)
        level = (raw.get("experienceLevel") or {}).get("label") or ""
        emp = (raw.get("typeOfEmployment") or {}).get("label") or ""
        func = (raw.get("function") or {}).get("label") or ""
        desc = ". ".join(p for p in (f"Experience level: {level}" if level else "",
                                     f"Employment: {emp}" if emp else "",
                                     f"Function: {func}" if func else "") if p)
        return self._item(
            slug=slug,
            url=f"https://jobs.smartrecruiters.com/{slug}/{raw.get('id')}" if raw.get("id") else "",
            # Bosch-style internal prefixes: "IN_RBAI_Senior Engineer" → "Senior Engineer".
            title=re.sub(r"^(?:[A-Z]{2,5}_)+", "", raw.get("name") or "").replace("_", " ").strip(),
            description=desc or None,
            company=((raw.get("company") or {}).get("name") or None),
            location=where,
            work_mode="remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else "onsite"),
            posted_date=norm_date(raw.get("releasedDate")),
            comp_text=None,
            tags=[t for t in (func, level, emp) if t],
        )
