"""Deterministic (zero-LLM) job quality gates + ranking helpers.

Everything here is free: it runs at ingest and at read time so the free-tier LLM budget is only
spent on the jobs most worth rating. Kept apart from jobfilter.py (which is only the hard senior /
experience drop) so each rule set stays small and independently testable.

  * scam_check      — pay-to-apply / get-rich / chat-app-only postings (dropped at ingest)
  * batch_check     — an explicit "2025/2026 batch only" posting can't fit a 2027 graduate
  * role_kind       — internship vs full-time/new-grad, so full-time can be preferred (7th sem)
  * prescore        — cheap 0-100 résumé-skill overlap, used to rank not-yet-LLM-rated jobs
  * ingest_rank     — the int that decides which jobs survive the per-scan store cap
"""

from __future__ import annotations

import re
from functools import lru_cache

# ── scams ───────────────────────────────────────────────────────────────────────────────
# HARD signals: essentially only fraudulent postings say these. Any one drops the job.
_SCAM_HARD_RE = re.compile(
    r"(registration|joining|training|security|refundable|processing|application|onboarding)\s+"
    r"(fee|fees|deposit|charges?|amount)"
    r"|pay\s+(?:rs\.?|inr|₹|\$)?\s*[\d,]+\s+(?:to|for)\s+(?:apply|join|start|register|get)"
    r"|(?:deposit|pay)\s+(?:a\s+)?(?:small\s+)?(?:fee|amount)\s+(?:to|before)"
    r"|earn\s+(?:up\s+to\s+)?(?:rs\.?|inr|₹|\$)\s*[\d,]+\s*(?:/|per|a)\s*(?:day|week|hour)"
    r"|(?:daily|weekly)\s+(?:payout|payment)s?\s+(?:guaranteed|assured)"
    r"|no\s+interview\b|guaranteed\s+(?:job|placement|selection)"
    r"|(?:whatsapp|telegram)\s+(?:us|me|only|to\s+apply|number|@)"
    r"|(?:contact|message|apply)\s+(?:on|via|through)\s+(?:whatsapp|telegram)"
    r"|(?:crypto|forex|binary\s+options?)\s+(?:trading|trader|signals?)\s+(?:job|intern)"
    r"|mlm\b|network\s+marketing|multi[- ]?level\s+marketing"
    r"|(?:buy|purchase)\s+(?:our|a)\s+(?:kit|laptop|course|starter\s+pack)\s+to\s+(?:start|join|apply)",
    re.IGNORECASE,
)
# Free-mail HR contacts are a soft tell on their own but combined with "apply by email"
# for a big-sounding role they are the classic fake-offer shape.
_FREE_MAIL_APPLY_RE = re.compile(
    r"(?:send|email|mail)\s+(?:your\s+)?(?:cv|resume|résumé)[^.]{0,60}?"
    r"[\w.+-]+@(?:gmail|yahoo|outlook|hotmail|rediffmail)\.\w+",
    re.IGNORECASE,
)


def scam_check(title: str, description: str = "") -> tuple[bool, str]:
    """(is_scam, reason). Conservative: only high-precision patterns, so a real posting that merely
    mentions 'fee' (e.g. 'no application fee') is not dropped — the pattern needs the fee to be a
    charge, and 'no ... fee' phrasing is stripped first."""
    text = f"{title or ''} {description or ''}"
    text = re.sub(r"\b(?:no|zero|without|free\s+of)\s+(?:\w+\s+){0,2}(?:fee|fees|charges?|deposit)\b", " ", text,
                  flags=re.IGNORECASE)
    m = _SCAM_HARD_RE.search(text)
    if m:
        return True, f"scam:{m.group(0).strip()[:40].lower()}"
    if _FREE_MAIL_APPLY_RE.search(text):
        return True, "scam:free-mail-apply"
    return False, ""


# ── graduation batch ────────────────────────────────────────────────────────────────────
_BATCH_YEAR_RE = re.compile(
    r"(?:batch(?:es)?\s*(?:of|:)?\s*|class\s+of\s+|graduat\w+\s+(?:in|of|year)?\s*|pass(?:ing)?[- ]?outs?\s*"
    r"(?:of|in|year)?\s*|passed\s+out\s+(?:in\s+)?)"
    r"((?:20\d{2})(?:\s*(?:,|/|-|–|&|and|or|to)\s*(?:20\d{2}))*)"
    r"|((?:20\d{2})(?:\s*(?:,|/|-|–|&|and|or|to)\s*(?:20\d{2}))*)\s*"
    r"(?:batch(?:es)?|graduates?|grads?|pass(?:ing)?[- ]?outs?)\b",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"20\d{2}")


def batch_check(title: str, description: str, grad_year: int) -> tuple[bool, str]:
    """(mismatch, reason): True only when a posting names specific graduation batches and the
    candidate's is NOT among them (e.g. 'open to 2024/2025 batch'). Ranges ('2025-2027') are
    expanded. No batch mentioned → never a mismatch (most postings don't say)."""
    text = f"{title or ''} {description or ''}"
    years: set[int] = set()
    for m in _BATCH_YEAR_RE.finditer(text):
        chunk = m.group(1) or m.group(2) or ""
        found = [int(y) for y in _YEAR_RE.findall(chunk)]
        if len(found) == 2 and re.search(r"-|–|to", chunk) and 0 < found[1] - found[0] <= 6:
            found = list(range(found[0], found[1] + 1))
        years.update(found)
    if years and grad_year not in years:
        return True, f"batch-mismatch:{sorted(years)}"
    return False, ""


# ── non-CS roles ────────────────────────────────────────────────────────────────────────
# The owner is a CS graduate: a role whose title is clearly sales / finance / HR / ops / clinical /
# manufacturing etc. is not a job for them, whatever board it came from. A title that also names a real
# software role (developer, data engineer, SRE, QA engineer...) is always kept.
_NON_TECH_TITLE_RE = re.compile(
    r"\b(sales|account (manager|executive)|accountant|accounting|finance|financial|audit\w*|tax|marketing|seo|"
    r"social media|content (writer|creator|moderator|specialist|marketing|strategist)|copywriter|graphic designer|video editor|hr|"
    r"human resources|recruit\w*|talent acquisition|legal|lawyer|counsel|paralegal|procurement|purchase|"
    r"supply chain|logistics|warehouse|driver|delivery (associate|executive|boy)|customer (service|support|success)|"
    r"call cent(er|re)|telecaller|bpo|voice process|business development|bde|territory|field (sales|executive)|"
    r"relationship manager|store (manager|associate)|retail|cashier|nurse|clinical|pharma\w*|medical|doctor|"
    r"teacher|tutor|faculty|professor|rater|annotator|data label+ing|transcription\w*|mechanical|civil|"
    r"plant|manufacturing|maintenance|shift (lead|supervisor)|quality control|production (engineer|supervisor)|"
    r"chemical|interior|fashion|hospitality|hotel|chef|security guard|receptionist|office (assistant|admin)|"
    r"administrative|operations (executive|associate)|risk management|compliance officer|insurance|loan|"
    r"credit (officer|analyst)|banking (associate|officer)|mis (coordinator|executive)|data entry|back office|"
    r"secondary research|market research|technician|coaching|webinar|workshop|meetup|operations specialist|"
    r"research specialist|photographer|mentor|instructor|trainer|voice (actor|artist)|translator|"
    r"writer|influencer)\b", re.IGNORECASE)
_TECH_ROLE_RE = re.compile(
    r"\b(software|developer|programmer|sde|swe|full[- ]?stack|back[- ]?end|front[- ]?end|devops|"
    r"cloud engineer|data (scientist|engineer)|(ai|ml|machine learning) (engineer|developer|scientist|researcher)|"
    r"mlops|site reliability|sre|qa engineer|test (engineer|automation)|automation engineer|security engineer|"
    r"web developer|android|ios|firmware|embedded software)\b", re.IGNORECASE)


def non_tech_role(title: str) -> bool:
    """True when the title is clearly not a CS / software role."""
    t = (title or "").replace("_", " ")
    return bool(_NON_TECH_TITLE_RE.search(t)) and not _TECH_ROLE_RE.search(t)


# ── role kind ───────────────────────────────────────────────────────────────────────────
# "Trainee" is left out on purpose: in India a (Graduate Engineer / Software) Trainee is a full-time
# fresher role, not an internship.
_INTERN_RE = re.compile(r"\b(intern|interns|internship|apprentice|apprenticeship|co-?op)\b", re.IGNORECASE)


def role_kind(title: str, description: str = "") -> str:
    """'internship' | 'job'. Title wins; description only decides when the title is silent and it
    says internship prominently."""
    if _INTERN_RE.search(title or ""):
        return "internship"
    return "job"


# ── résumé overlap ──────────────────────────────────────────────────────────────────────
# Small curated lexicon: single tokens matched on word boundaries, plus a few phrases. Deliberately
# short and tech-only — this is a ranking hint, not a parser.
_SKILLS = tuple(sorted({
    "python", "java", "javascript", "typescript", "c++", "c#", "go", "golang", "rust", "kotlin", "swift",
    "sql", "mysql", "postgresql", "postgres", "mongodb", "redis", "sqlite", "nosql", "graphql",
    "react", "angular", "vue", "nextjs", "node", "nodejs", "express", "django", "flask", "fastapi",
    "spring", "html", "css", "tailwind", "rest", "api", "microservices", "kafka", "rabbitmq",
    "aws", "azure", "gcp", "docker", "kubernetes", "terraform", "jenkins", "git", "linux", "ci/cd",
    "machine learning", "deep learning", "nlp", "llm", "llms", "rag", "langchain", "transformers",
    "pytorch", "tensorflow", "keras", "scikit-learn", "sklearn", "pandas", "numpy", "opencv",
    "computer vision", "generative ai", "genai", "prompt engineering", "mlops", "data science",
    "data analysis", "data engineering", "spark", "hadoop", "airflow", "etl", "tableau", "power bi",
    "n8n", "automation", "selenium", "playwright", "scraping", "agents", "ai agents",
    "cybersecurity", "security", "android", "ios", "flutter", "react native", "dsa", "algorithms",
}))
# One alternation (longest first) scanned once per text, and cached: ranking a few hundred jobs re-reads
# the same résumé and descriptions many times per request.
_SKILLS_RE = re.compile(
    r"(?<![\w+#])(" + "|".join(re.escape(s) for s in sorted(_SKILLS, key=len, reverse=True)) + r")(?![\w+#])",
    re.IGNORECASE)


@lru_cache(maxsize=16384)
def _skills_in(text: str) -> frozenset[str]:
    return frozenset(m.lower() for m in _SKILLS_RE.findall(text or ""))


def prescore(title: str, description: str, resume_text: str, preferred_roles: str = "") -> int:
    """0-100 hint of résumé fit with NO LLM. Coverage of the posting's named skills by the résumé
    (60), a title-keyword hit against preferred roles / résumé skills (25), and a small floor so a
    posting that names no skills still ranks mid rather than last. With no résumé, returns 40."""
    if not (resume_text or "").strip():
        return 40
    job_skills = _skills_in(f"{title} {description}")
    have = _skills_in(resume_text)
    # Divide by at least 4 so a posting that names one skill you happen to have can't claim full fit.
    cov = (len(job_skills & have) / max(len(job_skills), 4)) if job_skills else 0.3
    score = 60 * cov + 15
    title_l = (title or "").lower()
    pref_tokens = [t.strip().lower() for t in re.split(r"[,;/]", preferred_roles or "") if t.strip()]
    if any(p in title_l for p in pref_tokens):
        score += 20
    elif _skills_in(title) & have:
        score += 10
    return max(0, min(100, int(round(score))))


# ── ranking ─────────────────────────────────────────────────────────────────────────────
JOB_PREFERENCE_BONUS = 8  # full-time/new-grad outrank internships at equal fit (user is in 7th sem)


def rank_adjust(role_type: str | None, title: str = "") -> int:
    """Bonus added to a match/prescore for sorting only (never stored, never shown as the score).
    Uses the LLM's role_type when present, else the deterministic title check."""
    if role_type in ("full-time", "new-grad"):
        return JOB_PREFERENCE_BONUS
    if role_type == "internship":
        return 0
    return 0 if role_kind(title) == "internship" else JOB_PREFERENCE_BONUS


def ingest_rank(title: str, description: str, location: str | None, work_mode: str | None,
                resume_text: str = "", preferred_roles: str = "") -> int:
    """Int used as RawItem.relevance for jobs so the per-scan store cap keeps the best-fit,
    India-first, job-over-internship postings instead of just the newest."""
    from .sources._jobutil import location_rank

    base = prescore(title, description, resume_text, preferred_roles)
    base += rank_adjust(None, title)
    if location_rank(location, work_mode) == 0:
        base += 15
    return base


# ── cross-source duplicate key ──────────────────────────────────────────────────────────
_LEGAL_SUFFIXES = {"inc", "ltd", "llp", "llc", "pvt", "private", "limited", "corp", "co", "technologies",
                   "technology", "solutions", "india", "the"}
_TITLE_DECORATION_RE = re.compile(r"\s[-–|,]\s|\(")


def _norm_tokens(text: str, drop: set[str] | None = None) -> str:
    toks = re.findall(r"[a-z0-9]+", (text or "").lower())
    return " ".join(t for t in toks if not (drop and t in drop))


def job_key(company: str | None, title: str | None) -> str | None:
    """Stable identity for 'the same job listed in several places' (other boards, other cities).
    None when the company is unknown — those are never merged (too risky)."""
    comp = _norm_tokens(company or "", _LEGAL_SUFFIXES)
    if not comp:
        return None
    # Drop trailing location decoration ("- Bengaluru", "(Remote)") so city variants collapse.
    core = _TITLE_DECORATION_RE.split(title or "")[0]
    return f"{comp}|{_norm_tokens(core)}"
