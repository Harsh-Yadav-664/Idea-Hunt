"""Pipeline orchestration.

fetch → currency (§11) → dedup (§8) → store. The category-override stage (§9) slots
into the same seam as Phase 4 lands — sources and storage stay untouched.

Per-source failures are isolated: one source raising doesn't abort the whole run,
which matters more with every source we add. We commit per item so a mid-run crash
keeps everything ingested so far (each `ingest` is a self-contained unit of work).
"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import classify, db, dedup, ideaquality, jobfilter, jobquality
from .config import settings
from .currency import CurrencyConverter
from .models import RawItem
from .sources.base import Source

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .triage import LLMTriage

# dedup.ingest outcomes → the stats bucket each increments.
_OUTCOMES = ("inserted", "merged", "updated", "flagged")

# Phase-1 fetch fans out this wide at most — sources are few, and each already self-paces its
# own HTTP client, so this only caps how many browsers/feeds open at once (keeps Obscura sane).
_MAX_FETCH_WORKERS = 8


def _drain_source(source: Source) -> tuple[list[RawItem], Exception | None]:
    """Fetch one source fully to a list — the concurrent Phase-1 unit of work.

    Runs off the main thread, so it must touch no shared state: `source.fetch()` only does
    network I/O against the source's own `RateLimitedClient`. Each item is section-stamped from
    the source here (the one place that knows the mapping). Returns `(items, error)` instead of
    raising, so a single source blowing up is isolated into `source_errors` in Phase 2 rather
    than aborting the whole scan — same fail-soft contract as the old sequential loop.
    """
    try:
        items = list(source.fetch())
    except Exception as exc:  # fail soft — surfaced per-source in Phase 2
        return [], exc
    for item in items:
        item.section = source.section
    return items, None


def _rank_key(item: RawItem) -> tuple:
    """Best-first ordering for the caps: strongest signal, then biggest priced reward,
    then most recent. This is what makes a capped scan keep the *best* items, not the
    first ones off the wire."""
    return (item.relevance, item.reward_usd or 0.0, item.posted_date or "")


def _select_within_cap(kept: list[RawItem], cap: int, floor: int) -> list[RawItem]:
    """Choose which ranked candidates to actually store when more cleared the gates than the
    scan cap allows. A pure global top-N lets one prolific source (HN) crowd out smaller ones
    (Devpost/Reddit/Algora), so we first reserve up to `floor` of each source's *own* best,
    then fill the remaining capacity from the global best-first pool. If the reserved floors
    alone exceed the cap, we keep the globally-best `cap` among them. `kept` must already be
    sorted best-first; the returned list is too."""
    if cap <= 0 or len(kept) <= cap:
        return kept
    if floor <= 0:
        return kept[:cap]

    by_source: dict[str, list[RawItem]] = {}
    for it in kept:  # kept is already globally best-first, so each group is too
        by_source.setdefault(it.source_name or "", []).append(it)

    selected: list[RawItem] = []
    seen: set[int] = set()
    for items in by_source.values():
        for it in items[:floor]:  # reserve each source's best `floor`
            selected.append(it)
            seen.add(id(it))
    for it in kept:  # fill the rest of the cap, global best-first, skipping reserved
        if len(selected) >= cap:
            break
        if id(it) not in seen:
            selected.append(it)
            seen.add(id(it))

    selected.sort(key=_rank_key, reverse=True)
    return selected[:cap]


def run(sources: Iterable[Source], *, scan_cap: int | None = None, triage: "LLMTriage | None" = None) -> dict:
    """Run the ingest pipeline over `sources`.

    `scan_cap` overrides `settings.scan_item_cap` for this run only — the web UI
    passes the value from its scan-limit input box so you can change the ceiling
    without touching .env between runs.
    """
    sources = list(sources)  # may be a generator; we iterate names after the loop too
    conn = db.connect()
    db.init_schema(conn)
    # One converter for the whole run: it loads the day's FX rates lazily on the first
    # priced item and holds them in memory, so a run makes at most one FX call (§11).
    converter = CurrencyConverter(conn)
    profile = db.get_profile(conn)  # résumé + grad year: used by the deterministic jobs gates/ranking

    stats = {"fetched": 0, "skipped": 0, "triaged_out": 0, "capped": 0, "inserted": 0,
             "merged": 0, "updated": 0, "flagged": 0, "closed": 0, "source_errors": 0}
    completed: set[str] = set()  # sources that finished cleanly — only these can close listings
    kept: list[RawItem] = []     # relevant candidates pooled across sources, ranked & capped
    try:
        # ── Phase 1 (concurrent): drain every source's fetch() to a list in parallel. Each
        #    source owns its RateLimitedClient, so per-source 1.5s request pacing is preserved;
        #    what collapses is the cross-source wait (sum-of-sources → slowest single source).
        #    Fetch does only network I/O and no shared-state writes, so it's safe off-thread. ──
        if sources:
            print(f"[scrape] fetching {len(sources)} source(s) concurrently…")
            with ThreadPoolExecutor(max_workers=min(len(sources), _MAX_FETCH_WORKERS)) as pool:
                future_by_source = {src: pool.submit(_drain_source, src) for src in sources}
                # Gather in input order for deterministic capping/logging (results are ready).
                fetched = [(src, future_by_source[src].result()) for src in sources]
        else:
            fetched = []

        # ── Phase 2 (serial, single-writer): enrich → gate → per-source cap. All currency,
        #    classify, triage, and DB work stays on the main thread, so SQLite keeps one writer
        #    and the CurrencyConverter's in-memory FX cache needs no locking. ──
        for source, (items, error) in fetched:
            if error is not None:  # fail soft: this source is isolated, others still ingest
                stats["source_errors"] += 1
                print(f"[scrape] source={source.name}: FAILED ({type(error).__name__}: {error})")
                continue
            source_kept: list[RawItem] = []
            for item in items:
                stats["fetched"] += 1
                # ── seam: currency (§11) → classify + relevance gate (re-scope Phase 1/3).
                #    Price the reward before dedup so a merge adopts the priced columns;
                #    tag signals/domains/techs; drop noise below the relevance floor. ──
                converter.enrich(item)
                classify.enrich(item)
                # ── Jobs branch (Wave 7): jobs are a parallel pipeline. A plain job title scores
                #    relevance 0 in the Ideas classifier, so the Ideas gates below (vague / seeking-
                #    work / noise / relevance floor / triage) would drop nearly every real listing.
                #    Jobs therefore BYPASS all of them — kept on section alone — minus two cheap
                #    deterministic drops: an already-expired deadline (never store a dead listing)
                #    and an unambiguous senior / 3+-year role a 2027 new-grad can't get. Every finer
                #    call (eligibility, résumé match, tiers) is the LLM matcher's job (jobmatch.py).
                #    Still flows through the per-source cap, global cap, and dedup below like any item.
                if item.section == "jobs":
                    today = datetime.now(timezone.utc).date().isoformat()
                    if item.application_deadline and item.application_deadline < today:
                        stats["skipped"] += 1
                        continue
                    desc = item.description or ""
                    drop, _reason = jobfilter.job_ineligible(item.title, desc)
                    if not drop and jobquality.non_tech_role(item.title):
                        drop, _reason = True, "non-tech-role"
                    if not drop:
                        drop, _reason = jobquality.scam_check(item.title, desc)
                    if not drop:
                        drop, _reason = jobquality.batch_check(
                            item.title, desc, int(profile.get("grad_year") or 2027))
                    if drop:
                        stats["skipped"] += 1
                        continue
                    # Rank by fit (not just recency) so the store cap keeps the best India-first,
                    # job-over-internship postings. relevance is unused for jobs otherwise.
                    item.relevance = jobquality.ingest_rank(
                        item.title, desc, item.location, item.work_mode,
                        profile.get("resume_text") or "", profile.get("preferred_roles") or "")
                    source_kept.append(item)
                    continue
                # Vague-post gate: drop short, reward-free items before the relevance
                # check — a 10-word HN comment mentioning "automation" is not an
                # opportunity. Items with a real reward_amount always bypass this gate.
                if classify.is_too_vague(item):
                    stats["skipped"] += 1
                    continue
                # Supply-side gate: drop freelancers/jobseekers advertising THEMSELVES ("[FOR
                # HIRE]", résumés) — the radar wants demand (what to build), not supply.
                if classify.is_seeking_work(item):
                    stats["skipped"] += 1
                    continue
                # Legitimacy gate (Wave 10): an Ideas item must be a paid task, explicit market demand,
                # or a real product — self-ads, micro-tasks, showcases, news and rants never store.
                if item.section == "ideas" and ideaquality.idea_kind(item) is None:
                    stats["skipped"] += 1
                    continue
                # Noise gate (Wave 6): drop deterministic junk — repo bug/CI/chore issues, docs,
                # support questions, pure discussion — so it never consumes a store-cap slot. This
                # replaces the LLM as the visibility gate (the feed now shows every stored item and
                # the AI only highlights); dropping (not storing) mirrors the gates above and
                # maximizes the good items that fill the limit. A paid/build/competition signal
                # overrides inside is_noise, so a bounty issue is never dropped here.
                if settings.github_require_bounty and classify.is_unpaid_github(item):
                    stats["skipped"] += 1
                    continue
                if classify.is_noise(item.title, item.signals, item.source_name):
                    stats["skipped"] += 1
                    continue
                if item.relevance < settings.min_relevance:
                    stats["skipped"] += 1
                    continue
                # LLM triage gate: one cheap yes/no to drop vague items. Fail-open on error.
                if triage is not None and not triage.is_actionable(item):
                    stats["triaged_out"] += 1
                    continue
                source_kept.append(item)
            # Per-source cap: keep only the top-N by relevance so one noisy source can't flood.
            per_source_cap = (settings.jobs_max_per_source if source.section == "jobs"
                              else settings.max_items_per_source)
            source_kept.sort(key=_rank_key, reverse=True)
            stats["capped"] += max(0, len(source_kept) - per_source_cap)
            kept.extend(source_kept[:per_source_cap])
            completed.add(source.name)
            shown = min(len(source_kept), per_source_cap)
            print(f"[scrape] source={source.name}: kept {shown} of {len(source_kept)} relevant")

        # Global scan cap: store only the best items across all sources. `scan_cap` lets the
        # caller (web UI run-button) override the .env ceiling for a single run so you can
        # ask for 100 items without permanently changing your config.
        effective_cap = scan_cap if scan_cap is not None else settings.scan_item_cap
        kept.sort(key=_rank_key, reverse=True)
        selected = _select_within_cap(kept, effective_cap, settings.scan_source_floor)
        stats["capped"] += max(0, len(kept) - len(selected))
        for item in selected:
            outcome = dedup.ingest(conn, item)
            stats[outcome] += 1
            conn.commit()  # per-item: a later crash never loses earlier work

        # §13 listing lifecycle: after a clean pull, flip long-unseen listings to closed —
        # but only for sources that actually completed, so a failed/partial run never
        # buries live listings it simply didn't get to.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.listing_grace_days)) \
            .isoformat(timespec="seconds")
        stats["closed"] = db.close_stale_listings(conn, completed, cutoff)
        conn.commit()
    finally:
        converter.close()
        conn.close()

    return stats
