"""Pipeline orchestration.

fetch → currency (§11) → dedup (§8) → store. The category-override stage (§9) slots
into the same seam as Phase 4 lands — sources and storage stay untouched.

Per-source failures are isolated: one source raising doesn't abort the whole run,
which matters more with every source we add. We commit per item so a mid-run crash
keeps everything ingested so far (each `ingest` is a self-contained unit of work).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from . import classify, db, dedup
from .config import settings
from .currency import CurrencyConverter
from .models import RawItem
from .sources.base import Source

# dedup.ingest outcomes → the stats bucket each increments.
_OUTCOMES = ("inserted", "merged", "updated", "flagged")


def _rank_key(item: RawItem) -> tuple:
    """Best-first ordering for the caps: strongest signal, then biggest priced reward,
    then most recent. This is what makes a capped scan keep the *best* items, not the
    first ones off the wire."""
    return (item.relevance, item.reward_usd or 0.0, item.posted_date or "")


def run(sources: Iterable[Source], *, scan_cap: int | None = None) -> dict:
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

    stats = {"fetched": 0, "skipped": 0, "capped": 0, "inserted": 0, "merged": 0,
             "updated": 0, "flagged": 0, "closed": 0, "source_errors": 0}
    completed: set[str] = set()  # sources that finished cleanly — only these can close listings
    kept: list[RawItem] = []     # relevant candidates pooled across sources, ranked & capped
    try:
        for source in sources:
            print(f"[scrape] source={source.name}: fetching…")
            try:
                source_kept: list[RawItem] = []
                for item in source.fetch():
                    stats["fetched"] += 1
                    # ── seam: currency (§11) → classify + relevance gate (re-scope Phase 1/3).
                    #    Price the reward before dedup so a merge adopts the priced columns;
                    #    tag signals/domains/techs; drop noise below the relevance floor. ──
                    converter.enrich(item)
                    classify.enrich(item)
                    # Vague-post gate: drop short, reward-free items before the relevance
                    # check — a 10-word HN comment mentioning "automation" is not an
                    # opportunity. Items with a real reward_amount always bypass this gate.
                    if classify.is_too_vague(item):
                        stats["skipped"] += 1
                        continue
                    if item.relevance < settings.min_relevance:
                        stats["skipped"] += 1
                        continue
                    source_kept.append(item)
            except Exception as exc:  # fail soft: keep other sources running
                stats["source_errors"] += 1
                print(f"[scrape] source={source.name}: FAILED ({type(exc).__name__}: {exc})")
                continue
            # Per-source cap: keep only the top-N by relevance so one noisy source can't flood.
            source_kept.sort(key=_rank_key, reverse=True)
            stats["capped"] += max(0, len(source_kept) - settings.max_items_per_source)
            kept.extend(source_kept[: settings.max_items_per_source])
            completed.add(source.name)
            shown = min(len(source_kept), settings.max_items_per_source)
            print(f"[scrape] source={source.name}: kept {shown} of {len(source_kept)} relevant")

        # Global scan cap: store only the best items across all sources. `scan_cap` lets the
        # caller (web UI run-button) override the .env ceiling for a single run so you can
        # ask for 100 items without permanently changing your config.
        effective_cap = scan_cap if scan_cap is not None else settings.scan_item_cap
        kept.sort(key=_rank_key, reverse=True)
        stats["capped"] += max(0, len(kept) - effective_cap)
        for item in kept[: effective_cap]:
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
