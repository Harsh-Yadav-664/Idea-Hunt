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
from .sources.amazon import AmazonSource
from .sources.algora import AlgoraSource
from .sources.arbeitnow import ArbeitnowSource
from .sources.ats import AshbySource, GreenhouseSource, LeverSource, SmartRecruitersSource
from .sources.devpost import DevpostSource
from .sources.freelancer import FreelancerSource
from .sources.github import GitHubSource
from .sources.google_careers import GoogleCareersSource
from .sources.himalayas import HimalayasSource
from .sources.internshala import InternshalaSource
from .sources.hn import HackerNewsSource
from .sources.indeed_api import IndeedAPISource
from .sources.jobscrape import CutshortSource, IndeedSource, NaukriSource, WellfoundSource
from .sources.jooble import JoobleSource
from .sources.kaggle import KaggleSource
from .sources.linkedin import LinkedInSource
from .sources.opire import OpireSource
from .sources.producthunt import ProductHuntSource
from .sources.reddit import RedditSource
from .sources.remoteok import RemoteOKSource
from .sources.remoteboards import JobicySource, WeWorkRemotelySource, WorkingNomadsSource
from .sources.remotive import RemotiveSource
from .sources.simplify import SimplifySource
from .sources.superteam import SuperteamSource
from .sources.themuse import TheMuseSource
from .sources.trustmrr import TrustMRRSource
from .sources.unstop import UnstopSource
from .sources.upwork import UpworkSource
from .sources.workday import WorkdaySource
from .sources.yc_rfs import YCRFSSource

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
    # Ideas — direct paid tasks (Wave 9): client briefs / funded bounties you build and submit
    "freelancer": FreelancerSource,
    "opire": OpireSource,
    "superteam": SuperteamSource,
    # Ideas — proven products with verified revenue / sale price, and curated startup requests
    "trustmrr": TrustMRRSource,
    "yc_rfs": YCRFSSource,
    # Competitions
    "devpost": DevpostSource,
    "kaggle": KaggleSource,
    # Jobs — big-company career sites (official, keyless)
    "workday": WorkdaySource,
    "amazon": AmazonSource,
    "google": GoogleCareersSource,
    # Jobs — India boards (keyless)
    "indeed": IndeedAPISource,
    "internshala": InternshalaSource,
    "unstop": UnstopSource,
    "linkedin": LinkedInSource,
    # Jobs — company ATS boards (curated companies, keyless)
    "greenhouse": GreenhouseSource,
    "lever": LeverSource,
    "ashby": AshbySource,
    "smartrecruiters": SmartRecruitersSource,
    # Jobs — curated new-grad / internship lists + remote boards (keyless)
    "simplify": SimplifySource,
    "remoteok": RemoteOKSource,
    "arbeitnow": ArbeitnowSource,
    "themuse": TheMuseSource,
    "himalayas": HimalayasSource,
    "remotive": RemotiveSource,
    "jobicy": JobicySource,
    "weworkremotely": WeWorkRemotelySource,
    "workingnomads": WorkingNomadsSource,
    # Jobs — key-gated aggregators
    "adzuna": AdzunaSource,
    "jooble": JoobleSource,
    # Jobs — best-effort JS sites via the Obscura headless browser
    "naukri": NaukriSource,
    "wellfound": WellfoundSource,
    "cutshort": CutshortSource,
    "indeed_web": IndeedSource,
}

# Wave 4 sections: the default scan hits Ideas only; Competitions and Jobs are opt-in scans that
# each target their own source group (mirrors the DB `section` axis so a scan and its feed agree).
IDEA_SOURCES = ["hackernews", "reddit", "github", "upwork", "producthunt", "algora",
                "freelancer", "opire", "superteam", "trustmrr", "yc_rfs"]
COMPETITION_SOURCES = ["devpost", "kaggle"]
JOB_SOURCES = [
    # Official company career sites — most trustworthy, big companies
    "workday", "amazon", "google", "greenhouse", "lever", "ashby", "smartrecruiters",
    # India fresher / campus boards
    "indeed", "internshala", "unstop", "linkedin",
    # Curated new-grad + internship lists, remote boards
    "simplify", "remoteok", "arbeitnow", "themuse", "himalayas", "remotive",
    "jobicy", "weworkremotely", "workingnomads",
    # Key-gated aggregators — self-skip when keys absent
    "adzuna", "jooble",
    # Best-effort JS sites — self-skip when disabled or Obscura absent
    "naukri", "wellfound", "cutshort",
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

    from . import scan

    section = getattr(args, "section", None) or "ideas"
    stats = scan.scrape([SOURCES[n]() for n in names], getattr(args, "limit", None))
    stored = stats["inserted"] + stats["merged"] + stats["updated"] + stats["flagged"]
    print(
        f"[scrape] done — fetched={stats['fetched']} skipped={stats['skipped']} "
        f"capped={stats['capped']} stored={stored} "
        f"(inserted={stats['inserted']} merged={stats['merged']} "
        f"updated={stats['updated']} flagged={stats['flagged']}) "
        f"closed={stats['closed']} source_errors={stats['source_errors']}"
    )
    if getattr(args, "analyze", False):
        _, _, analyze_cap = scan.caps(getattr(args, "limit", None))
        if section == "jobs" and not args.sources:
            from .jobmatch import run_jobmatch

            run_jobmatch(limit=analyze_cap)
        else:
            from .analyze import run_analysis

            run_analysis(section=None if args.sources else section, limit=analyze_cap)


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


def cmd_cleanideas(args: argparse.Namespace) -> None:
    """Apply the Ideas legitimacy rules (paid task / demand / product, else hidden) to rows stored by
    earlier scans, then refresh self scores. No LLM, no network. --dry-run only lists what it would hide."""
    from .ideaquality import run_reclassify
    from .selfscore import run_selfscore

    res = run_reclassify(dry_run=args.dry_run)
    for _id, src, title in res["hidden_rows"][:40]:
        print(f"  hide #{_id} [{src}] {title[:70]}")
    verb = "would hide" if args.dry_run else "hid"
    print(f"[cleanideas] {verb} {res['hidden']} of {res['total']} open idea(s); kept "
          f"paid_task={res['paid_task']} demand={res['demand']} product={res['product']}")
    if not args.dry_run:
        run_selfscore()


def cmd_cleanjobs(args: argparse.Namespace) -> None:
    """Retroactively apply today's deterministic job gates (senior/experience, scam, grad-batch) to
    jobs already stored by earlier scans, closing the ones that fail. No LLM, no network. Use
    --dry-run to preview."""
    from . import jobfilter, jobquality

    conn = db.connect()
    db.init_schema(conn)
    grad_year = int(db.get_profile(conn).get("grad_year") or 2027)
    rows = conn.execute(
        "SELECT id, title, description FROM items WHERE section='jobs' AND listing_status='open'"
    ).fetchall()
    hits: list[tuple[int, str, str]] = []
    for r in rows:
        desc = r["description"] or ""
        for check in (lambda: jobfilter.job_ineligible(r["title"], desc),
                      lambda: (jobquality.non_tech_role(r["title"]), "non-tech-role"),
                      lambda: jobquality.scam_check(r["title"], desc),
                      lambda: jobquality.batch_check(r["title"], desc, grad_year)):
            drop, reason = check()
            if drop:
                hits.append((r["id"], reason, r["title"]))
                break
    for _id, reason, title in hits[:40]:
        print(f"  #{_id} [{reason}] {title[:70]}")
    if not args.dry_run and hits:
        conn.executemany("UPDATE items SET listing_status='closed' WHERE id=?", [(h[0],) for h in hits])
        conn.commit()
    verb = "would close" if args.dry_run else "closed"
    print(f"[cleanjobs] {verb} {len(hits)} of {len(rows)} open job(s)")
    conn.close()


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
    p_scrape.add_argument(
        "--limit", type=int, help="display cap for this scan (default SCAN_ITEM_CAP; store = limit x SCAN_OVERFETCH_FACTOR)"
    )
    p_scrape.add_argument(
        "--analyze", action="store_true",
        help="after scraping, vet the pool with the LLM (jobmatch for --section jobs), same as the UI Run button",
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

    p_ci = sub.add_parser("cleanideas", help="hide stored ideas that fail the legitimacy rules (no LLM)")
    p_ci.add_argument("--dry-run", action="store_true", help="only list what would be hidden")
    p_ci.set_defaults(func=cmd_cleanideas)

    p_clean = sub.add_parser("cleanjobs", help="close stored jobs that fail the current scam/batch/seniority gates (no LLM)")
    p_clean.add_argument("--dry-run", action="store_true", help="only list what would be closed")
    p_clean.set_defaults(func=cmd_cleanjobs)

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
