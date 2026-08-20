"""Anchors pytest's rootdir here so `from app import ...` resolves in every test.

Its mere presence at the repo root puts this directory on sys.path (pytest prepend
import mode), so tests need no path hacks. No fixtures live here yet — each dedup
test builds its own in-memory SQLite connection (see tests/test_dedup.py) so the
suite never touches the real data/projects.db.
"""

# Exclude the Obscura source tree (kept for future reference) from pytest collection
# — it has its own test files that require numpy, which is not a project dependency.
collect_ignore_glob = ["obscura-main/*"]
