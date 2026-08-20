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
from .sources.github import GitHubSource
from .sources.hn import HackerNewsSource
from .sources.kaggle import KaggleSource
from .sources.reddit import RedditSource

# Source registry — new sources register here. `scrape` runs all of them by default;
# `scrape --sources hackernews` runs a subset. Sources needing creds (reddit, kaggle)
# self-skip with a notice when their .env values are blank, so a no-config run still works.
SOURCES = {
    "hackernews": HackerNewsSource,
    "reddit": RedditSource,
    "github": GitHubSource,
    "kaggle": KaggleSource,
}


def cmd_scrape(args: argparse.Namespace) -> None:
    names = args.sources or list(SOURCES)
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
        "--sources", nargs="*", help=f"subset to run (default: all — {', '.join(SOURCES)})"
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
