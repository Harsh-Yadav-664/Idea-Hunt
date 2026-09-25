"""SQLite storage — owns the schema and all SQL.

Phase 2 adds the `item_sources` audit trail (§7) and turns `db` into a set of
small primitives that the §8 dedup engine (`dedup.py`) composes. `db` decides
*how* to talk to SQLite; `dedup` decides *what* to do. Phase 3 adds the `fx_rates`
daily cache (§11) and starts writing `reward_usd` / `reward_inr` (computed upstream
by `currency.py`, stored here alongside — and only ever with — the reward they price).

Idempotency lives at two levels: `items.canonical_url` is UNIQUE (one row per real
listing) and `item_sources` is UNIQUE per (item, source_name, source_url) (one row
per feed, refreshed on re-scrape — never appended).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from .canonical import normalize_canonical_url
from .category import PAID_BOUNTY, resolve_category
from .config import settings
from .models import RawItem

# Full §7 items table. reward_usd/inr (Phase 3) exist now and stay NULL until then.
# reward_rank records the reliability of whichever source currently owns the stored
# reward, so a later, more-structured source can override it but not vice-versa (§8 step 2).
ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS items (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_url         TEXT    NOT NULL UNIQUE,
    title                 TEXT    NOT NULL,
    category              TEXT    NOT NULL,
    section               TEXT    NOT NULL DEFAULT 'ideas',  -- top-level tab: ideas / competitions / jobs (Wave 4)
    source_category       TEXT,                          -- the source's own default_category (revert target if AI demotes a paid-bounty)
    reward_amount         REAL,
    reward_currency       TEXT,
    reward_rank           INTEGER NOT NULL DEFAULT 0,   -- reliability of the stored reward's source
    reward_usd            REAL,
    reward_inr            REAL,
    valuation_amount      REAL,                          -- reference/historical figure (sold for $X, ARR $Xk)
    valuation_currency    TEXT,
    est_earning_low       REAL,                          -- AI estimate of realistic solo-builder earnings (Wave 3)
    est_earning_high      REAL,
    earning_currency      TEXT,
    earning_model         TEXT,                          -- one_off / recurring / productizable (Wave 3)
    description           TEXT,
    raw_tags              TEXT,                          -- JSON array of source tags/labels
    signals               TEXT,                          -- JSON array of market signals (scope §6)
    domains               TEXT,                          -- JSON array of domains (scope §4)
    technologies          TEXT,                          -- JSON array of technologies (scope §10)
    problem               TEXT,                          -- one-line "what to build" (LLM, Phase 8)
    opportunity_score     REAL,                          -- overall ROI score (Phase 9)
    est_hours             REAL,                          -- estimated build time (Phase 8/9)
    difficulty            TEXT,                          -- easy / medium / hard (Phase 8/9)
    build_type            TEXT,                          -- LLM-inferred build type (n8n-workflow, python-script, …)
    analysis_json         TEXT,                          -- full LLM analysis blob (Phase 8)
    analyzed_at           TEXT,                          -- when analysis last ran (Phase 8)
    posted_date           TEXT,
    first_seen_at         TEXT    NOT NULL,
    last_seen_at          TEXT    NOT NULL,
    personal_status       TEXT    NOT NULL DEFAULT 'new',    -- only you change this (§12)
    listing_status        TEXT    NOT NULL DEFAULT 'open',   -- system-managed (§13)
    possible_duplicate_of INTEGER REFERENCES items(id)       -- fuzzy-match flag (§8 step 3)
);
"""

# §7 item_sources: one row per original listing that fed into an item — the audit trail.
# reward_amount/currency are the *parsed* per-source values (raw_reward_text is the exact
# string); keeping them here is what lets dedup recompute reward preference deterministically.
ITEM_SOURCES_DDL = """
CREATE TABLE IF NOT EXISTS item_sources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    source_name     TEXT    NOT NULL,
    source_url      TEXT    NOT NULL,
    raw_reward_text TEXT,
    reward_amount   REAL,
    reward_currency TEXT,
    fetched_at      TEXT    NOT NULL,
    UNIQUE(item_id, source_name, source_url)
);
"""

# §11 fx_rates: a daily cache of conversion multipliers, one row per (fetch-day, currency).
# rate_to_usd/inr are "how many USD/INR per 1 unit of `currency`", so conversion is a single
# multiply. Keyed by the UTC *fetch day* (not the ECB quote date) so a weekend re-run — when
# the provider echoes Friday's quote date — still finds today's row and never re-hits the API.
FX_RATES_DDL = """
CREATE TABLE IF NOT EXISTS fx_rates (
    date        TEXT NOT NULL,   -- UTC fetch day, YYYY-MM-DD
    currency    TEXT NOT NULL,   -- USD / INR / EUR / GBP
    rate_to_usd REAL NOT NULL,   -- USD per 1 unit of `currency`
    rate_to_inr REAL NOT NULL,   -- INR per 1 unit of `currency`
    PRIMARY KEY (date, currency)
);
"""

# Wave 7 profile: the single résumé/preferences row the Jobs tab matches against. CHECK(id=1)
# makes it a singleton — one user, one profile — so save_profile is a plain upsert on id=1 and
# get_profile never has to disambiguate. Asked for ONCE in the GUI, editable anytime, never
# per-scan (the whole point of storing it). Empty/absent → jobmatch runs eligibility-only.
PROFILE_DDL = """
CREATE TABLE IF NOT EXISTS profile (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    resume_text    TEXT,
    grad_year      INTEGER,
    work_mode_pref TEXT,   -- remote / hybrid / onsite / any (default 'remote-preferred')
    locations      TEXT,   -- comma list the user targets (default 'India, Remote')
    preferred_roles TEXT,  -- specific roles/domains to focus on (e.g. AI/ML, Backend)
    expected_salary TEXT,  -- expected compensation (e.g. $100k, 10LPA)
    updated_at     TEXT
);
"""

INDEXES_DDL = [
    "CREATE INDEX IF NOT EXISTS idx_item_sources_item ON item_sources(item_id);",
    "CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.database_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute(ITEMS_DDL)
    conn.execute(ITEM_SOURCES_DDL)
    conn.execute(FX_RATES_DDL)
    conn.execute(PROFILE_DDL)
    for stmt in INDEXES_DDL:
        conn.execute(stmt)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotent, data-preserving migrations for DBs created by an earlier phase."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    if "reward_rank" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN reward_rank INTEGER NOT NULL DEFAULT 0")

    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(profile)")}
    if "preferred_roles" not in pcols:
        conn.execute("ALTER TABLE profile ADD COLUMN preferred_roles TEXT")
    if "expected_salary" not in pcols:
        conn.execute("ALTER TABLE profile ADD COLUMN expected_salary TEXT")

    # Re-scope Phase 1: the opportunity model — multiple signals/domains/techs per item,
    # plus room for the later LLM analysis/scoring columns. All nullable, additive.
    section_added = "section" not in cols
    is_opportunity_added = "is_opportunity" not in cols
    is_noise_added = "is_noise" not in cols
    for name, decl in (
        ("signals", "TEXT"), ("domains", "TEXT"), ("technologies", "TEXT"), ("problem", "TEXT"),
        ("opportunity_score", "REAL"), ("est_hours", "REAL"), ("difficulty", "TEXT"),
        ("analysis_json", "TEXT"), ("analyzed_at", "TEXT"),
        # Wave 2 columns (2026-08): valuation split + LLM build-type tag
        ("valuation_amount", "REAL"), ("valuation_currency", "TEXT"),
        ("build_type", "TEXT"),
        # Wave 3 columns (2026-08): source_category (revert target when AI demotes a
        # wrongly-green paid-bounty) + the AI's realistic-earning estimate.
        ("source_category", "TEXT"),
        ("est_earning_low", "REAL"), ("est_earning_high", "REAL"),
        ("earning_currency", "TEXT"), ("earning_model", "TEXT"),
        # Wave 4 column (2026-08): top-level section (ideas / competitions / jobs). A constant
        # DEFAULT keeps the ADD COLUMN valid on existing rows; new rows are stamped at ingest.
        ("section", "TEXT NOT NULL DEFAULT 'ideas'"),
        # Wave 5 column (2026-08): the AI's keep/reject verdict, lifted out of analysis_json to a
        # real column so the feed can hide rejects with a plain WHERE (1 = keep, 0 = reject,
        # NULL = not yet analyzed). Hidden-by-default in list_items unless show_hidden.
        ("is_opportunity", "INTEGER"),
        # Wave 6 column (2026-08): deterministic noise verdict (1 = junk, 0/NULL = keep). This is
        # now the feed's visibility gate — NEW noise is dropped at ingest (never stored, so new
        # rows stay NULL), and this column exists to retro-flag the already-stored legacy junk
        # (bug reports / docs / discussion) so the feed hides it without a re-scrape.
        ("is_noise", "INTEGER"),
        # Wave 9 columns (2026-09): deterministic self score (0-100, no LLM) + its breakdown JSON,
        # so items the AI never analyzed still carry a score. See app/selfscore.py.
        ("self_score", "REAL"), ("self_breakdown", "TEXT"),
        # Wave 10 column (2026-09): Ideas legitimacy kind — paid_task / demand / product (see
        # app/ideaquality.py). NULL on jobs/competitions and on rows not yet reclassified.
        ("idea_kind", "TEXT"),
        # Wave 7 columns (2026-08): the Jobs tab. Jobs are a parallel pipeline — their own ingest
        # branch, résumé matcher, and feed — so these are all nullable and only ever set on
        # section='jobs' rows. Four are SOURCE-KNOWN (filled at ingest by the job source, shown even
        # with no LLM key); the rest are written by jobmatch.py from the résumé match. Eligibility
        # REUSES `is_opportunity` (1=eligible for a 2027 new-grad / 0=not), and salary/stipend RIDES
        # valuation_amount/currency — no new columns for either. Ranked by match_score, never the
        # Ideas opportunity_score (jobs are excluded from analyzed_items → scoring/recommend).
        ("company", "TEXT"),                       # source-known: hiring company / org
        ("location", "TEXT"),                      # source-known: posting location string
        ("work_mode", "TEXT"),                     # source-known (matcher may refine): remote/hybrid/onsite
        ("application_deadline", "TEXT"),          # source-known (matcher may parse): ISO close date
        ("role_type", "TEXT"),                     # matcher: internship / new-grad / full-time
        ("experience_required_years", "REAL"),     # matcher: 0 = new-grad-friendly
        ("company_tier", "TEXT"),                  # matcher: big / mid / small / startup
        ("match_tier", "TEXT"),                    # matcher: strong / good / medium / weak
        ("match_score", "REAL"),                   # matcher: 0–100, résumé-weighted (the jobs sort key)
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")

    # Wave 5: backfill is_opportunity for rows analyzed before the column existed, reading the
    # verdict from the stored blob. Done in Python (not json_extract) so a legacy row with a
    # malformed blob degrades to "keep" instead of raising mid-migration. Absent verdict → keep,
    # matching the pre-Wave-5 coercion default, so no previously-visible item silently vanishes.
    if is_opportunity_added:
        for row in conn.execute(
            "SELECT id, analysis_json FROM items WHERE analysis_json IS NOT NULL"
        ).fetchall():
            try:
                blob = json.loads(row["analysis_json"])
                keep = 0 if blob.get("is_opportunity", True) is False else 1
            except (TypeError, ValueError):
                keep = 1
            conn.execute("UPDATE items SET is_opportunity = ? WHERE id = ?", (keep, row["id"]))

    # Wave 6: backfill is_noise by running the deterministic detector over every already-stored
    # row's title + signals (new noise is dropped at ingest, so this only ever touches legacy rows).
    # source_name comes from item_sources, preferring a 'github' source when the item has one so the
    # GitHub-only issue-tracker patterns fire on merged rows too. classify imports only .models, so
    # this local import is cycle-free.
    if is_noise_added:
        from .classify import is_noise

        for row in conn.execute(
            """
            SELECT i.id, i.title, i.signals,
                   (SELECT s.source_name FROM item_sources s
                     WHERE s.item_id = i.id
                     ORDER BY (s.source_name = 'github') DESC, s.fetched_at
                     LIMIT 1) AS source_name
              FROM items i
            """
        ).fetchall():
            try:
                sigs = json.loads(row["signals"]) if row["signals"] else []
            except (TypeError, ValueError):
                sigs = []
            flag = 1 if is_noise(row["title"], sigs, row["source_name"] or "") else 0
            conn.execute("UPDATE items SET is_noise = ? WHERE id = ?", (flag, row["id"]))

    # Wave 4: backfill `section` for rows that predate the column, keyed off the source that
    # fed them (competitions = devpost/kaggle, jobs = remotive) — everything else stays 'ideas'.
    # The `paid-bounty` category promotion hides cash-prize hackathons under `category`, which is
    # exactly why section is a separate axis: a promoted Devpost row still backfills to competitions.
    if section_added:
        conn.execute(
            "UPDATE items SET section = 'competitions' WHERE id IN "
            "(SELECT item_id FROM item_sources WHERE source_name IN ('devpost', 'kaggle'))"
        )
        conn.execute(
            "UPDATE items SET section = 'jobs' WHERE id IN "
            "(SELECT item_id FROM item_sources WHERE source_name = 'remotive')"
        )

    # Backfill source_category for rows that predate the column: the current category IS the
    # source default for everything except paid-bounty (which was derived from a reward, so its
    # origin is unknown — left NULL, and save_analysis simply won't revert those legacy rows).
    conn.execute(
        "UPDATE items SET source_category = category "
        "WHERE source_category IS NULL AND category != ?",
        (PAID_BOUNTY,),
    )

    # Phase 1 stored raw html_urls; Phase 2's identity is the normalized form. Rewrite any
    # rows that differ so re-scrapes match the existing row instead of inserting a duplicate.
    for row in conn.execute("SELECT id, canonical_url FROM items").fetchall():
        norm = normalize_canonical_url(row["canonical_url"])
        if norm != row["canonical_url"]:
            try:
                conn.execute("UPDATE items SET canonical_url = ? WHERE id = ?", (norm, row["id"]))
            except sqlite3.IntegrityError:
                # Normalizing would collide with another (already-normalized) row — that
                # row is the canonical one; leave this stale duplicate for manual cleanup.
                pass


# ── primitives used by dedup.py ────────────────────────────────────────────────

def find_item_by_canonical(conn: sqlite3.Connection, canonical_url: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM items WHERE canonical_url = ?", (canonical_url,)
    ).fetchone()


def titles_in_category(conn: sqlite3.Connection, category: str) -> list[sqlite3.Row]:
    """(id, title) of open items in a category — the fuzzy-match candidate set (§8 step 3)."""
    return conn.execute(
        "SELECT id, title FROM items WHERE category = ? AND listing_status = 'open'",
        (category,),
    ).fetchall()


def insert_item(
    conn: sqlite3.Connection,
    item: RawItem,
    canonical_url: str,
    now: str,
    possible_duplicate_of: int | None = None,
) -> int:
    has_reward = item.reward_amount is not None
    cur = conn.execute(
        """
        INSERT INTO items
            (canonical_url, title, category, section, source_category,
             reward_amount, reward_currency, reward_rank,
             reward_usd, reward_inr, valuation_amount, valuation_currency,
             description, raw_tags, signals, domains, technologies, problem,
             company, location, work_mode, application_deadline,
             posted_date, first_seen_at, last_seen_at, possible_duplicate_of)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            canonical_url, item.title, resolve_category(item.default_category, item.reward_amount),
            item.section, item.default_category,
            item.reward_amount, item.reward_currency, item.reward_rank if has_reward else 0,
            item.reward_usd, item.reward_inr, item.valuation_amount, item.valuation_currency,
            item.description, json.dumps(item.raw_tags or []),
            json.dumps(item.signals or []), json.dumps(item.domains or []),
            json.dumps(item.technologies or []), item.problem,
            item.company, item.location, item.work_mode, item.application_deadline,
            item.posted_date, now, now, possible_duplicate_of,
        ),
    )
    return int(cur.lastrowid)


def merge_into_item(conn: sqlite3.Connection, existing: sqlite3.Row, item: RawItem, now: str) -> None:
    """§8 Step 2: refresh an existing item from a new observation of the same listing.

    Always advances last_seen_at and refreshes descriptive fields (latest wins — titles
    for the same issue barely differ across sources). Reward is overwritten ONLY when the
    incoming source is more reliable (higher rank) than the one that set the stored reward,
    so Algora's clean field beats GitHub's parsed guess but not the reverse. When the reward
    is taken, its `reward_usd`/`reward_inr` (priced upstream in the seam) are taken with it —
    the priced columns must never drift from the reward they price. Taking a reward also
    upgrades category to `paid-bounty` (§9 rule 3) — the only category change after insert,
    and one-way: the reward-less branch never downgrades it. Never touches personal_status,
    first_seen_at, or canonical_url.
    """
    take_reward = item.reward_amount is not None and (
        existing["reward_amount"] is None or item.reward_rank > (existing["reward_rank"] or 0)
    )
    if take_reward:
        conn.execute(
            """
            UPDATE items
               SET title = ?, description = ?, raw_tags = ?, signals = ?, domains = ?,
                   technologies = ?, problem = ?, posted_date = ?, category = ?,
                   reward_amount = ?, reward_currency = ?, reward_rank = ?,
                   reward_usd = ?, reward_inr = ?,
                   valuation_amount = COALESCE(?, valuation_amount),
                   valuation_currency = COALESCE(?, valuation_currency),
                   company = COALESCE(?, company),
                   location = COALESCE(?, location),
                   work_mode = COALESCE(?, work_mode),
                   application_deadline = COALESCE(?, application_deadline),
                   last_seen_at = ?
             WHERE id = ?
            """,
            (
                item.title, item.description, json.dumps(item.raw_tags or []),
                json.dumps(item.signals or []), json.dumps(item.domains or []),
                json.dumps(item.technologies or []), item.problem,
                item.posted_date, PAID_BOUNTY,
                item.reward_amount, item.reward_currency, item.reward_rank,
                item.reward_usd, item.reward_inr,
                item.valuation_amount, item.valuation_currency,
                item.company, item.location, item.work_mode, item.application_deadline,
                now, existing["id"],
            ),
        )
    else:
        conn.execute(
            """
            UPDATE items
               SET title = ?, description = ?, raw_tags = ?, signals = ?, domains = ?,
                   technologies = ?, problem = ?, posted_date = ?,
                   valuation_amount = COALESCE(?, valuation_amount),
                   valuation_currency = COALESCE(?, valuation_currency),
                   company = COALESCE(?, company),
                   location = COALESCE(?, location),
                   work_mode = COALESCE(?, work_mode),
                   application_deadline = COALESCE(?, application_deadline),
                   last_seen_at = ?
             WHERE id = ?
            """,
            (item.title, item.description, json.dumps(item.raw_tags or []),
             json.dumps(item.signals or []), json.dumps(item.domains or []),
             json.dumps(item.technologies or []), item.problem,
             item.posted_date,
             item.valuation_amount, item.valuation_currency,
             item.company, item.location, item.work_mode, item.application_deadline,
             now, existing["id"]),
        )


def add_or_refresh_source(conn: sqlite3.Connection, item_id: int, item: RawItem, now: str) -> str:
    """Insert this feed's row into item_sources, or refresh it if already present.

    Returns "inserted" (a genuinely new source for this item — a cross-source merge) or
    "updated" (the same source seen again — a re-scrape). This distinction is what makes
    the run stats honest about merges vs. no-ops.
    """
    row = conn.execute(
        "SELECT id FROM item_sources WHERE item_id = ? AND source_name = ? AND source_url = ?",
        (item_id, item.source_name, item.source_url),
    ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE item_sources SET raw_reward_text = ?, reward_amount = ?, reward_currency = ?, fetched_at = ? WHERE id = ?",
            (item.raw_reward_text, item.reward_amount, item.reward_currency, now, row["id"]),
        )
        return "updated"
    conn.execute(
        """
        INSERT INTO item_sources
            (item_id, source_name, source_url, raw_reward_text, reward_amount, reward_currency, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (item_id, item.source_name, item.source_url, item.raw_reward_text,
         item.reward_amount, item.reward_currency, now),
    )
    return "inserted"


# ── fx_rates daily cache (§11), used by currency.py ──────────────────────────────

def get_fx_rates(conn: sqlite3.Connection, day: str) -> dict[str, tuple[float, float]]:
    """Cached multipliers for a given UTC day: {currency: (rate_to_usd, rate_to_inr)}.

    Empty dict means "not fetched yet today" — currency.py takes that as its cue to
    hit the provider once and store the result, so we never call out more than once a day.
    """
    rows = conn.execute(
        "SELECT currency, rate_to_usd, rate_to_inr FROM fx_rates WHERE date = ?", (day,)
    ).fetchall()
    return {r["currency"]: (r["rate_to_usd"], r["rate_to_inr"]) for r in rows}


def get_latest_fx_rates(conn: sqlite3.Connection) -> dict[str, tuple[float, float]]:
    """Most recent day's cached multipliers, whatever day that is — the stale fallback
    used when today's fetch fails, so an API blip degrades to slightly-old rates rather
    than wiping every item's priced columns to NULL."""
    row = conn.execute("SELECT MAX(date) AS d FROM fx_rates").fetchone()
    if row is None or row["d"] is None:
        return {}
    return get_fx_rates(conn, row["d"])


def store_fx_rates(conn: sqlite3.Connection, day: str, rates: dict[str, tuple[float, float]]) -> None:
    """Upsert a day's multipliers. INSERT OR REPLACE keeps it idempotent within a day."""
    conn.executemany(
        "INSERT OR REPLACE INTO fx_rates (date, currency, rate_to_usd, rate_to_inr) VALUES (?, ?, ?, ?)",
        [(day, cur, to_usd, to_inr) for cur, (to_usd, to_inr) in rates.items()],
    )


# ── Wave 7 profile: the résumé/prefs the Jobs matcher reads (single row) ──────────────

# Defaults for a profile that's never been saved — a 2027 grad, remote-preferred, India/Remote.
# get_profile returns these so jobmatch and the UI always have sane values before the first save.
_PROFILE_DEFAULTS = {
    "resume_text": "",
    "grad_year": 2027,
    "work_mode_pref": "remote-preferred",
    "locations": "India, Remote",
    "preferred_roles": "",
    "expected_salary": "",
}


def get_profile(conn: sqlite3.Connection) -> dict:
    """The single résumé/preferences row as a dict, filled with defaults when unset or absent.

    Never returns None — a brand-new DB yields the defaults (grad_year 2027, remote-preferred),
    so callers (jobmatch, the /api/profile GET, the UI) don't special-case "no profile yet".
    `has_resume` is a convenience flag the UI uses to show the "add your résumé" banner."""
    row = conn.execute(
        "SELECT resume_text, grad_year, work_mode_pref, locations, preferred_roles, expected_salary, updated_at FROM profile WHERE id = 1"
    ).fetchone()
    prof = dict(_PROFILE_DEFAULTS)
    prof["updated_at"] = None
    if row is not None:
        for k in ("resume_text", "grad_year", "work_mode_pref", "locations", "preferred_roles", "expected_salary", "updated_at"):
            if row[k] is not None:
                prof[k] = row[k]
    prof["has_resume"] = bool((prof.get("resume_text") or "").strip())
    return prof


def save_profile(
    conn: sqlite3.Connection,
    *,
    resume_text: str | None = None,
    grad_year: int | None = None,
    work_mode_pref: str | None = None,
    locations: str | None = None,
    preferred_roles: str | None = None,
    expected_salary: str | None = None,
) -> dict:
    """Upsert the singleton profile row (id=1), touching only the fields supplied (None = leave as
    is, so saving prefs alone never wipes the résumé, and vice-versa). Merges over current values
    then writes the whole row, so the CHECK(id=1) singleton stays consistent. Caller commits;
    returns the resulting profile via get_profile."""
    current = get_profile(conn)
    merged = {
        "resume_text": resume_text if resume_text is not None else current["resume_text"],
        "grad_year": grad_year if grad_year is not None else current["grad_year"],
        "work_mode_pref": work_mode_pref if work_mode_pref is not None else current["work_mode_pref"],
        "locations": locations if locations is not None else current["locations"],
        "preferred_roles": preferred_roles if preferred_roles is not None else current["preferred_roles"],
        "expected_salary": expected_salary if expected_salary is not None else current["expected_salary"],
    }
    conn.execute(
        """
        INSERT INTO profile (id, resume_text, grad_year, work_mode_pref, locations, preferred_roles, expected_salary, updated_at)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            resume_text = excluded.resume_text,
            grad_year = excluded.grad_year,
            work_mode_pref = excluded.work_mode_pref,
            locations = excluded.locations,
            preferred_roles = excluded.preferred_roles,
            expected_salary = excluded.expected_salary,
            updated_at = excluded.updated_at
        """,
        (merged["resume_text"], merged["grad_year"], merged["work_mode_pref"],
         merged["locations"], merged["preferred_roles"], merged["expected_salary"], now_iso()),
    )
    return get_profile(conn)


# ── Phase 6: triage (§12), listing lifecycle (§13), and the UI read query ─────────

# You set these (§12); the scraper never does. Default views hide the two "closed off"
# ones so you don't re-see what you've shipped or dismissed.
VALID_PERSONAL_STATUS = ("new", "interested", "doing", "done", "ignored", "applied")
_HIDDEN_PERSONAL = ("done", "ignored")

# Market Radar sort orders (§14). "radar" is the Wave 6 mixed-feed default: AI-approved
# opportunities float to the top (highlighted tier), then everything orders by score/recency, so
# the plain un-analyzed and LLM-rejected rows fill the limit below. (is_opportunity = 1) is
# compared as a boolean, so both 0 (rejected) and NULL (un-analyzed) fall to the plain tier.
# "score" is the intelligence-first alternative; under DESC, SQLite puts NULL scores last, so
# unanalyzed items sink below scored ones. "effort" lists the shortest builds first while pushing
# unknown-effort (NULL) rows to the end.
_SELF = "COALESCE(i.self_score, 0)"
_BLEND = ("(CASE WHEN i.opportunity_score IS NOT NULL "
          "THEN 0.6 * i.opportunity_score + 0.4 * COALESCE(i.self_score, 0) "
          "ELSE COALESCE(i.self_score, 0) END)")
_SORTS = {
    # One scale for every item: the deterministic self score (money, directness, fit, freshness...), with
    # the AI's verdict as a nudge — approved +8; a rejection is already capped inside the self score.
    # (A hard "AI-approved first" tier let a $40 approved gig outrank an unanalyzed $8,000 bounty.)
    "radar": "(COALESCE(i.self_score, 0) + CASE WHEN i.is_opportunity = 1 THEN 8 ELSE 0 END) DESC, "
             "i.last_seen_at DESC",
    "self": _SELF + " DESC, i.last_seen_at DESC",
    "score": "i.opportunity_score DESC, i.reward_usd DESC, i.last_seen_at DESC",
    "reward": "i.reward_usd DESC, i.last_seen_at DESC",
    "recency": "i.last_seen_at DESC, i.opportunity_score DESC",
    "effort": "i.est_hours IS NULL, i.est_hours ASC, i.opportunity_score DESC",
    # Wave 7 jobs sort: eligible (is_opportunity=1) first, then best résumé match, then recent.
    # match_score/posted_date NULLs sink under DESC, so unrated jobs fall below rated ones.
    "match": "(i.is_opportunity = 1) DESC, i.match_score DESC, i.posted_date DESC, i.last_seen_at DESC",
}


def set_personal_status(conn: sqlite3.Connection, item_id: int, status: str) -> bool:
    """Set an item's personal_status (§12). Returns False for an unknown status or id.

    This is the *only* write to personal_status anywhere — the scraper leaves it alone,
    so your triage always survives a re-scrape (§8 step 4 / §12).
    """
    if status not in VALID_PERSONAL_STATUS:
        return False
    cur = conn.execute("UPDATE items SET personal_status = ? WHERE id = ?", (status, item_id))
    return cur.rowcount > 0


# ── Phase 8 analysis: candidate selection + write-back (§15) ──────────────────────

def items_needing_analysis(
    conn: sqlite3.Connection, *, force: bool = False, section: str | None = None,
    exclude_sections: tuple[str, ...] = (),
) -> list[sqlite3.Row]:
    """Open listings the LLM layer may analyze, best-first, with the fields a prompt needs.

    Default returns only never-analyzed rows (`analyzed_at IS NULL`); `force=True` also
    re-includes analyzed ones (for a prompt/model change). Ordered by a cheap SQL proxy
    for "worth a token" — priced first, then corroborated by more sources, then recent —
    so `analyze` can apply its relevance floor + per-run cap and still front-load the best.
    The final relevance gate lives in `analyze.py` (it reuses the classifier's formula over
    the stored signals/domains/tech), keeping the demand judgment out of raw popularity (§15).

    `section` (ideas/competitions/jobs) scopes analysis to one section's freshly-scanned items,
    so a section scan only spends tokens on the candidates it just fetched (Wave 4).

    `exclude_sections` (Wave 7) drops whole sections regardless of `section` — the Ideas analyzer
    passes `('jobs',)` so a plain `run_analysis(section=None)` (CLI `analyze`, no --section) never
    feeds a job into the résumé-rejecting Ideas prompt. Jobs are matched by jobmatch.py instead."""
    where = ["i.listing_status = 'open'"]
    params: list = []
    if not force:
        where.append("i.analyzed_at IS NULL")
    if section and section != "all":
        where.append("i.section = ?")
        params.append(section)
    for excl in exclude_sections:
        where.append("i.section != ?")
        params.append(excl)
    return conn.execute(
        f"""
        SELECT i.id, i.title, i.description, i.category,
               i.signals, i.domains, i.technologies,
               i.reward_amount, i.reward_currency, i.reward_usd,
               i.valuation_amount, i.valuation_currency,
               i.posted_date, i.canonical_url, i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY i.reward_usd DESC, source_count DESC, i.last_seen_at DESC
        """,
        params,
    ).fetchall()


def save_analysis(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    problem: str | None,
    est_hours: float | None,
    difficulty: str | None,
    build_type: str | None = None,
    analysis_json: str,
    analyzed_at: str | None = None,
    money: dict | None = None,
    is_opportunity: bool | None = None,
) -> None:
    """Write the Phase 8 LLM result back onto an item. `analysis_json` is the full normalized
    blob (incl. sub-ratings); `problem`/`est_hours`/`difficulty`/`build_type` are lifted to
    columns so the UI can filter/sort on them without parsing JSON. `opportunity_score` is set
    separately by the scoring stage, so a re-score never needs another LLM call. Caller commits.

    Wave 5 — `is_opportunity` (the AI's keep/reject verdict) is lifted to its own column so the
    feed can hide rejects with a plain WHERE (see list_items). 1 = keep, 0 = reject; None leaves
    the column untouched (the analyzer always supplies it, so a write always sets it).

    Wave 3 — the AI is authoritative on money. When `money` is supplied (already priced to
    USD/INR by the analyzer), this method reclassifies:
      • AI confirms an *earnable* reward → set reward_* + reward_rank=2, category → paid-bounty.
      • AI says *not earnable* → NULL the reward columns (killing any free-text false-green) and,
        if we'd promoted the row to paid-bounty, revert category to its source_category.
      • Observed *valuation* and the realistic *earning potential* are written in both cases.
    Money never feeds scoring except through reward_usd, so this split is transparent to §9."""
    sets = [
        "problem = ?", "est_hours = ?", "difficulty = ?", "build_type = ?",
        "analysis_json = ?", "analyzed_at = ?",
    ]
    params: list = [
        problem, est_hours, difficulty, build_type, analysis_json, analyzed_at or now_iso(),
    ]

    if is_opportunity is not None:
        sets.append("is_opportunity = ?")
        params.append(1 if is_opportunity else 0)

    if money is not None:
        earnable = money.get("earnable") or {}
        valuation = money.get("valuation") or {}
        potential = money.get("potential") or {}

        # Realistic earning potential — informational only, never scored (the demotivation fix).
        sets += [
            "est_earning_low = ?", "est_earning_high = ?",
            "earning_currency = ?", "earning_model = ?",
        ]
        params += [
            potential.get("low"), potential.get("high"),
            potential.get("currency"), potential.get("model"),
        ]

        # Observed market valuation (grey) — set only when the AI actually identified one, so
        # we never clobber a deterministic valuation the sources already parsed.
        if valuation.get("amount") is not None:
            sets += ["valuation_amount = ?", "valuation_currency = ?"]
            params += [valuation.get("amount"), valuation.get("currency")]

        if earnable.get("amount") is not None:
            # AI-confirmed earnable → green, priced, paid-bounty. reward_rank=2 marks this as a
            # trustworthy (model-verified) signal, on par with a structured prize field.
            sets += [
                "reward_amount = ?", "reward_currency = ?", "reward_usd = ?",
                "reward_inr = ?", "reward_rank = 2", "category = ?",
            ]
            params += [
                earnable.get("amount"), earnable.get("currency"),
                earnable.get("usd"), earnable.get("inr"), PAID_BOUNTY,
            ]
        else:
            # AI says not earnable → strip any (likely free-text-seeded) reward. If we'd promoted
            # this row to paid-bounty, revert to the source's own category so it's binned right.
            sets += [
                "reward_amount = NULL", "reward_currency = NULL", "reward_usd = NULL",
                "reward_inr = NULL", "reward_rank = 0",
            ]
            row = conn.execute(
                "SELECT category, source_category FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is not None and row["category"] == PAID_BOUNTY and row["source_category"]:
                sets.append("category = ?")
                params.append(row["source_category"])

    params.append(item_id)
    conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE id = ?", params)


# ── Phase 9 scoring: read analyzed rows, write back the deterministic score ────────

def analyzed_items(
    conn: sqlite3.Connection, *, exclude_sections: tuple[str, ...] = ("jobs",)
) -> list[sqlite3.Row]:
    """Every open, analyzed item with the fields scoring + recommendations need — the LLM
    sub-ratings (in `analysis_json`) plus the stored market signals scoring folds in
    (reward, source corroboration, recency, effort). Ordered by current score, best-first.

    Wave 7 — `exclude_sections` defaults to `('jobs',)` so `scoring.rescore()` and
    `recommend.recommendations()` never see jobs: a job has no opportunity_score (it's ranked by
    match_score), so letting it in would hand it a bogus default and surface it in build buckets.
    Jobs are their own pipeline end-to-end; this is the single seam that keeps them out of Ideas."""
    where = ["i.analysis_json IS NOT NULL", "i.listing_status = 'open'"]
    params: list = []
    for excl in exclude_sections:
        where.append("i.section != ?")
        params.append(excl)
    return conn.execute(
        f"""
        SELECT i.id, i.title, i.canonical_url, i.category, i.problem,
               i.signals, i.domains, i.technologies,
               i.reward_amount, i.reward_currency, i.reward_usd, i.reward_inr,
               i.est_hours, i.difficulty, i.opportunity_score, i.analysis_json,
               i.posted_date, i.last_seen_at, i.personal_status, i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY i.opportunity_score DESC, i.reward_usd DESC, i.last_seen_at DESC
        """,
        params,
    ).fetchall()


def save_score(
    conn: sqlite3.Connection, item_id: int, *, opportunity_score: float, analysis_json: str
) -> None:
    """Persist the recomputed `opportunity_score` and the analysis blob (now carrying the
    score breakdown). Pure Phase 9 write — no LLM involved, so it re-runs freely. Caller commits."""
    conn.execute(
        "UPDATE items SET opportunity_score = ?, analysis_json = ? WHERE id = ?",
        (opportunity_score, analysis_json, item_id),
    )


def list_items(
    conn: sqlite3.Connection,
    *,
    category: str | None = None,
    section: str | None = None,
    personal_status: str | None = None,
    currency: str | None = None,
    min_usd: float | None = None,
    max_usd: float | None = None,
    signal: str | None = None,
    domain: str | None = None,
    min_score: float | None = None,
    max_hours: float | None = None,
    difficulty: str | None = None,
    build_type: str | None = None,    # LLM-inferred build type filter (n8n-workflow, etc.)
    kind: str | None = None,          # Wave 10 idea kind: paid_task / demand / product
    sort: str | None = None,
    show_hidden: bool = False,
    limit: int = 200,
) -> list[sqlite3.Row]:
    """The read behind every UI tab (§14 step 5): filtered, and sorted by value.

    Default (show_hidden=False) hides done/ignored items and closed listings. The Market Radar
    filters (signal/domain/min_score/max_hours/difficulty/build_type) are all optional and
    additive, so the legacy calls keep working unchanged.
    """
    where = ["1=1"]
    params: list = []
    if category and category != "all":
        where.append("i.category = ?")
        params.append(category)
    if section and section != "all":
        where.append("i.section = ?")
        params.append(section)
    if personal_status:
        where.append("i.personal_status = ?")
        params.append(personal_status)
    elif not show_hidden:
        where.append(f"i.personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
    if not show_hidden:
        where.append("i.listing_status != 'closed'")
        # Wave 6: the feed FILLS THE LIMIT — it shows every stored item that isn't deterministic
        # noise (bug reports / docs / support / discussion, dropped at ingest and retro-flagged on
        # legacy rows by classify.is_noise). The LLM verdict (is_opportunity) no longer gates
        # visibility — it only drives the highlight tier and the "radar" sort. NULL is_noise (every
        # newly-stored non-noise row) passes; show_hidden reveals the flagged legacy noise.
        where.append("(i.is_noise IS NULL OR i.is_noise = 0)")
    if currency:
        where.append("i.reward_currency = ?")
        params.append(currency.upper())
    if min_usd is not None:
        where.append("i.reward_usd >= ?")
        params.append(min_usd)
    if max_usd is not None:
        where.append("i.reward_usd <= ?")
        params.append(max_usd)
    if kind:
        where.append("i.idea_kind = ?")
        params.append(kind)
    if signal:
        where.append("i.signals LIKE ?")
        params.append(f'%"{signal}"%')
    if domain:
        where.append("i.domains LIKE ?")
        params.append(f'%"{domain}"%')
    if min_score is not None:
        where.append("i.opportunity_score >= ?")
        params.append(min_score)
    if max_hours is not None:
        where.append("i.est_hours IS NOT NULL AND i.est_hours <= ?")
        params.append(max_hours)
    if difficulty:
        where.append("i.difficulty = ?")
        params.append(difficulty)
    if build_type:
        where.append("i.build_type = ?")
        params.append(build_type)

    params.append(limit)
    return conn.execute(
        f"""
        SELECT i.id, i.category, i.section, i.signals, i.domains, i.technologies, i.problem,
               i.title, i.canonical_url,
               i.reward_amount, i.reward_currency, i.reward_usd, i.reward_inr,
               i.valuation_amount, i.valuation_currency,
               i.est_earning_low, i.est_earning_high, i.earning_currency, i.earning_model,
               i.opportunity_score, i.self_score, i.self_breakdown, i.idea_kind, i.est_hours, i.difficulty, i.build_type,
               i.is_opportunity, i.analyzed_at, i.personal_status, i.listing_status, i.posted_date,
               i.last_seen_at, i.possible_duplicate_of, substr(i.description, 1, 260) AS snippet,
               (SELECT GROUP_CONCAT(DISTINCT s.source_name) FROM item_sources s WHERE s.item_id = i.id) AS sources,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY {_SORTS.get(sort or '', _SORTS['radar'])}
         LIMIT ?
        """,
        params,
    ).fetchall()


def category_counts(conn: sqlite3.Connection, *, section: str | None = None,
                    show_hidden: bool = False) -> dict[str, int]:
    """Per-category counts for the tab badges, plus an 'all' total. Respects the same
    default hiding as list_items so a tab's number matches what you'd actually see. When a
    `section` is given, counts are scoped to it (so the Ideas tab badges ignore competitions)."""
    where = ["1=1"]
    params: list = []
    if section and section != "all":
        where.append("section = ?")
        params.append(section)
    if not show_hidden:
        where.append(f"personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
        where.append("listing_status != 'closed'")
        where.append("(is_noise IS NULL OR is_noise = 0)")  # Wave 6: badges count every non-noise item
    rows = conn.execute(
        f"SELECT category, COUNT(*) AS n FROM items WHERE {' AND '.join(where)} GROUP BY category",
        params,
    ).fetchall()
    counts = {r["category"]: r["n"] for r in rows}
    counts["all"] = sum(counts.values())
    return counts


def facet_counts(conn: sqlite3.Connection, *, section: str | None = None,
                 show_hidden: bool = False) -> dict:
    """Per-signal, per-domain, and per-build_type item counts for the Market Radar tabs/chips.

    Signals/domains are JSON arrays and an item carries several, so those counts overlap by
    design (they're viewpoints, not a partition). build_type is a single column. Respects the
    same default hiding as list_items so a badge matches what you'd see. A `section`, when
    given, scopes every facet to that section.
    """
    where = ["1=1"]
    params: list = []
    if section and section != "all":
        where.append("section = ?")
        params.append(section)
    if not show_hidden:
        where.append(f"personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
        where.append("listing_status != 'closed'")
        where.append("(is_noise IS NULL OR is_noise = 0)")  # Wave 6: facets count every non-noise item
    rows = conn.execute(
        f"SELECT signals, domains, build_type, idea_kind FROM items WHERE {' AND '.join(where)}", params
    ).fetchall()

    kinds: dict[str, int] = {}
    signals: dict[str, int] = {}
    domains: dict[str, int] = {}
    build_types: dict[str, int] = {}
    total = 0
    for r in rows:
        total += 1
        for raw, acc in ((r["signals"], signals), (r["domains"], domains)):
            try:
                vals = json.loads(raw) if raw else []
            except (TypeError, ValueError):
                vals = []
            for v in vals:
                acc[v] = acc.get(v, 0) + 1
        bt = r["build_type"]
        if bt:
            build_types[bt] = build_types.get(bt, 0) + 1
        if r["idea_kind"]:
            kinds[r["idea_kind"]] = kinds.get(r["idea_kind"], 0) + 1
    signals["all"] = total
    kinds["all"] = total
    return {"signals": signals, "domains": domains, "build_types": build_types, "kinds": kinds,
            "total": total}


# ── Wave 7 jobs: dedicated match + read path (parallel to analyze/list_items) ─────────

def jobs_needing_match(
    conn: sqlite3.Connection, *, force: bool = False, limit: int | None = None
) -> list[sqlite3.Row]:
    """Open job listings the résumé matcher may rate, recent-first, with the fields its prompt needs.

    The Jobs counterpart to items_needing_analysis, but with NO relevance floor: a plain
    "Software Engineer, New Grad" scores relevance 0 in the Ideas classifier and would never clear
    that gate — yet it's exactly what this tool must rate. So jobs are selected purely on
    section='jobs' + open + (unless force) not-yet-matched, newest first. `analyzed_at` doubles as
    the "already matched" marker (jobmatch writes it), mirroring the Ideas analyzer."""
    where = ["i.section = 'jobs'", "i.listing_status = 'open'"]
    if not force:
        where.append("i.analyzed_at IS NULL")
    sql = f"""
        SELECT i.id, i.title, i.description, i.company, i.location, i.work_mode,
               i.posted_date, i.application_deadline, i.canonical_url
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY i.posted_date DESC, i.last_seen_at DESC
    """
    if limit is not None:
        return conn.execute(sql + " LIMIT ?", (limit,)).fetchall()
    return conn.execute(sql).fetchall()


def save_jobmatch(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    eligible: bool,
    match_tier: str | None,
    match_score: float | None,
    role_type: str | None,
    experience_required_years: float | None,
    company_tier: str | None,
    analysis_json: str,
    work_mode: str | None = None,
    application_deadline: str | None = None,
    salary: dict | None = None,
    analyzed_at: str | None = None,
) -> None:
    """Write the résumé-match result onto a job row. `eligible` REUSES is_opportunity (1/0) as the
    Jobs visibility gate; `match_score` is the sort key; role_type / experience / company_tier /
    match_tier are lifted to columns so the feed filters/sorts without parsing JSON. work_mode and
    application_deadline are refined only when the matcher supplied them (COALESCE — never wipe a
    source-known value). A salary/stipend the matcher extracts rides valuation_amount/currency (a
    wage is never an earnable reward). Rich detail (matched_skills/skill_gaps/reason/timing_note)
    stays in analysis_json. Caller commits."""
    sets = [
        "is_opportunity = ?", "match_tier = ?", "match_score = ?", "role_type = ?",
        "experience_required_years = ?", "company_tier = ?",
        "analysis_json = ?", "analyzed_at = ?",
        "work_mode = COALESCE(?, work_mode)",
        "application_deadline = COALESCE(?, application_deadline)",
    ]
    params: list = [
        1 if eligible else 0, match_tier, match_score, role_type,
        experience_required_years, company_tier,
        analysis_json, analyzed_at or now_iso(),
        work_mode, application_deadline,
    ]
    if salary and salary.get("amount") is not None:
        sets += ["valuation_amount = ?", "valuation_currency = ?"]
        params += [salary.get("amount"), salary.get("currency")]
    params.append(item_id)
    conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE id = ?", params)


def list_jobs(conn: sqlite3.Connection, **kw) -> list[sqlite3.Row]:
    """The Jobs feed rows (see list_jobs_with_alts). Kept as the simple rows-only entry point."""
    return list_jobs_with_alts(conn, **kw)[0]


def list_jobs_with_alts(
    conn: sqlite3.Connection,
    *,
    role_type: str | None = None,
    work_mode: str | None = None,
    match_tier: str | None = None,
    company_tier: str | None = None,
    eligible_only: bool = True,
    include_expired: bool = False,
    today: str | None = None,
    limit: int = 200,
    location: str = "smart",
    include_ignored: bool = False,
    kind: str = "all",
    sort: str = "best",
    max_age_days: int | None = None,
    ppo_only: bool = False,
    winter_only: bool = False,
    min_lpa: float | None = None,
) -> tuple[list[dict], dict[int, list[dict]]]:
    """The read behind the Jobs feed — dedicated (NOT list_items), so the Ideas feed is untouched.

    Scoped to open section='jobs' rows. Hidden by default: LLM-rejected (is_opportunity=0; unrated rows
    stay), expired (deadline passed), stale (posted more than `max_age_days` ago with no open deadline),
    and ignored. Every row gets a deterministic priority (app/jobrank.py) — fit, freshness, 2027 fit,
    company, package, competition, source trust, PPO / winter timing for internships — returned under
    row["rank"].

    `kind`: jobs (full-time / new-grad) | internships | all. `sort`: best (India/remote first, then
    priority) | newest | pay | company | match. Location: smart (India + remote, foreign capped) |
    india | remote | international | all. The same posting listed on several boards / cities collapses
    into one card (`alts`), never across location buckets."""
    from datetime import date

    from . import jobquality, jobrank
    from .config import settings
    from .sources._jobutil import location_label

    today_s = today or now_iso()[:10]
    today_d = date.fromisoformat(today_s)
    where = ["i.section = 'jobs'", "i.listing_status != 'closed'"]
    params: list = []
    if not include_ignored:
        where.append("i.personal_status != 'ignored'")
    if eligible_only:
        where.append("(i.is_opportunity IS NULL OR i.is_opportunity = 1)")
    if not include_expired:
        where.append("(i.application_deadline IS NULL OR i.application_deadline >= ?)")
        params.append(today_s)
    for col, val in (("role_type", role_type), ("work_mode", work_mode), ("match_tier", match_tier)):
        if val:
            where.append(f"i.{col} = ?")
            params.append(val)
    rows = conn.execute(
        f"""
        SELECT i.id, i.section, i.title, i.canonical_url, i.description,
               i.company, i.location, i.work_mode, i.role_type,
               i.experience_required_years, i.company_tier,
               i.match_tier, i.match_score, i.is_opportunity,
               i.valuation_amount, i.valuation_currency,
               i.application_deadline, i.posted_date, i.analyzed_at,
               i.personal_status, i.listing_status, i.last_seen_at, i.first_seen_at,
               i.analysis_json,
               (SELECT GROUP_CONCAT(DISTINCT s.source_name) FROM item_sources s WHERE s.item_id = i.id) AS sources
          FROM items i
         WHERE {' AND '.join(where)}
         LIMIT 5000
        """,
        params,
    ).fetchall()

    profile = get_profile(conn)
    max_age = settings.jobs_max_age_days if max_age_days is None else max_age_days
    out: list[dict] = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        rk = jobrank.rank_job(d, profile, today_d)
        d["rank"] = rk
        d["loc_label"] = location_label(d["location"], d["work_mode"])
        if not include_expired and max_age and rk["age_days"] is not None and rk["age_days"] > max_age                 and not (d["application_deadline"] and d["application_deadline"] >= today_s):
            continue
        if kind == "jobs" and rk["internship"] or kind == "internships" and not rk["internship"]:
            continue
        if company_tier and (rk["company_tier"] or "") != company_tier:
            continue
        if ppo_only and not rk["ppo"] or winter_only and not rk["winter"]:
            continue
        if min_lpa and not (rk["yearly_inr"] and rk["yearly_inr"] >= min_lpa * 100_000):
            continue
        out.append(d)

    def by_best(d):
        return (0 if d["loc_label"] != "foreign" or location in ("international", "all") else 1, -d["rank"]["score"])

    sorters = {
        "newest": lambda d: (d["posted_date"] or d["first_seen_at"] or "")[:10],
        "pay": lambda d: d["rank"]["yearly_inr"] or 0,
        "company": lambda d: ({"big": 3, "mid": 2}.get(d["rank"]["company_tier"] or "", 1), d["rank"]["score"]),
        "match": lambda d: (d["match_score"] if d["match_score"] is not None else -1, d["rank"]["score"]),
    }
    if sort in sorters:
        out.sort(key=sorters[sort], reverse=True)
    else:
        out.sort(key=by_best)

    alts: dict[int, list[dict]] = {}
    reps: dict[str, int] = {}
    deduped = []
    for d in out:
        key = jobquality.job_key(d["company"], d["title"])
        if key is not None:
            key = f"{key}|{d['loc_label']}"
            if key in reps:
                alts.setdefault(reps[key], []).append(
                    {"id": d["id"], "location": d["location"], "url": d["canonical_url"]})
                continue
            reps[key] = d["id"]
        deduped.append(d)
    rows_out = deduped
    location = (location or "smart").lower()
    if location in ("india", "remote", "international"):
        want = "foreign" if location == "international" else location
        rows_out = [d for d in rows_out if d["loc_label"] == want]
    elif location == "smart":
        foreign_cap, seen_foreign, kept = get_foreign_cap(), 0, []
        for d in rows_out:
            if d["loc_label"] == "foreign":
                seen_foreign += 1
                if seen_foreign > foreign_cap:
                    continue
            kept.append(d)
        rows_out = kept
    rows_out = rows_out[:limit]
    return rows_out, {d["id"]: alts[d["id"]] for d in rows_out if d["id"] in alts}


def get_foreign_cap() -> int:
    from .config import settings

    return max(0, settings.jobs_foreign_cap)


def job_facets(conn: sqlite3.Connection, *, include_expired: bool = False,
               today: str | None = None) -> dict:
    """Counts for the Jobs filter chips: per role_type / work_mode / match_tier / company_tier,
    plus eligible/ineligible/unrated tallies (for the 'eligible only' toggle) and a total. Scoped
    like list_jobs' default view (open, non-expired) so a chip's number matches what picking it
    shows. NULL is_opportunity = not yet matched (unrated)."""
    where = ["section = 'jobs'", "listing_status != 'closed'", "personal_status != 'ignored'"]
    params: list = []
    if not include_expired:
        where.append("(application_deadline IS NULL OR application_deadline >= ?)")
        params.append(today or now_iso()[:10])
    raw_rows = conn.execute(
        f"""SELECT role_type, work_mode, match_tier, company_tier, is_opportunity,
                   company, title, location
              FROM items WHERE {' AND '.join(where)}""",
        params,
    ).fetchall()
    # Count what the feed shows: the same posting listed twice (per location bucket) counts once.
    from . import jobquality
    from .sources._jobutil import location_label

    seen: set[str] = set()
    rows = []
    for r in raw_rows:
        key = jobquality.job_key(r["company"], r["title"])
        if key is not None:
            key = f"{key}|{location_label(r['location'], r['work_mode'])}"
            if key in seen:
                continue
            seen.add(key)
        rows.append(r)
    role_types: dict[str, int] = {}
    work_modes: dict[str, int] = {}
    match_tiers: dict[str, int] = {}
    company_tiers: dict[str, int] = {}
    eligible = ineligible = unrated = 0
    for r in rows:
        for val, acc in ((r["role_type"], role_types), (r["work_mode"], work_modes),
                         (r["match_tier"], match_tiers), (r["company_tier"], company_tiers)):
            if val:
                acc[val] = acc.get(val, 0) + 1
        if r["is_opportunity"] == 1:
            eligible += 1
        elif r["is_opportunity"] == 0:
            ineligible += 1
        else:
            unrated += 1
    return {
        "role_types": role_types, "work_modes": work_modes,
        "match_tiers": match_tiers, "company_tiers": company_tiers,
        "eligible": eligible, "ineligible": ineligible, "unrated": unrated,
        "total": len(rows),
    }


def get_item(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    """Full row for the opportunity detail page (Phase 12). Includes analysis_json + reward_rank
    (not in the list projection) so the detail view can render the whole analysis."""
    return conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()


def item_sources(conn: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    """The audit trail behind an item (§7): every original listing that fed it, newest first.
    This is the price/market-evidence detail the opportunity page shows."""
    return conn.execute(
        """
        SELECT source_name, source_url, raw_reward_text, reward_amount, reward_currency, fetched_at
          FROM item_sources WHERE item_id = ?
         ORDER BY fetched_at DESC
        """,
        (item_id,),
    ).fetchall()


def duplicate_siblings(conn: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    """Items fuzzy-linked to this one (§8 step 3), in either direction — the "seen elsewhere"
    corroboration shown on the detail page. Light demand evidence, not a demand score (#5)."""
    return conn.execute(
        """
        SELECT id, title, canonical_url, category, opportunity_score
          FROM items
         WHERE (possible_duplicate_of = ? OR id = (
                    SELECT possible_duplicate_of FROM items WHERE id = ?))
           AND id != ?
        """,
        (item_id, item_id, item_id),
    ).fetchall()


def close_stale_listings(conn: sqlite3.Connection, scraped_sources: set[str], cutoff_iso: str) -> int:
    """Flip open→closed for items unseen since `cutoff_iso` (§13). Returns the count closed.

    Scoped for safety: an item is only eligible if *every* source that reported it was
    part of this run (none of its item_sources rows names a source outside `scraped_sources`).
    So a `--sources github` run never closes a Kaggle-only listing, and a source that
    failed mid-run (excluded from the set by the caller) never closes its own items.
    """
    if not scraped_sources:
        return 0
    placeholders = ",".join("?" * len(scraped_sources))
    cur = conn.execute(
        f"""
        UPDATE items SET listing_status = 'closed'
         WHERE listing_status = 'open'
           AND last_seen_at < ?
           AND id NOT IN (
               SELECT item_id FROM item_sources WHERE source_name NOT IN ({placeholders})
           )
        """,
        (cutoff_iso, *sorted(scraped_sources)),
    )
    return cur.rowcount
