"""Hacker News source via the official Algolia Search API (no auth, very reliable).

The re-scope needs a *demand* feed that surfaces real build-shaped posts, not news.
This source pulls two complementary veins from HN, both linking to live permalinks
(`news.ycombinator.com/item?id=…`) so there are never dead 404 links:

  1. Story search — `Ask HN` (someone describing a problem / asking for a tool) and
     `Show HN` (someone showing what they built → what's sellable + inspiration),
     searched newest-first per domain keyword.
  2. Hiring threads — the monthly threads posted by the `whoishiring` bot. These are
     harvested for *build demand*, NOT employment. Only the "Freelancer? Seeking
     freelancer?" thread's `SEEKING FREELANCER` posts are kept by default — those are
     concrete project requests ("SEEKING FREELANCER: build me an n8n pipeline, $2k").
     The "Who is hiring?" thread is an employment firehose ("Senior Engineer, $180k")
     and is OFF by default: turning a job post into a build opportunity requires
     extracting the underlying project, which is an LLM task (Phase 8). The "Who wants
     to be hired?" thread is résumés (supply) and is off by default too.

The Algolia HN API (`https://hn.algolia.com/api/v1`) is public, unauthenticated, and
rock-solid — unlike Reddit's anonymous endpoint, it doesn't IP-block after a few calls.
Signal/domain tagging and the quality gate are NOT done here — that's the classifier's
job in the pipeline seam; this source only normalises HN's shape into RawItems and
parses any project price from the text (salaries are ignored — see `app/rewards.py`).
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

from ..config import settings
from ..models import RawItem
from ..net import RateLimitedClient
from ..rewards import parse_any_amount
from .base import Source

SEARCH = "https://hn.algolia.com/api/v1/search"                 # by relevance
SEARCH_BY_DATE = "https://hn.algolia.com/api/v1/search_by_date"  # newest-first
HN_ITEM = "https://news.ycombinator.com/item?id="
DESCRIPTION_MAX = 2000  # PRD §7: truncate raw description
TITLE_MAX = 140         # comments have no title; derive one from the first line

_TAG_RE = re.compile(r"<[^>]+>")
# Hiring-thread comments open with a stack of logistics fields ("Location: …",
# "Remote: …", "Résumé: …"). Those make terrible titles — skip them and title the
# post from its first substantive line (the role / tech / pitch) instead.
_BOILERPLATE_RE = re.compile(
    r"^\s*(location|remote|willing to relocate|relocate|email|e-mail|"
    r"résumé|resume|resume/cv|cv|website|web|url|github|gitlab|linkedin|"
    r"portfolio|blog|salary|compensation|comp|availability|available|"
    r"contact|phone|timezone|tz|start date)\b\s*[:\-|]",
    re.IGNORECASE,
)


def _text(raw_html: str | None) -> str:
    """HN comment_text is HTML — flatten it to plain text for title/description."""
    if not raw_html:
        return ""
    t = raw_html.replace("</p>", "\n").replace("<p>", "\n")
    t = _TAG_RE.sub("", t)
    return html.unescape(t).strip()


def _derive_title(text: str) -> str:
    """First substantive line of a hiring-thread comment — skipping the logistics
    boilerplate ("Location:", "Remote:", …) that would otherwise become the title."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        if not _BOILERPLATE_RE.match(ln):
            return ln[:TITLE_MAX].strip()
    return " · ".join(lines[:2])[:TITLE_MAX].strip() if lines else ""


# "SEEKING WORK" is the supply-side prefix in the freelancer thread (a freelancer
# offering services); "SEEKING FREELANCER" is the demand side (someone hiring one).
_SEEKING_WORK_RE = re.compile(r"\s*seeking\s+work\b", re.IGNORECASE)


def _thread_kind(title: str | None) -> str | None:
    """Classify a whoishiring story by its title. Returns 'hiring' (companies → demand),
    'freelancer' (mixed), 'wants' (résumés → supply), or None if it's not one of them."""
    t = (title or "").lower()
    if "who is hiring" in t:
        return "hiring"
    if "freelancer" in t:
        return "freelancer"
    if "who wants to be hired" in t or "wants to be hired" in t:
        return "wants"
    return None


class HackerNewsSource(Source):
    name = "hackernews"
    # Ask/hiring posts are build requests; freelance-gig gives the classifier a
    # build_request base and its text patterns refine the rest (company_requirement
    # for "we're hiring…", service_for_sale for a "Show HN: I built…").
    default_category = "freelance-gig"

    def __init__(self, client: RateLimitedClient | None = None):
        self._client = client or RateLimitedClient(settings.request_delay_seconds)
        self._owns_client = client is None

    def fetch(self) -> Iterator[RawItem]:
        seen: set[str] = set()  # objectID dedup across queries, tags, and threads
        try:
            yield from self._fetch_stories(seen)
            if settings.hn_hiring_threads:
                yield from self._fetch_hiring(seen)
        finally:
            if self._owns_client:
                self._client.close()

    # ── vein 1: Ask/Show HN story search ────────────────────────────────────────────
    def _fetch_stories(self, seen: set[str]) -> Iterator[RawItem]:
        for query in settings.hn_queries:
            for tag in ("ask_hn", "show_hn"):
                data = self._client.get_json(
                    SEARCH_BY_DATE,
                    params={"query": query, "tags": tag, "hitsPerPage": settings.hn_max_per_query},
                )
                for hit in data.get("hits", []):
                    oid = hit.get("objectID")
                    if not oid or oid in seen:
                        continue
                    seen.add(oid)
                    title = (hit.get("title") or "").strip()
                    if not title:
                        continue
                    item = self._to_item(
                        oid=oid,
                        title=title,
                        body=_text(hit.get("story_text")) or None,
                        tags=[t for t in (hit.get("_tags") or [])
                              if isinstance(t, str) and not t.startswith("author_") and not t.isdigit()],
                        posted=hit.get("created_at"),
                    )
                    if item is not None:
                        yield item

    # ── vein 2: monthly hiring-thread comments (the real demand vein) ─────────────────
    def _fetch_hiring(self, seen: set[str]) -> Iterator[RawItem]:
        # The whoishiring bot posts three threads/month. Pull a candidate pool (≥2 months
        # worth) newest-first, then keep only the *demand* threads: "Who is hiring?" and
        # "Freelancer? Seeking freelancer?". "Who wants to be hired?" is a résumé list —
        # the explicit anti-goal — so it's skipped unless include_supply is set.
        pool_size = max(settings.hn_hiring_thread_count * 3, 6)
        threads = self._client.get_json(
            SEARCH_BY_DATE,
            params={"tags": "story,author_whoishiring", "hitsPerPage": pool_size},
        )
        kept = 0
        for story in threads.get("hits", []):
            if kept >= settings.hn_hiring_thread_count:
                break
            sid = story.get("objectID")
            if not sid:
                continue
            kind = _thread_kind(story.get("title"))
            if kind is None:
                continue  # not one of the three monthly threads
            if kind == "hiring" and not settings.hn_include_job_posts:
                # "Who is hiring?" is an employment firehose ("Senior Engineer, $180k"),
                # not build opportunities. Extracting a concrete build requirement from a
                # job post is an LLM task (Phase 8); until then, keep it off by default.
                continue
            if kind == "wants" and not settings.hn_hiring_include_supply:
                continue  # résumé thread — supply, the anti-goal
            kept += 1
            yield from self._fetch_thread_comments(seen, sid, kind)

    def _fetch_thread_comments(self, seen: set[str], sid: str, kind: str) -> Iterator[RawItem]:
        comments = self._client.get_json(
            SEARCH_BY_DATE,
            params={"tags": f"comment,story_{sid}", "hitsPerPage": settings.hn_max_thread_comments},
        )
        for c in comments.get("hits", []):
            oid = c.get("objectID")
            # Top-level comments only: those are the actual hiring/seeking posts,
            # not the back-and-forth replies beneath them.
            if not oid or oid in seen or str(c.get("parent_id")) != str(sid):
                continue
            text = _text(c.get("comment_text"))
            # In the freelancer thread, keep demand ("SEEKING FREELANCER"), drop the
            # supply side ("SEEKING WORK") unless supply is explicitly wanted.
            if (kind == "freelancer" and not settings.hn_hiring_include_supply
                    and _SEEKING_WORK_RE.match(text)):
                continue
            seen.add(oid)
            title = _derive_title(text)
            if not title:
                continue
            item = self._to_item(
                oid=oid,
                title=title,
                body=text[:DESCRIPTION_MAX] or None,
                # Tag the thread type so the classifier/UI can tell demand from supply.
                tags=["hn-hiring", f"hn-{kind}"],
                posted=c.get("created_at"),
            )
            if item is not None:
                yield item

    def _to_item(self, *, oid: str, title: str, body: str | None,
                 tags: list[str], posted: str | None) -> RawItem | None:
        url = HN_ITEM + str(oid)  # canonical identity = the HN permalink (always live)
        # Everything on HN is free text (Ask/Show posts, hiring-thread comments). Under the
        # Wave-3 money model a bare "$2k" here is market evidence, not a confirmed earnable
        # reward — someone quoting what a tool sold for reads identically to a real budget —
        # so it seeds valuation (grey, rank 0) and the AI decides earnable-vs-valuation later.
        amount, currency, reward_text = parse_any_amount(title, body or "")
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
            reward_rank=0,   # free-text money is valuation, never an earnable reward
            posted_date=posted,
        )
