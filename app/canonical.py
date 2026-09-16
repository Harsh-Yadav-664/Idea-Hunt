"""Canonical identity — §8 Step 1.

The identity used for dedup is a *normalized* canonical URL, not a raw source URL.
Two sources describing the same GitHub issue (a direct Search hit and a bounty
aggregator that references `owner/repo#number`) must resolve to a byte-identical
string, or the exact-match merge in §8 Step 2 silently fails and you get two rows.

Normalization is deliberately conservative:
  * scheme + host lowercased; `www.` dropped for github.com; http→https for github.com
  * trailing slash and fragment stripped
  * tracking query params (utm_*, gclid, fbclid, …) stripped, but *identity-bearing*
    params kept and sorted — many sites carry identity in the query, not the path
    (Hacker News `item?id=N`, YouTube `watch?v=N`), so blanket-dropping the query
    would collapse every such listing into one row. Remaining params are sorted so
    `?a=1&b=2` and `?b=2&a=1` still produce a byte-identical identity.
  * for github.com only, the path is lowercased too — GitHub treats owner/repo
    case-insensitively (and forbids names differing only by case), so this is safe
    and closes the "Owner/Repo vs owner/repo from two sources" gap.

Non-github hosts keep their path case, since arbitrary paths can be case-sensitive.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_GITHUB_HOSTS = {"github.com", "www.github.com"}

# Unambiguous tracking/analytics params carry no identity — drop them so the same
# listing shared with different campaign tags still dedups. Anything with a `utm_`
# prefix is treated as tracking; these are the non-prefixed offenders. We deliberately
# do NOT drop ambiguous keys like `ref`/`source` (some sites use them for identity).
_TRACKING_PARAMS = {
    "gclid", "fbclid", "msclkid", "yclid", "igshid", "mc_cid", "mc_eid",
    "_hsenc", "_hsmi", "vero_id", "oly_anon_id", "oly_enc_id", "spm",
    "aq", "brelb", "bscr", "cid", "ckey", "elckey", "groupid", "jobage", "p", "pos", "rgn", "scr",
}


def _clean_query(raw_query: str) -> str:
    """Drop tracking params, keep the rest, and sort for a byte-stable identity."""
    kept = [
        (k, v)
        for k, v in parse_qsl(raw_query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return urlencode(sorted(kept))


def normalize_canonical_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return url

    parts = urlsplit(url)
    scheme = (parts.scheme or "https").lower()
    host = parts.netloc.lower()
    path = parts.path.rstrip("/")

    if host in _GITHUB_HOSTS:
        host = "github.com"
        scheme = "https"
        path = path.lower()

    # Keep identity-bearing query params (tracking stripped); always drop the fragment.
    return urlunsplit((scheme, host, path, _clean_query(parts.query), ""))


def github_issue_url(owner: str, repo: str, number: int | str) -> str:
    """Construct a canonical GitHub issue URL from its parts (§8 Step 1).

    This is how a bounty aggregator's item is given the *same* identity as the
    GitHub Search hit for the same issue — the URL is built from owner/repo/number
    rather than trusted from a source's own URL field.
    """
    return normalize_canonical_url(f"https://github.com/{owner}/{repo}/issues/{number}")
