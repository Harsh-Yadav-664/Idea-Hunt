"""Ideas legitimacy layer (Wave 10) — deterministic, zero-LLM.

The owner's rule for the Ideas feed: only LEGIT things worth building. Every stored Ideas item must be
one of three kinds, otherwise it is dropped at ingest (and `cleanideas` hides it retroactively):

  paid_task  someone pays for a concrete software build: a funded bounty, a client brief with a budget,
             a sponsor task, a "[HIRING]/[TASK]" post for software work.
  demand     someone explicitly asks for a tool/product to exist ("is there a tool…", "I'd pay for…"),
             or a curated request list (YC Requests for Startups).
  product    something already built and in the market: Show HN / ProductHunt launches, and products
             with revenue / sale-price evidence (TrustMRR, "$4k MRR" posts) — inspiration + valuation.

Anything else — freelancers advertising themselves, $2 meme / VA / video micro-tasks, research
showcases, news, rants, general questions — has no kind and never reaches the feed.
"""

from __future__ import annotations

import re

from .models import RawItem

KINDS = ("paid_task", "demand", "product")

# Sources whose rows are paid tasks by construction (structured budget/bounty/prize field).
_DIRECT_PAID = {"freelancer", "superteam", "opire", "algora", "upwork"}
_PRODUCT_SOURCES = {"producthunt", "trustmrr"}
_DEMAND_SOURCES = {"yc_rfs"}

# A reddit/HN post that is clearly demand-side paid work.
_TASK_TAG_RE = re.compile(r"\[\s*(task|hiring|paid|job|gig)\s*\]|\bseeking freelancer\b|\bhiring\b|"
                          r"\blooking for (someone|a (dev|developer|programmer|freelancer|engineer))\b|"
                          r"\bneed (someone|a (dev|developer|programmer|freelancer)) to\b|\bbuild me\b|"
                          r"\bwilling to pay\b|\bwill pay\b|\bbudget\b", re.IGNORECASE)

# The thing to be built must be software (the owner builds software, not memes or phone calls).
_SOFTWARE_RE = re.compile(
    r"\b(bot|app|apps|application|website|web ?site|web app|landing page|script|scraper|scraping|"
    r"automat\w*|api|chrome extension|browser extension|plugin|ai|gpt|llm|agent|agents|agentic|chatbot|"
    r"dashboard|database|macro|vba|google sheets|excel (automation|macro)|python|javascript|typescript|"
    r"react|next\.?js|node|django|flask|fastapi|n8n|zapier|make\.com|integration|saas|software|code|coding|"
    r"program|programmer|developer|dev|backend|frontend|full[- ]?stack|ml|machine learning|model|"
    r"data pipeline|etl|shopify|wordpress|webflow|mvp|tool|airflow|dags?|databricks|spark|snowflake|sql|"
    r"postgres\w*|mongodb|aws|azure|gcp|docker|kubernetes|devops|deploy\w*|backtest\w*|algo|trading bot|"
    r"crm|erp|odoo|salesforce|hubspot|stripe|webhook|firebase|flutter|android|ios|react native|"
    r"computer vision|nlp|rag|langchain|openai|ocr|dashboard)\b", re.IGNORECASE)

# Work that is not a software build, or too cheap/trivial to be a real opportunity.
_MICRO_RE = re.compile(
    r"virtual assistant|\bva\b|\bmemes?\b|record (a )?(\d+ )?(minute|second|video)|screen record|"
    r"phone calls?|cold call|data entry|copy[- ]?paste|transcri\w+|translat\w+|captcha|surveys?|"
    r"upvotes?|followers|\blikes\b|\blogo\b|graphic design\w*|photoshop|illustrator|\.ai\b|"
    r"photo edit\w*|video edit\w*|thumbnail|voice ?over|essay|homework|assignment|proofread\w*|typing|"
    r"handwritten|social media (post|manager|content|marketing)|instagram|tiktok|content curat\w*|"
    r"feedback on\b|beta test\w*|test my (app|website|product)|lead gen\w*|decision[- ]makers?|"
    r"b2b contacts|appointment setter|sales rep|telemarket\w*|ugc|review (my|our)|"
    r"wedding|birthday|anniversary|blessing|greeting|invitation card|course (pdfs?|content|material)|"
    r"\d+ [\w ]{0,20}pdfs\b|ebook|e-book|onboard \d|youtube creators|"
    r"\bvideo\b(?!.{0,40}\b(app|platform|pipeline|api|tool|software|streaming|processing|analytics|player|sdk)\b)",
    re.IGNORECASE)

# Freelancers / job-seekers advertising THEMSELVES — supply, never demand.
_OFFER_RE = re.compile(
    r"^\s*\[\s*(offer|for hire|hire me|available)\s*\]|\bi'?m available\b|\bi am available\b|"
    r"^\s*i will (do|build|design|create|make|edit|write|develop|pull|be your|help you|provide|set up)\b|"
    r"\bmy (rate|rates|services|portfolio)\b|\bhire me\b|\bdm me for\b|\bopen for (work|projects|commissions)\b",
    re.IGNORECASE)

# Explicit "please let this exist" phrasing — market demand without money.
_DEMAND_RE = re.compile(
    r"\bis there (a|an|any) (tool|app|service|software|saas|product|website|extension|plugin|api|way to)\b|"
    r"\blooking for (a|an) (tool|app|service|software|solution|saas|platform)\b|"
    r"\b(would|i'?d|we'?d) (happily )?pay (for|\$|good money)|\bwilling to pay for\b|"
    r"\bwish (there was|there were|someone (would )?(built|build|made|make))\b|"
    r"\bsomebody (should )?(make|build)\b|\bsomeone (should|please) (make|build)\b|"
    r"\bdoes (anyone|anybody) know (a|an|of) (tool|app|service|software)\b|"
    r"\bneed (a|an) (tool|app|service|solution|software) (for|to|that)\b|"
    r"\bwhat (tool|tools|software|app|apps|service) (do|does|would) (you|people)\b|"
    r"\bno (good )?(tool|app|solution) (exists|for)\b|\bpain point\b|\bwould you (use|pay for)\b",
    re.IGNORECASE)

# Real traction / money evidence behind a built product.
_TRACTION_RE = re.compile(
    r"\$\s?[\d.,]+\s?[km]?\s*(mrr|arr|/mo\b|/month|a month|per month|in revenue|revenue|profit|in sales)|"
    r"\b\d[\d.,]*\s?[km]?\s*(mrr|arr)\b|\bmrr\b|\barr\b|\bpaying (customers|users|subscribers)\b|"
    r"\b\d[\d,]*\+?\s+(paying )?(users|customers|subscribers|downloads|installs)\b|"
    r"\bsold (it|my|for|the)\b|\bacquired\b|\bexit(ed)? for\b|\bramen profitable\b|\bprofitable\b",
    re.IGNORECASE)

# Research/news/discussion flair on ML subs: never a buildable opportunity by itself.
_FLAIR_NOISE_RE = re.compile(r"\[\s*(p|n|r|d|project|news|research|discussion)\s*\]", re.IGNORECASE)


def _text(item: RawItem) -> str:
    return f"{item.title or ''} {item.description or ''}"


def _money_usd(item: RawItem) -> float | None:
    if item.reward_usd is not None:
        return item.reward_usd
    amount = item.reward_amount if item.reward_amount is not None else item.valuation_amount
    if amount is None:
        return None
    cur = (item.reward_currency or item.valuation_currency or "USD").upper()
    return amount * {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "INR": 0.012}.get(cur, 1.0)


def is_offer(item: RawItem) -> bool:
    """Supply-side self-advertising ("[OFFER] I'm a web designer", "I will build your site")."""
    return bool(_OFFER_RE.search(item.title or "")) or bool(_OFFER_RE.search((item.description or "")[:200]))


def is_micro_task(item: RawItem) -> bool:
    """Non-software or trivially cheap task (VA work, memes, videos, data entry, a $2 job)."""
    if _MICRO_RE.search(item.title or ""):
        return True
    money = _money_usd(item)
    return money is not None and money < 20


def idea_kind(item: RawItem) -> str | None:
    """paid_task | demand | product | None (drop). Deterministic; see module docstring."""
    src = item.source_name or ""
    tags = {t.lower() for t in (item.raw_tags or [])}
    title = item.title or ""
    text = _text(item)

    if src in _DIRECT_PAID:
        if item.reward_amount is None or _MICRO_RE.search(title):
            return None
        # Clients tag gigs broadly ("Mobile App Development" on an influencer-onboarding job), so for
        # client briefs the TITLE itself must name a software build.
        if src == "freelancer" and not _SOFTWARE_RE.search(title):
            return None
        return "paid_task"
    if src in _PRODUCT_SOURCES:
        return "product"
    if src in _DEMAND_SOURCES:
        return "demand"
    if src == "github":
        from .config import settings

        has_money = item.reward_amount is not None or item.valuation_amount is not None
        relisted = re.search(r"原始链接|source url|original link", (item.description or "")[:600], re.I)
        repo = "/".join((item.canonical_url or "").split("/")[3:5]).lower()
        denied = repo in {r.lower() for r in settings.github_bounty_deny_repos}
        return "paid_task" if has_money and not relisted and not denied else None

    if is_offer(item):
        return None

    if src == "hackernews":
        if tags & {"hn-freelancer", "hn-hiring"}:
            return "paid_task" if _SOFTWARE_RE.search(text) and not is_micro_task(item) else None
        if "show_hn" in tags or title.lower().startswith("show hn"):
            return "product"
        if _DEMAND_RE.search(text):
            return "demand"
        if _TRACTION_RE.search(text) and re.search(r"\b(i|we) (built|made|launched|started)\b", text, re.I):
            return "product"
        return None

    # Reddit and anything else free-text.
    if _TASK_TAG_RE.search(title) or (_TASK_TAG_RE.search(text) and "build_request" in (item.signals or [])):
        if _SOFTWARE_RE.search(title) and not is_micro_task(item) and not _FLAIR_NOISE_RE.search(title):
            return "paid_task"
    if _DEMAND_RE.search(text) and not _FLAIR_NOISE_RE.search(title):
        return "demand"
    if _TRACTION_RE.search(text) and re.search(r"\b(i|we) (built|made|launched|started|grew|sold)\b", text, re.I):
        return "product"
    return None


def row_to_item(row, source_name: str) -> RawItem:
    """Rebuild the RawItem fields idea_kind needs from a stored `items` row (for reclassify)."""
    import json

    def _l(raw):
        try:
            v = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            return []
        return v if isinstance(v, list) else []

    return RawItem(
        source_name=source_name, source_url="", canonical_url=row["canonical_url"] or "", title=row["title"] or "",
        default_category=row["source_category"] or row["category"] or "", description=row["description"],
        raw_tags=_l(row["raw_tags"]), reward_amount=row["reward_amount"], reward_currency=row["reward_currency"],
        reward_usd=row["reward_usd"], valuation_amount=row["valuation_amount"],
        valuation_currency=row["valuation_currency"], signals=_l(row["signals"]),
    )


def run_reclassify(conn=None, *, dry_run: bool = False) -> dict:
    """Store idea_kind for every open Ideas row and hide (is_noise=1) the ones with no kind — so the
    legitimacy rules apply to rows stored by older scans too. No LLM, no network."""
    from . import db

    own = conn is None
    conn = conn or db.connect()
    if own:
        db.init_schema(conn)
    try:
        rows = conn.execute(
            """SELECT i.*, (SELECT s.source_name FROM item_sources s WHERE s.item_id = i.id
                             ORDER BY s.id LIMIT 1) AS src
                 FROM items i WHERE i.section = 'ideas' AND i.listing_status = 'open'"""
        ).fetchall()
        counts = {k: 0 for k in (*KINDS, "hidden")}
        hidden: list[tuple[int, str, str]] = []
        updates = []
        for r in rows:
            kind = idea_kind(row_to_item(r, r["src"] or ""))
            counts[kind or "hidden"] += 1
            if kind is None:
                hidden.append((r["id"], r["src"] or "", r["title"] or ""))
            updates.append((kind, 1 if kind is None else 0, r["id"]))
        if not dry_run:
            conn.executemany("UPDATE items SET idea_kind = ?, is_noise = ? WHERE id = ?", updates)
            conn.commit()
        return {"total": len(rows), **counts, "hidden_rows": hidden}
    finally:
        if own:
            conn.close()
