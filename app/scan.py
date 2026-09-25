"""Shared scan plumbing so the CLI and the web UI's Run button take the SAME code path.

Before this module, only api.py computed the over-fetch store cap / analyze ceiling, so
`python -m app.cli scrape` silently stored fewer items and gave the AI a shallower pool.
"""

from __future__ import annotations

from typing import Iterable

from .config import settings
from .pipeline import run as run_pipeline
from .sources.base import Source


def caps(scan_limit: int | None = None) -> tuple[int, int, int]:
    """(display_cap, store_cap, analyze_cap). Store over-fetches by SCAN_OVERFETCH_FACTOR so the
    AI has a deep pool to vet; analyze is bounded by LLM_ANALYZE_MAX_CEILING so it can't run away."""
    display = scan_limit if scan_limit else settings.scan_item_cap
    store = display * max(1, settings.scan_overfetch_factor)
    return display, store, min(store, settings.llm_analyze_max_ceiling)


def build_triage():
    """The optional cheap LLM yes/no gate, or None when disabled / no provider+key."""
    if not settings.llm_triage_enabled:
        return None
    from .llm import get_provider_for
    from .triage import LLMTriage

    provider = get_provider_for("triage")
    return LLMTriage(provider) if provider else None


def scrape(sources: Iterable[Source], scan_limit: int | None = None) -> dict:
    """Run the ingest pipeline with the over-fetch store cap and optional triage."""
    sources = list(sources)
    _, store_cap, _ = caps(scan_limit)
    if sources and all(s.section == "jobs" for s in sources):
        # Jobs are ranked at read time (priority + filters), so store widely; the UI "Limit" box is an
        # Ideas display cap and must not shrink a jobs scan.
        store_cap = max(settings.jobs_scan_cap, store_cap)
    if any(s.section == "jobs" for s in sources):
        _load_profile_queries()
    stats = run_pipeline(sources, scan_cap=store_cap, triage=build_triage())
    if any(s.section != "jobs" for s in sources):
        from .ideaquality import run_reclassify
        from .selfscore import run_selfscore

        run_reclassify()
        run_selfscore()  # every stored Ideas/Competitions row gets a deterministic score, AI or not
    return stats


def _load_profile_queries() -> None:
    """Make query-based job sources also search the profile's preferred roles (comma list)."""
    import re

    from . import db
    from .sources import _jobutil

    conn = db.connect()
    try:
        db.init_schema(conn)
        roles = db.get_profile(conn).get("preferred_roles") or ""
    finally:
        conn.close()
    _jobutil.EXTRA_QUERIES[:] = [r.strip() for r in re.split(r"[,;/]", roles) if len(r.strip()) > 2][:4]
