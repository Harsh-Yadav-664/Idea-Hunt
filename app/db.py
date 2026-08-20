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
    reward_amount         REAL,
    reward_currency       TEXT,
    reward_rank           INTEGER NOT NULL DEFAULT 0,   -- reliability of the stored reward's source
    reward_usd            REAL,
    reward_inr            REAL,
    description           TEXT,
    raw_tags              TEXT,                          -- JSON array of source tags/labels
    signals               TEXT,                          -- JSON array of market signals (scope §6)
    domains               TEXT,                          -- JSON array of domains (scope §4)
    technologies          TEXT,                          -- JSON array of technologies (scope §10)
    problem               TEXT,                          -- one-line "what to build" (LLM, Phase 8)
    opportunity_score     REAL,                          -- overall ROI score (Phase 9)
    est_hours             REAL,                          -- estimated build time (Phase 8/9)
    difficulty            TEXT,                          -- easy / medium / hard (Phase 8/9)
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
    for stmt in INDEXES_DDL:
        conn.execute(stmt)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotent, data-preserving migrations for DBs created by an earlier phase."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    if "reward_rank" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN reward_rank INTEGER NOT NULL DEFAULT 0")

    # Re-scope Phase 1: the opportunity model — multiple signals/domains/techs per item,
    # plus room for the later LLM analysis/scoring columns. All nullable, additive.
    for name, decl in (
        ("signals", "TEXT"), ("domains", "TEXT"), ("technologies", "TEXT"), ("problem", "TEXT"),
        ("opportunity_score", "REAL"), ("est_hours", "REAL"), ("difficulty", "TEXT"),
        ("analysis_json", "TEXT"), ("analyzed_at", "TEXT"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")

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
            (canonical_url, title, category, reward_amount, reward_currency, reward_rank,
             reward_usd, reward_inr,
             description, raw_tags, signals, domains, technologies, problem,
             posted_date, first_seen_at, last_seen_at, possible_duplicate_of)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            canonical_url, item.title, resolve_category(item.default_category, item.reward_amount),
            item.reward_amount, item.reward_currency, item.reward_rank if has_reward else 0,
            item.reward_usd, item.reward_inr,
            item.description, json.dumps(item.raw_tags or []),
            json.dumps(item.signals or []), json.dumps(item.domains or []),
            json.dumps(item.technologies or []), item.problem,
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
                   reward_usd = ?, reward_inr = ?, last_seen_at = ?
             WHERE id = ?
            """,
            (
                item.title, item.description, json.dumps(item.raw_tags or []),
                json.dumps(item.signals or []), json.dumps(item.domains or []),
                json.dumps(item.technologies or []), item.problem,
                item.posted_date, PAID_BOUNTY,
                item.reward_amount, item.reward_currency, item.reward_rank,
                item.reward_usd, item.reward_inr, now, existing["id"],
            ),
        )
    else:
        conn.execute(
            """
            UPDATE items
               SET title = ?, description = ?, raw_tags = ?, signals = ?, domains = ?,
                   technologies = ?, problem = ?, posted_date = ?, last_seen_at = ?
             WHERE id = ?
            """,
            (item.title, item.description, json.dumps(item.raw_tags or []),
             json.dumps(item.signals or []), json.dumps(item.domains or []),
             json.dumps(item.technologies or []), item.problem,
             item.posted_date, now, existing["id"]),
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


# ── Phase 6: triage (§12), listing lifecycle (§13), and the UI read query ─────────

# You set these (§12); the scraper never does. Default views hide the two "closed off"
# ones so you don't re-see what you've shipped or dismissed.
VALID_PERSONAL_STATUS = ("new", "interested", "doing", "done", "ignored")
_HIDDEN_PERSONAL = ("done", "ignored")

# Market Radar sort orders (§14). "score" is the intelligence-first default the UI asks for;
# under DESC, SQLite puts NULL scores last, so unanalyzed items sink below scored ones. "effort"
# lists the shortest builds first while pushing unknown-effort (NULL) rows to the end.
_SORTS = {
    "score": "i.opportunity_score DESC, i.reward_usd DESC, i.last_seen_at DESC",
    "reward": "i.reward_usd DESC, i.last_seen_at DESC",
    "recency": "i.last_seen_at DESC, i.opportunity_score DESC",
    "effort": "i.est_hours IS NULL, i.est_hours ASC, i.opportunity_score DESC",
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

def items_needing_analysis(conn: sqlite3.Connection, *, force: bool = False) -> list[sqlite3.Row]:
    """Open listings the LLM layer may analyze, best-first, with the fields a prompt needs.

    Default returns only never-analyzed rows (`analyzed_at IS NULL`); `force=True` also
    re-includes analyzed ones (for a prompt/model change). Ordered by a cheap SQL proxy
    for "worth a token" — priced first, then corroborated by more sources, then recent —
    so `analyze` can apply its relevance floor + per-run cap and still front-load the best.
    The final relevance gate lives in `analyze.py` (it reuses the classifier's formula over
    the stored signals/domains/tech), keeping the demand judgment out of raw popularity (§15).
    """
    where = ["i.listing_status = 'open'"]
    if not force:
        where.append("i.analyzed_at IS NULL")
    return conn.execute(
        f"""
        SELECT i.id, i.title, i.description, i.category,
               i.signals, i.domains, i.technologies,
               i.reward_amount, i.reward_currency, i.reward_usd,
               i.posted_date, i.canonical_url, i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY i.reward_usd DESC, source_count DESC, i.last_seen_at DESC
        """,
    ).fetchall()


def save_analysis(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    problem: str | None,
    est_hours: float | None,
    difficulty: str | None,
    analysis_json: str,
    analyzed_at: str | None = None,
) -> None:
    """Write the Phase 8 LLM result back onto an item. `analysis_json` is the full normalized
    blob (incl. sub-ratings); `problem`/`est_hours`/`difficulty` are lifted to columns so the
    UI can filter/sort on them without parsing JSON. `opportunity_score` is set separately by
    the scoring stage, so a re-score never needs another LLM call. Caller commits."""
    conn.execute(
        """
        UPDATE items
           SET problem = ?, est_hours = ?, difficulty = ?, analysis_json = ?, analyzed_at = ?
         WHERE id = ?
        """,
        (problem, est_hours, difficulty, analysis_json, analyzed_at or now_iso(), item_id),
    )


# ── Phase 9 scoring: read analyzed rows, write back the deterministic score ────────

def analyzed_items(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every open, analyzed item with the fields scoring + recommendations need — the LLM
    sub-ratings (in `analysis_json`) plus the stored market signals scoring folds in
    (reward, source corroboration, recency, effort). Ordered by current score, best-first."""
    return conn.execute(
        """
        SELECT i.id, i.title, i.canonical_url, i.category, i.problem,
               i.signals, i.domains, i.technologies,
               i.reward_amount, i.reward_currency, i.reward_usd, i.reward_inr,
               i.est_hours, i.difficulty, i.opportunity_score, i.analysis_json,
               i.posted_date, i.last_seen_at, i.personal_status, i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE i.analysis_json IS NOT NULL AND i.listing_status = 'open'
         ORDER BY i.opportunity_score DESC, i.reward_usd DESC, i.last_seen_at DESC
        """,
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
    personal_status: str | None = None,
    currency: str | None = None,   # 'USD' / 'INR' → filter by the raw reward currency (§11)
    min_usd: float | None = None,
    max_usd: float | None = None,
    signal: str | None = None,     # market signal slug, matched in the signals JSON array (§6)
    domain: str | None = None,     # domain slug, matched in the domains JSON array (§4)
    min_score: float | None = None,   # opportunity_score floor (Phase 9)
    max_hours: float | None = None,   # est_hours ceiling (Phase 8/9)
    difficulty: str | None = None,    # easy / medium / hard
    sort: str | None = None,          # score | reward | recency | effort (default: legacy reward)
    show_hidden: bool = False,
    limit: int = 200,
) -> list[sqlite3.Row]:
    """The read behind every UI tab (§14 step 5): filtered, and sorted by value.

    Default (show_hidden=False) hides done/ignored items and closed listings. The Market Radar
    filters (signal/domain/min_score/max_hours/difficulty) are all optional and additive, so
    the legacy calls keep working unchanged. `sort` selects the ordering; the default (None)
    preserves the original `reward_usd DESC` value ordering — priced work first, NULLs last.
    """
    where = ["1=1"]
    params: list = []
    if category and category != "all":
        where.append("i.category = ?")
        params.append(category)
    if personal_status:
        where.append("i.personal_status = ?")
        params.append(personal_status)
    elif not show_hidden:
        where.append(f"i.personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
    if not show_hidden:
        where.append("i.listing_status != 'closed'")
    if currency:
        where.append("i.reward_currency = ?")
        params.append(currency.upper())
    if min_usd is not None:
        where.append("i.reward_usd >= ?")
        params.append(min_usd)
    if max_usd is not None:
        where.append("i.reward_usd <= ?")
        params.append(max_usd)
    # Signals/domains are JSON arrays of quoted slugs (e.g. ["build_request","paid"]); matching
    # the quoted form '%"paid"%' keeps "paid" from also hitting "paid_bounty".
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

    params.append(limit)
    return conn.execute(
        f"""
        SELECT i.id, i.category, i.signals, i.domains, i.technologies, i.problem,
               i.title, i.canonical_url,
               i.reward_amount, i.reward_currency, i.reward_usd, i.reward_inr,
               i.opportunity_score, i.est_hours, i.difficulty, i.analyzed_at,
               i.personal_status, i.listing_status, i.posted_date, i.last_seen_at,
               i.possible_duplicate_of,
               (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS source_count
          FROM items i
         WHERE {' AND '.join(where)}
         ORDER BY {_SORTS.get(sort or '', _SORTS['reward'])}
         LIMIT ?
        """,
        params,
    ).fetchall()


def category_counts(conn: sqlite3.Connection, *, show_hidden: bool = False) -> dict[str, int]:
    """Per-category counts for the tab badges, plus an 'all' total. Respects the same
    default hiding as list_items so a tab's number matches what you'd actually see."""
    where = ["1=1"]
    params: list = []
    if not show_hidden:
        where.append(f"personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
        where.append("listing_status != 'closed'")
    rows = conn.execute(
        f"SELECT category, COUNT(*) AS n FROM items WHERE {' AND '.join(where)} GROUP BY category",
        params,
    ).fetchall()
    counts = {r["category"]: r["n"] for r in rows}
    counts["all"] = sum(counts.values())
    return counts


def facet_counts(conn: sqlite3.Connection, *, show_hidden: bool = False) -> dict:
    """Per-signal and per-domain item counts for the Market Radar tabs/chips, in one pass.

    Signals/domains are JSON arrays and an item carries several, so these counts overlap by
    design (they're viewpoints, not a partition). `signals['all']` is the distinct visible
    total. Respects the same default hiding as list_items so a badge matches what you'd see."""
    where = ["1=1"]
    params: list = []
    if not show_hidden:
        where.append(f"personal_status NOT IN ({','.join('?' * len(_HIDDEN_PERSONAL))})")
        params.extend(_HIDDEN_PERSONAL)
        where.append("listing_status != 'closed'")
    rows = conn.execute(
        f"SELECT signals, domains FROM items WHERE {' AND '.join(where)}", params
    ).fetchall()

    signals: dict[str, int] = {}
    domains: dict[str, int] = {}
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
    signals["all"] = total
    return {"signals": signals, "domains": domains, "total": total}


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
