"""Canonical-identity unit tests (§8 Step 1).

Dedup is only as good as the identity it keys on. If two spellings of the same
issue URL don't normalize to a byte-identical string, the exact-match merge in
§8 Step 2 silently fails and you get duplicate items. These tests pin the exact
normalization contract the rest of the pipeline depends on.
"""

from __future__ import annotations

from app.canonical import github_issue_url, normalize_canonical_url


def test_trailing_slash_stripped():
    assert normalize_canonical_url(
        "https://github.com/acme/widgets/issues/42/"
    ) == "https://github.com/acme/widgets/issues/42"


def test_query_and_fragment_dropped():
    assert normalize_canonical_url(
        "https://github.com/acme/widgets/issues/42?utm_source=x#comment-1"
    ) == "https://github.com/acme/widgets/issues/42"


def test_github_host_and_path_lowercased():
    # GitHub treats owner/repo case-insensitively — two sources citing different
    # casings must collide, or the same issue lands as two items.
    assert normalize_canonical_url(
        "HTTPS://WWW.GitHub.com/Acme/Widgets/issues/42"
    ) == "https://github.com/acme/widgets/issues/42"


def test_www_prefix_dropped_and_http_upgraded():
    assert normalize_canonical_url(
        "http://www.github.com/acme/widgets/issues/42"
    ) == "https://github.com/acme/widgets/issues/42"


def test_non_github_host_keeps_path_case():
    # Arbitrary hosts can serve case-sensitive paths, so we must NOT fold case there.
    assert normalize_canonical_url(
        "https://Example.com/Path/To/Thing/"
    ) == "https://example.com/Path/To/Thing"


def test_empty_url_returns_empty():
    assert normalize_canonical_url("") == ""
    assert normalize_canonical_url(None) == ""  # type: ignore[arg-type]


def test_github_issue_url_builds_canonical_form():
    # The constructor a non-GitHub source uses to inherit GitHub's identity.
    assert github_issue_url("Acme", "Widgets", 42) == "https://github.com/acme/widgets/issues/42"
    assert github_issue_url("acme", "widgets", "42") == "https://github.com/acme/widgets/issues/42"
