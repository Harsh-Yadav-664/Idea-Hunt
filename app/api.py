"""Phase 6/11/12 web UI backend (§14 step 5-6, §16).

A thin FastAPI layer over the db read/triage functions — no business logic lives here.
JSON endpoints (list + facets, recommendations, detail, status update) feed one static
page (`web/index.html`). SQLite is single-writer, but this is a local single-user tool,
so a fresh connection per request is simplest and safe.

Run it with `python -m app.cli serve`.
"""

from __future__ import annotations

import csv
import io
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import db
from .config import settings
from .recommend import recommendations

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="Project Finder")


class StatusUpdate(BaseModel):
    status: str


class ProfileUpdate(BaseModel):
    # All optional: saving prefs alone must never wipe the résumé, and vice-versa (db.save_profile
    # treats None as "leave as-is"). The UI sends the whole panel, but partial saves are valid.
    resume_text: str | None = None
    grad_year: int | None = None
    work_mode_pref: str | None = None
    locations: str | None = None
    preferred_roles: str | None = None
    expected_salary: str | None = None


def _as_dict(row) -> dict:
    """sqlite3.Row → plain dict (Row iterates values, not key/value pairs)."""
    return {k: row[k] for k in row.keys()}


def _loads(raw) -> list:
    """Parse a stored JSON-array column into a list for the client, tolerating NULL/garbage."""
    if not raw:
        return []
    try:
        val = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return val if isinstance(val, list) else []


# ── Wave 5 feed diversity cap ──────────────────────────────────────────────────────────
# Topics ranked specific → generic. _primary_topic picks the FIRST match, so an n8n item is
# "n8n" (not the broader "automation") and can't dodge the per-topic cap through a generic tag.
_TOPIC_ORDER = ("n8n", "rag", "agents", "ml", "ai", "web", "cybersecurity", "devops", "data",
                "automation", "scripts", "tools")


def _primary_topic(item: dict) -> str:
    """The item's most-specific topic for the diversity cap; falls back to its first raw
    domain, then 'other' (an unclassified item is its own bucket, never lumped in with a topic)."""
    domains = item.get("domains") or []
    for topic in _TOPIC_ORDER:
        if topic in domains:
            return topic
    return domains[0] if domains else "other"


def _diversify(items: list[dict], *, limit: int, max_share: float) -> list[dict]:
    """De-flood the feed: keep items best-first (as already ranked) but cap any single topic at
    ~`max_share` of the display `limit`. Wave 6 — to FILL THE LIMIT, over-cap items are no longer
    dropped: after the capped pass, any free slots are backfilled from the skipped over-cap items
    (still best-first), so the feed always reaches `limit` when enough items exist. The cap now
    only REORDERS (pushing a flooding topic's surplus down), it never shrinks the feed. Returns at
    most `limit` items."""
    if limit <= 0:
        return []
    if max_share >= 1.0 or len(items) <= 1:
        return items[:limit]
    per_topic_cap = max(1, round(limit * max_share))
    chosen: list[dict] = []
    overflow: list[dict] = []
    counts: dict[str, int] = {}
    for it in items:
        if len(chosen) >= limit:
            break
        topic = _primary_topic(it)
        if counts.get(topic, 0) >= per_topic_cap:
            overflow.append(it)  # over-cap for now — a backfill candidate, not a drop
            continue
        chosen.append(it)
        counts[topic] = counts.get(topic, 0) + 1
    if len(chosen) < limit and overflow:
        chosen.extend(overflow[: limit - len(chosen)])
    return chosen


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/items")
def api_items(
    category: str | None = None,
    section: str | None = None,
    signal: str | None = None,
    domain: str | None = None,
    status: str | None = None,
    currency: str | None = None,
    min_usd: float | None = None,
    max_usd: float | None = None,
    min_score: float | None = None,
    max_hours: float | None = None,
    difficulty: str | None = None,
    build_type: str | None = None,
    kind: str | None = None,
    sort: str | None = None,
    show_hidden: bool = False,
    limit: int = 200,
) -> dict:
    """The data behind the Market Radar: filtered rows + signal/domain counts for the badges.

    `section` (ideas / competitions / jobs) scopes both the rows and every count, so switching
    sections gives a self-consistent view (Ideas badges never count competition rows)."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        rows = db.list_items(
            conn, category=category, section=section, signal=signal, domain=domain,
            personal_status=status, currency=currency, min_usd=min_usd, max_usd=max_usd,
            min_score=min_score, max_hours=max_hours, difficulty=difficulty,
            build_type=build_type, kind=kind, sort=sort, show_hidden=show_hidden, limit=limit,
        )
        facets = db.facet_counts(conn, section=section, show_hidden=show_hidden)
        categories = db.category_counts(conn, section=section, show_hidden=show_hidden)
        items = []
        for r in rows:
            d = _as_dict(r)
            d["signals"] = _loads(r["signals"])
            d["domains"] = _loads(r["domains"])
            d["technologies"] = _loads(r["technologies"])
            items.append(d)
        # On the default mixed feed (not the debug show_hidden view, and no explicit domain
        # filter) cap any one topic's share so n8n can't flood it, trimming to the display cap.
        # A domain filter means the user chose that topic — show it all, uncapped. Counts/facets
        # above stay over the full vetted pool, so the badges still reflect everything.
        if not show_hidden and not domain and not kind:
            items = _diversify(items, limit=min(limit, settings.scan_item_cap),
                               max_share=settings.feed_topic_max_share)
        return {"items": items, "signals": facets["signals"],
                "domains": facets["domains"], "build_types": facets["build_types"],
                "kinds": facets["kinds"],
                "categories": categories, "total": facets["total"]}
    finally:
        conn.close()


@app.get("/api/items/export")
def api_export(
    category: str | None = None,
    section: str | None = None,
    signal: str | None = None,
    domain: str | None = None,
    status: str | None = None,
    currency: str | None = None,
    min_usd: float | None = None,
    max_usd: float | None = None,
    min_score: float | None = None,
    max_hours: float | None = None,
    difficulty: str | None = None,
    build_type: str | None = None,
    sort: str | None = None,
    show_hidden: bool = False,
    limit: int = 500,
):
    """Export current filtered view as a downloadable CSV file.

    Accepts the same filter parameters as /api/items. The browser's Content-Disposition
    header triggers a file-save dialog automatically — no JS library needed on the client.
    """
    from fastapi.responses import StreamingResponse

    conn = db.connect()
    try:
        db.init_schema(conn)
        rows = db.list_items(
            conn, category=category, section=section, signal=signal, domain=domain,
            personal_status=status, currency=currency, min_usd=min_usd, max_usd=max_usd,
            min_score=min_score, max_hours=max_hours, difficulty=difficulty,
            build_type=build_type, sort=sort, show_hidden=show_hidden, limit=limit,
        )
    finally:
        conn.close()

    _CSV_COLS = [
        "id", "title", "category", "section", "build_type", "domains", "signals",
        "reward_amount", "reward_currency", "reward_usd",
        "valuation_amount", "valuation_currency",
        "est_earning_low", "est_earning_high", "earning_currency", "earning_model",
        "opportunity_score", "difficulty", "est_hours",
        "problem", "canonical_url", "analyzed_at", "last_seen_at",
    ]

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_COLS, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        row = {k: r[k] for k in _CSV_COLS if k in r.keys()}
        # Flatten JSON-array columns to comma-separated strings for readability
        for col in ("domains", "signals"):
            val = _loads(r[col]) if col in r.keys() else []
            row[col] = ", ".join(val)
        writer.writerow(row)

    buf.seek(0)
    filename = f"market-radar-{datetime.now().strftime('%Y%m%d-%H%M')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/recommendations")
def api_recommendations(per_bucket: int = 5) -> dict:
    """Phase 10 buckets — the "what should I build next?" view."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        return {"buckets": recommendations(conn, per_bucket=per_bucket)}
    finally:
        conn.close()



@app.get("/api/items/{item_id}")
def api_item_detail(item_id: int) -> dict:
    """Phase 12 opportunity detail: the full row + parsed analysis + price/market evidence
    (item_sources) + fuzzy-linked siblings."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        row = db.get_item(conn, item_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"no item #{item_id}")
        item = _as_dict(row)
        for col in ("signals", "domains", "technologies"):
            item[col] = _loads(row[col])
        analysis = None
        if row["analysis_json"]:
            try:
                analysis = json.loads(row["analysis_json"])
            except (TypeError, ValueError):
                analysis = None
        return {
            "item": item,
            "analysis": analysis,
            "sources": [_as_dict(s) for s in db.item_sources(conn, item_id)],
            "siblings": [_as_dict(s) for s in db.duplicate_siblings(conn, item_id)],
        }
    finally:
        conn.close()


@app.post("/api/items/{item_id}/status")
def api_set_status(item_id: int, body: StatusUpdate) -> dict:
    """Inline triage (§12). 400 on an unknown status, 404 on an unknown item."""
    if body.status not in db.VALID_PERSONAL_STATUS:
        raise HTTPException(status_code=400, detail=f"invalid status: {body.status}")
    conn = db.connect()
    try:
        db.init_schema(conn)
        ok = db.set_personal_status(conn, item_id, body.status)
        conn.commit()
        if not ok:
            raise HTTPException(status_code=404, detail=f"no item #{item_id}")
        return {"id": item_id, "status": body.status}
    finally:
        conn.close()


# ── Wave 7 Jobs: résumé profile + the dedicated jobs feed (parallel to /api/items) ──────
# The Jobs tab is its own world: the résumé is supplied ONCE here (GET/POST /api/profile), a
# PDF can be parsed to editable text (POST /api/profile/resume) without being auto-saved, and
# the feed is served by the dedicated db.list_jobs projection so the Ideas feed stays untouched.

def _job_analysis(raw) -> dict:
    """Lift the résumé-match detail out of a job's analysis_json for the card: matched/gap skills,
    the one-line reason, the 2027-timing note, the salary period, and the location_fit label (the
    LLM's india/remote/foreign call, which the card badge prefers over its own guess — it catches
    region-locked "remote — US only" roles the deterministic label can't). The scalar columns (tier,
    score, role_type, company_tier, deadline, valuation) are already on the row — this is only the
    rich JSON-only detail. Tolerates NULL/garbage (an unrated job simply has no match detail yet)."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    salary = data.get("salary") if isinstance(data.get("salary"), dict) else {}
    return {
        "reason": data.get("reason"),
        "timing_note": data.get("timing_note"),
        "matched_skills": data.get("matched_skills") or [],
        "skill_gaps": data.get("skill_gaps") or [],
        "salary_period": salary.get("period"),
        "location_fit": data.get("location_fit"),
    }


@app.get("/api/profile")
def api_get_profile() -> dict:
    """The saved résumé + placement preferences (grad-year, work-mode, locations). Always returns a
    profile — a fresh DB yields the defaults (grad_year 2027) with has_resume=false for the banner."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        return db.get_profile(conn)
    finally:
        conn.close()


@app.post("/api/profile")
def api_save_profile(body: ProfileUpdate) -> dict:
    """Upsert the singleton profile. Fields left null are untouched, so this is safe for both the
    full-panel save and a résumé-only or prefs-only save. Returns the resulting profile."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        prof = db.save_profile(
            conn,
            resume_text=body.resume_text,
            grad_year=body.grad_year,
            work_mode_pref=body.work_mode_pref,
            locations=body.locations,
            preferred_roles=body.preferred_roles,
            expected_salary=body.expected_salary,
        )
        conn.commit()
        return prof
    finally:
        conn.close()


@app.post("/api/profile/resume")
async def api_upload_resume(file: UploadFile = File(...)) -> dict:
    """Multipart PDF → extracted text for the client's editable textarea. Deliberately does NOT
    save: the user reviews the parsed text and commits it via POST /api/profile, so the résumé
    stays editable and is never auto-stored. 422 with an actionable message when the PDF can't be
    read (encrypted / scanned image / pypdf missing) — the UI tells the user to paste text instead."""
    from .resume import ResumeExtractError, extract_pdf_text

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload.")
    try:
        text = extract_pdf_text(data)
    except ResumeExtractError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not text.strip():
        raise HTTPException(
            status_code=422,
            detail="No text found in that PDF (it may be a scanned image). "
                   "Paste your résumé text into the box instead.",
        )
    return {"text": text, "filename": file.filename}


@app.get("/api/jobs")
def api_jobs(
    role_type: str | None = None,
    work_mode: str | None = None,
    match_tier: str | None = None,
    company_tier: str | None = None,
    eligible_only: bool = True,
    include_expired: bool = False,
    limit: int = 200,
    location: str = "smart",
    include_ignored: bool = False,
    kind: str = "jobs",
    sort: str = "best",
    max_age_days: int | None = None,
    ppo_only: bool = False,
    winter_only: bool = False,
    min_lpa: float | None = None,
) -> dict:
    """The Jobs feed: eligible, fresh, non-expired listings with direct apply links, each carrying a
    deterministic priority (row["rank"]: score, label, parts, package, posted age, 2027 fit, PPO /
    winter flags). `kind` = jobs | internships | all. Returns the jobs, per-tab counts, the filter
    facets, and whether a résumé is saved (drives the UI banner)."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        common = dict(role_type=role_type, work_mode=work_mode, match_tier=match_tier,
                      company_tier=company_tier, eligible_only=eligible_only,
                      include_expired=include_expired, location=location,
                      include_ignored=include_ignored, max_age_days=max_age_days, min_lpa=min_lpa)
        rows, alts = db.list_jobs_with_alts(conn, kind=kind, sort=sort, limit=limit,
                                            ppo_only=ppo_only, winter_only=winter_only, **common)
        counts = {k: db.list_jobs_with_alts(conn, kind=k, limit=5000, **common)[0]
                  for k in ("jobs", "internships", "all")}
        interns = counts["internships"]
        tabs = {k: len(v) for k, v in counts.items()}
        tabs.update(ppo=sum(1 for d in interns if d["rank"]["ppo"]),
                    winter=sum(1 for d in interns if d["rank"]["winter"]),
                    big=sum(1 for d in counts["all"] if d["rank"]["company_tier"] == "big"))
        from . import jobquality

        prof = db.get_profile(conn)
        jobs = []
        for d in rows:
            d = dict(d)
            d["alts"] = alts.get(d["id"], [])
            if d.get("match_score") is None:  # unrated → free résumé-overlap hint for the card
                d["prescore"] = jobquality.prescore(
                    d["title"], d.get("description") or "", prof.get("resume_text") or "",
                    prof.get("preferred_roles") or "")
            d["match"] = _job_analysis(d.pop("analysis_json", None))
            d["description"] = (d.get("description") or "")[:600]
            jobs.append(d)
        return {
            "jobs": jobs,
            "tabs": tabs,
            "facets": db.job_facets(conn, include_expired=include_expired),
            "has_resume": prof["has_resume"],
            "grad_year": prof.get("grad_year") or 2027,
        }
    finally:
        conn.close()


@app.get("/api/jobs/export")
def api_jobs_export(
    role_type: str | None = None,
    work_mode: str | None = None,
    match_tier: str | None = None,
    company_tier: str | None = None,
    eligible_only: bool = True,
    include_expired: bool = False,
    limit: int = 500,
    location: str = "smart",
    kind: str = "jobs",
    sort: str = "best",
    max_age_days: int | None = None,
    ppo_only: bool = False,
    winter_only: bool = False,
    min_lpa: float | None = None,
):
    """Export the current filtered Jobs view (same filters/sort as /api/jobs) as a CSV file."""
    from fastapi.responses import StreamingResponse

    conn = db.connect()
    try:
        db.init_schema(conn)
        rows = db.list_jobs(
            conn, role_type=role_type, work_mode=work_mode, match_tier=match_tier,
            company_tier=company_tier, eligible_only=eligible_only,
            include_expired=include_expired, limit=limit, location=location, kind=kind, sort=sort,
            max_age_days=max_age_days, ppo_only=ppo_only, winter_only=winter_only, min_lpa=min_lpa,
        )
        jobs = []
        for r in rows:
            d = dict(r)
            d["match"] = _job_analysis(d.pop("analysis_json", None))
            rk = d.get("rank") or {}
            d.update(priority=rk.get("score"), priority_label=rk.get("label"), package=rk.get("pay_label"),
                     posted_days_ago=rk.get("age_days"), batch_fit=rk.get("grad_fit"),
                     company_size=rk.get("company_tier"), ppo=rk.get("ppo"), winter=rk.get("winter"),
                     sources=d.get("sources"))
            jobs.append(d)
    finally:
        conn.close()

    _CSV_COLS = [
        "priority", "priority_label", "id", "title", "company", "company_size", "location", "role_type",
        "work_mode", "package", "posted_days_ago", "batch_fit", "ppo", "winter", "sources",
        "company_tier", "match_score", "match_tier", "experience_required_years",
        "application_deadline", "valuation_amount", "valuation_currency",
        "posted_date", "canonical_url", "is_expired", "created_at",
        "reason", "timing_note", "matched_skills", "skill_gaps", "location_fit"
    ]

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_COLS, extrasaction="ignore")
    writer.writeheader()
    for job in jobs:
        row = {k: job.get(k) for k in _CSV_COLS if k in job.keys()}
        
        # Merge match details into the row
        match_info = job.get("match", {})
        for k in ("reason", "timing_note", "location_fit"):
            row[k] = match_info.get(k)
        
        # Flatten array columns
        for col in ("matched_skills", "skill_gaps"):
            val = match_info.get(col) or []
            row[col] = ", ".join(val)
            
        writer.writerow(row)

    buf.seek(0)
    filename = f"market-jobs-{datetime.now().strftime('%Y%m%d-%H%M')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



@app.get("/api/jobs/facets")
def api_job_facets(include_expired: bool = False) -> dict:
    """Counts for the Jobs filter chips (role_type / work_mode / match_tier / company_tier +
    eligible/ineligible/unrated), scoped like the default feed so a chip's number matches its view."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        return db.job_facets(conn, include_expired=include_expired)
    finally:
        conn.close()


# ── Run controls: drive the whole pipeline from the browser (§14) ──────────────────────
# The GUI is meant to be the single entry point — "serve once, run everything here" — so a
# user never has to touch the CLI. A background worker thread runs scrape/analyze/rescore and
# the HTTP call returns immediately; the page polls /api/run/status for progress. One run at a
# time (this is a local single-user tool): a second request while busy gets 409. State is kept
# in-process and is intentionally ephemeral — a run's real result lives in the DB, not here.

_RUN_STEPS = ("scrape", "analyze", "rescore")

_run_lock = threading.Lock()
_run_state: dict = {
    "running": False, "step": None, "log": [], "error": None,
    "started_at": None, "finished_at": None,
}


class RunRequest(BaseModel):
    steps: list[str] | None = None    # subset/order of _RUN_STEPS; default: scrape → analyze
    sources: list[str] | None = None  # optional source subset for the scrape step
    section: str | None = None        # section to scan when `sources` is null (ideas/competitions/jobs)
    scan_limit: int | None = None     # override SCAN_ITEM_CAP for this run only (UI scan-limit box)


def _run_set(**kw) -> None:
    with _run_lock:
        _run_state.update(kw)


def _run_log(msg: str) -> None:
    with _run_lock:
        _run_state["log"].append(msg)


def _run_worker(steps: list[str], sources: list[str] | None, scan_limit: int | None = None,
                section: str | None = None) -> None:
    """Execute the requested pipeline steps in order, recording progress into `_run_state`.
    Never raises out of the thread — any failure is captured for the UI to show, and the
    `running` flag is always cleared in `finally` so the controls re-enable."""
    from .cli import SECTION_SOURCES, SOURCES  # source registry (no import cycle: cli never imports api)
    from .config import settings

    # Wave 5 over-fetch → vet-all → show-only-approved. The display cap is the run's scan_limit
    # (UI box) or SCAN_ITEM_CAP; we STORE up to overfetch_factor × that so the AI has a deep pool
    # to judge, ANALYZE the whole stored pool (bounded by the ceiling so a big over-fetch can't run
    # away on tokens), and the feed's is_opportunity=1 filter + display cap surface only the good
    # ones. These are computed before the loop so `analyze` uses them even if `scrape` isn't run.
    from . import scan as scan_mod

    display_cap, store_cap, analyze_cap = scan_mod.caps(scan_limit)

    try:
        for step in steps:
            _run_set(step=step)
            if step == "scrape":
                # Section-scoped scan: an explicit source subset wins; otherwise scan the
                # requested section's group (default Ideas), mirroring the CLI's `--section`.
                names = sources or SECTION_SOURCES.get(section or "ideas", list(SOURCES))
                unknown = [n for n in names if n not in SOURCES]
                if unknown:
                    raise ValueError(f"unknown source(s): {', '.join(unknown)}")

                _run_log(f"Scraping {', '.join(names)} (store cap={store_cap}, "
                         f"display cap={display_cap})…")
                st = scan_mod.scrape([SOURCES[n]() for n in names], scan_limit)
                stored = st["inserted"] + st["merged"] + st["updated"] + st["flagged"]
                msg = (f"Scrape done — fetched {st['fetched']}, stored {stored} "
                       f"(new {st['inserted']}, merged {st['merged']}), closed {st['closed']}")
                if st["source_errors"]:
                    msg += f", {st['source_errors']} source error(s)"
                _run_log(msg)
            elif step == "analyze":
                # Vet the whole freshly-stored pool (not the default LLM_MAX_ANALYZE_PER_RUN=20),
                # so every shown item is AI-judged. Rate limits are handled by the concurrent
                # analyzer's MultiProvider failover + LLM_MIN_INTERVAL_SECONDS spacing.
                if section == "jobs":
                    # Jobs use their own résumé matcher, not the Ideas opportunity analyzer (whose
                    # prompt rejects job posts by design). Same over-fetch cap; own prompt/write-back.
                    from .jobmatch import run_jobmatch

                    _run_log(f"Matching up to {analyze_cap} job(s) against your résumé…")
                    st = run_jobmatch(limit=analyze_cap)
                    if st.get("disabled"):
                        _run_log("Match skipped — no LLM key set (add LLM_PROVIDER + a key in .env).")
                    else:
                        note = "" if st["has_resume"] else " (no résumé saved — add one to rate fit)"
                        _run_log(f"Match done — matched {st['matched']}, failed {st['failed']} "
                                 f"of {st['candidates']} job(s){note}.")
                else:
                    from .analyze import run_analysis

                    _run_log(f"Analyzing up to {analyze_cap} new opportunities with the LLM…")
                    st = run_analysis(section=section, limit=analyze_cap)
                    if st.get("disabled"):
                        _run_log("Analyze skipped — no LLM key set (add LLM_PROVIDER + a key in .env).")
                    else:
                        _run_log(f"Analyze done — analyzed {st['analyzed']}, failed {st['failed']} "
                                 f"of {st['candidates']} candidate(s).")
            elif step == "rescore":
                from .scoring import run_rescore

                _run_log("Recomputing opportunity scores…")
                n = run_rescore()
                _run_log(f"Rescore done — {n} item(s) scored.")
    except Exception as exc:  # surface any failure to the UI; never crash the worker thread
        _run_set(error=f"{type(exc).__name__}: {exc}")
        _run_log(f"Error: {exc}")
    finally:
        _run_set(running=False, step=None,
                 finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


@app.post("/api/run")
def api_run(body: RunRequest) -> dict:
    """Kick off a pipeline run in the background. 400 on an unknown step, 409 if one is
    already in progress. Returns immediately; poll /api/run/status for progress."""
    steps = body.steps or ["scrape", "analyze"]
    bad = [s for s in steps if s not in _RUN_STEPS]
    if bad:
        raise HTTPException(status_code=400, detail=f"unknown step(s): {', '.join(bad)}")
    with _run_lock:
        if _run_state["running"]:
            raise HTTPException(status_code=409, detail="a run is already in progress")
        _run_state.update(
            running=True, step=steps[0], log=[], error=None,
            started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            finished_at=None,
        )
    threading.Thread(
        target=_run_worker,
        args=(steps, body.sources, body.scan_limit, body.section),
        daemon=True,
    ).start()
    return {"started": True, "steps": steps}


@app.get("/api/run/status")
def api_run_status() -> dict:
    """Current/last run state for the page to poll: running flag, current step, log, error."""
    with _run_lock:
        return {**_run_state, "log": list(_run_state["log"])}
