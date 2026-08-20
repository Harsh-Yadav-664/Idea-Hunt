"""Phase 6/11/12 web UI backend (§14 step 5-6, §16).

A thin FastAPI layer over the db read/triage functions — no business logic lives here.
JSON endpoints (list + facets, recommendations, detail, status update) feed one static
page (`web/index.html`). SQLite is single-writer, but this is a local single-user tool,
so a fresh connection per request is simplest and safe.

Run it with `python -m app.cli serve`.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import db
from .recommend import recommendations

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="Project Finder")


class StatusUpdate(BaseModel):
    status: str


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


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/items")
def api_items(
    category: str | None = None,
    signal: str | None = None,
    domain: str | None = None,
    status: str | None = None,
    currency: str | None = None,
    min_usd: float | None = None,
    max_usd: float | None = None,
    min_score: float | None = None,
    max_hours: float | None = None,
    difficulty: str | None = None,
    sort: str | None = None,
    show_hidden: bool = False,
    limit: int = 200,
) -> dict:
    """The data behind the Market Radar: filtered rows + signal/domain counts for the badges."""
    conn = db.connect()
    try:
        db.init_schema(conn)
        rows = db.list_items(
            conn, category=category, signal=signal, domain=domain, personal_status=status,
            currency=currency, min_usd=min_usd, max_usd=max_usd, min_score=min_score,
            max_hours=max_hours, difficulty=difficulty, sort=sort,
            show_hidden=show_hidden, limit=limit,
        )
        facets = db.facet_counts(conn, show_hidden=show_hidden)
        items = []
        for r in rows:
            d = _as_dict(r)
            d["signals"] = _loads(r["signals"])
            d["domains"] = _loads(r["domains"])
            d["technologies"] = _loads(r["technologies"])
            items.append(d)
        return {"items": items, "signals": facets["signals"],
                "domains": facets["domains"], "total": facets["total"]}
    finally:
        conn.close()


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
    scan_limit: int | None = None     # override SCAN_ITEM_CAP for this run only (UI scan-limit box)


def _run_set(**kw) -> None:
    with _run_lock:
        _run_state.update(kw)


def _run_log(msg: str) -> None:
    with _run_lock:
        _run_state["log"].append(msg)


def _run_worker(steps: list[str], sources: list[str] | None, scan_limit: int | None = None) -> None:
    """Execute the requested pipeline steps in order, recording progress into `_run_state`.
    Never raises out of the thread — any failure is captured for the UI to show, and the
    `running` flag is always cleared in `finally` so the controls re-enable."""
    from .cli import SOURCES  # source registry (no import cycle: cli never imports api)

    try:
        for step in steps:
            _run_set(step=step)
            if step == "scrape":
                from .pipeline import run as run_pipeline

                names = sources or list(SOURCES)
                unknown = [n for n in names if n not in SOURCES]
                if unknown:
                    raise ValueError(f"unknown source(s): {', '.join(unknown)}")
                _run_log(f"Scraping {', '.join(names)} (cap={scan_limit or 'default'})…")
                st = run_pipeline([SOURCES[n]() for n in names], scan_cap=scan_limit)
                stored = st["inserted"] + st["merged"] + st["updated"] + st["flagged"]
                msg = (f"Scrape done — fetched {st['fetched']}, stored {stored} "
                       f"(new {st['inserted']}, merged {st['merged']}), closed {st['closed']}")
                if st["source_errors"]:
                    msg += f", {st['source_errors']} source error(s)"
                _run_log(msg)
            elif step == "analyze":
                from .analyze import run_analysis

                _run_log("Analyzing new opportunities with the LLM…")
                st = run_analysis()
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
    threading.Thread(target=_run_worker, args=(steps, body.sources, body.scan_limit), daemon=True).start()
    return {"started": True, "steps": steps}


@app.get("/api/run/status")
def api_run_status() -> dict:
    """Current/last run state for the page to poll: running flag, current step, log, error."""
    with _run_lock:
        return {**_run_state, "log": list(_run_state["log"])}
