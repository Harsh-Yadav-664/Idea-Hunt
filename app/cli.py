"""Command-line entrypoint.

    python -m app.cli scrape [--sources github ...]
    python -m app.cli show   [--limit N]

`show` is a quick eyeball of what landed (build plan Phase 1 done-when) — for
serious browsing, open data/projects.db in DB Browser for SQLite, or wait for the
Phase 6 web UI.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import db
from .pipeline import run as run_pipeline
from .sources.adzuna import AdzunaSource
from .sources.algora import AlgoraSource
from .sources.arbeitnow import ArbeitnowSource
from .sources.ats import AshbySource, GreenhouseSource, LeverSource
from .sources.devpost import DevpostSource
from .sources.github import GitHubSource
from .sources.himalayas import HimalayasSource
from .sources.hn import HackerNewsSource
from .sources.jobscrape import CutshortSource, IndeedSource, NaukriSource, WellfoundSource
from .sources.jooble import JoobleSource
from .sources.kaggle import KaggleSource
from .sources.linkedin import LinkedInSource
from .sources.producthunt import ProductHuntSource
from .sources.reddit import RedditSource
from .sources.remoteok import RemoteOKSource
from .sources.remotive import RemotiveSource
from .sources.themuse import TheMuseSource
from .sources.upwork import UpworkSource

# Source registry — new sources register here. `scrape` runs the Ideas group by default;
# `scrape --sources hackernews` runs a subset; `scrape --section competitions` runs a whole
# section's group. Sources needing creds (kaggle/adzuna/jooble) or an opt-in
# (remotive/upwork/linkedin/job_scrapers) self-skip with a notice when unconfigured, so a
# no-config run still works.
SOURCES = {
    # Ideas
    "hackernews": HackerNewsSource,
    "reddit": RedditSource,
    "github": GitHubSource,
    "upwork": UpworkSource,
    "producthunt": ProductHuntSource,
    "algora": AlgoraSource,
    # Competitions
    "devpost": DevpostSource,
    "kaggle": KaggleSource,
    # Jobs — keyless APIs (always active)
    "remoteok": RemoteOKSource,
    "arbeitnow": ArbeitnowSource,
    "themuse": TheMuseSource,
    "himalayas": HimalayasSource,
    "remotive": RemotiveSource,
    # Jobs — ATS boards (curated slugs, no keys)
    "greenhouse": GreenhouseSource,
    "lever": LeverSource,
    "ashby": AshbySource,
    # Jobs — key-gated aggregators
    "adzuna": AdzunaSource,
    "jooble": JoobleSource,
    # Jobs — opt-in / best-effort
    "linkedin": LinkedInSource,
    "naukri": NaukriSource,
    "wellfound": WellfoundSource,
    "cutshort": CutshortSource,
    "indeed": IndeedSource,
}

# Wave 4 sections: the default scan hits Ideas only; Competitions and Jobs are opt-in scans that
# each target their own source group (mirrors the DB `section` axis so a scan and its feed agree).
IDEA_SOURCES = ["hackernews", "reddit", "github", "upwork", "producthunt", "algora"]
COMPETITION_SOURCES = ["devpost", "kaggle"]
JOB_SOURCES = [
    # Keyless APIs — reliable, always active
    "remoteok", "arbeitnow", "themuse", "himalayas", "remotive",
    # ATS boards — keyless, fail-soft per slug
    "greenhouse", "lever", "ashby",
    # Key-gated aggregators — self-skip when keys absent
    "adzuna", "jooble",
    # Opt-in / best-effort — self-skip when disabled or Obscura absent
    "linkedin", "naukri", "wellfound", "cutshort", "indeed",
]
SECTION_SOURCES = {
    "ideas": IDEA_SOURCES,
    "competitions": COMPETITION_SOURCES,
    "jobs": JOB_SOURCES,
}


def cmd_scrape(args: argparse.Namespace) -> None:
    if args.sources:
        names = args.sources
    else:
        names = SECTION_SOURCES.get(getattr(args, "section", None) or "ideas", IDEA_SOURCES)
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise SystemExit(f"unknown source(s): {', '.join(unknown)}. known: {', '.join(SOURCES)}")

    sources = [SOURCES[n]() for n in names]
    stats = run_pipeline(sources)
    stored = stats["inserted"] + stats["merged"] + stats["updated"] + stats["flagged"]
    print(
        f"[scrape] done — fetched={stats['fetched']} skipped={stats['skipped']} "
        f"capped={stats['capped']} stored={stored} "
        f"(inserted={stats['inserted']} merged={stats['merged']} "
        f"updated={stats['updated']} flagged={stats['flagged']}) "
        f"closed={stats['closed']} source_errors={stats['source_errors']}"
    )


def cmd_analyze(args: argparse.Namespace) -> None:
    """Phase 8: send open, unanalyzed, high-relevance items to the configured LLM and write
    back what-to-build / effort / difficulty / sub-ratings. Self-disables (clean exit) when no
    provider+key is set, so it's safe to wire into any workflow."""
    from .analyze import run_analysis

    run_analysis(limit=args.limit, force=args.force)


def cmd_jobmatch(args: argparse.Namespace) -> None:
    """Wave 7: rate stored job listings against the saved résumé (section='jobs' only). The Jobs
    counterpart to `analyze` — own prompt, own write-back, no scoring. Self-disables cleanly when
    no LLM provider+key is set (eligibility pre-filtering still ran at scrape time)."""
    from .jobmatch import run_jobmatch

    run_jobmatch(limit=args.limit, force=args.force)


def cmd_rescore(args: argparse.Namespace) -> None:
    """Phase 9: recompute opportunity_score for every analyzed item from stored sub-ratings +
    signals. No LLM — run it freely after tweaking the scoring weights in app/scoring.py."""
    from .scoring import run_rescore

    run_rescore()


def cmd_recommend(args: argparse.Namespace) -> None:
    """Phase 10: print ranked "what should I build next?" buckets over the scored items."""
    from .recommend import run_recommend

    run_recommend(per_bucket=args.per_bucket)


def cmd_serve(args: argparse.Namespace) -> None:
    """Launch the local web UI (§16). Import uvicorn lazily so `scrape`/`show` don't
    require the web deps to be installed."""
    import uvicorn

    from .config import settings

    host, port = args.host or settings.web_host, args.port or settings.web_port
    print(f"[serve] http://{host}:{port}  (Ctrl+C to stop)")
    uvicorn.run("app.api:app", host=host, port=port, log_level="info")


def cmd_show(args: argparse.Namespace) -> None:
    conn = db.connect()
    db.init_schema(conn)
    rows = conn.execute(
        """
        SELECT i.id, i.category, i.domains, i.reward_currency, i.reward_amount,
               i.personal_status, i.listing_status, i.title, i.canonical_url,
               i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         ORDER BY i.id DESC
         LIMIT ?
        """,
        (args.limit,),
    ).fetchall()
    conn.close()

    if not rows:
        print("(no items yet — run `python -m app.cli scrape` first)")
        return

    for r in rows:
        if r["reward_amount"]:
            amt = r["reward_amount"]
            # Whole numbers print clean ("150,000"); sub-unit prices keep cents so a
            # real $0.50 micro-price doesn't render as a misleading "0".
            num = f"{amt:,.0f}" if amt == int(amt) else f"{amt:,.2f}"
            reward = f"{r['reward_currency'] or '?'} {num}"
        else:
            reward = "—"
        title = (r["title"] or "")[:66]
        # Domains tag makes the sample eyeball-able for the re-scope quality check.
        try:
            doms = json.loads(r["domains"]) if r["domains"] else []
        except (TypeError, ValueError):
            doms = []
        dtag = ("  {" + ",".join(doms) + "}") if doms else ""
        # A ×N badge means N sources reported this one listing (dedup at work); a ⚠ dup→
        # marker means it was flagged as a possible duplicate of another item for review.
        sources = f"×{r['source_count']}" if r["source_count"] and r["source_count"] > 1 else "  "
        dup = f"  ⚠ dup→#{r['possible_duplicate_of']}" if r["possible_duplicate_of"] else ""
        print(
            f"#{r['id']:>4}  [{r['category']:<11}] {reward:>12}  {sources:>3}  "
            f"{r['personal_status']}/{r['listing_status']}  {title}{dtag}{dup}"
        )
        print(f"        {r['canonical_url']}")


def _use_utf8_stdout() -> None:
    """Windows consoles often default to cp1252, but our output includes ₹ and
    arbitrary Unicode issue titles (emoji, non-Latin scripts). Force UTF-8 so
    printing never crashes on a stray character."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def main() -> None:
    _use_utf8_stdout()
    parser = argparse.ArgumentParser(
        prog="project-finder", description="Project sourcing & scoring tool"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scrape = sub.add_parser("scrape", help="fetch from sources and store into the DB")
    p_scrape.add_argument(
        "--sources", nargs="*",
        help=f"explicit source subset (overrides --section). known: {', '.join(SOURCES)}",
    )
    p_scrape.add_argument(
        "--section", choices=list(SECTION_SOURCES),
        help="scan a whole section's source group (default: ideas)",
    )
    p_scrape.set_defaults(func=cmd_scrape)

    p_show = sub.add_parser("show", help="print the most recent items")
    p_show.add_argument("--limit", type=int, default=20)
    p_show.set_defaults(func=cmd_show)

    p_analyze = sub.add_parser("analyze", help="run LLM opportunity analysis on new items (Phase 8)")
    p_analyze.add_argument(
        "--limit", type=int, help="max items to analyze this run (default: LLM_MAX_ANALYZE_PER_RUN)"
    )
    p_analyze.add_argument(
        "--force", action="store_true", help="re-analyze items even if already analyzed"
    )
    p_analyze.set_defaults(func=cmd_analyze)

    p_jobmatch = sub.add_parser("jobmatch", help="rate stored jobs against your résumé (Wave 7)")
    p_jobmatch.add_argument(
        "--limit", type=int, help="max jobs to match this run (default: LLM_MAX_ANALYZE_PER_RUN)"
    )
    p_jobmatch.add_argument(
        "--force", action="store_true", help="re-match jobs even if already matched"
    )
    p_jobmatch.set_defaults(func=cmd_jobmatch)

    p_rescore = sub.add_parser("rescore", help="recompute opportunity scores, no LLM (Phase 9)")
    p_rescore.set_defaults(func=cmd_rescore)

    p_recommend = sub.add_parser("recommend", help="print ranked build-next recommendations (Phase 10)")
    p_recommend.add_argument("--per-bucket", type=int, default=5, help="items per bucket (default 5)")
    p_recommend.set_defaults(func=cmd_recommend)

    p_serve = sub.add_parser("serve", help="launch the local web UI")
    p_serve.add_argument("--host", help="bind host (default: WEB_HOST or 127.0.0.1)")
    p_serve.add_argument("--port", type=int, help="bind port (default: WEB_PORT or 8000)")
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
