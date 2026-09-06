"""Obscura headless-browser bridge (Wave 4).

A thin Python→subprocess layer over the vendored Obscura CLI (`obscura-main/`), used to
render JS-gated marketplaces whose public feeds are dead — Upwork today (its RSS is
410/Cloudflare-403), Fiverr as a documented follow-on. Obscura renders past Cloudflare
in stealth mode and dumps the settled DOM to stdout, which stdlib parsers then read.

Design contract — **fail-soft, exactly like `net.RateLimitedClient.get_text`**: any problem
(binary not found, non-zero exit, timeout, decode error) returns `""`, never raises. A scan
must complete normally whether or not the Obscura binary is present, so a source built on
this bridge simply yields nothing when Obscura is unavailable — no crash, no dead links.

The binary is intentionally *not* built or downloaded by this module. Point `OBSCURA_BIN`
at an `obscura`/`obscura.exe` (prebuilt release zip from the Obscura repo, or
`cargo build --release --features render` from the vendored source), or put it on PATH.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from functools import lru_cache

from .config import settings

# Obscura's `fetch --dump` accepts these; html is what we parse for job cards.
_DUMP_FORMATS = frozenset({"html", "text", "links", "markdown"})

# Leave this much of the overall budget for process spawn + Obscura's post-load settle
# (its own hard-timeout fires at nav_timeout + settle + 10s), so the navigation budget we
# hand Obscura is always comfortably inside the Python subprocess wall-clock timeout.
_SETTLE_HEADROOM_SECONDS = 15
_MIN_NAV_TIMEOUT_SECONDS = 10


@lru_cache(maxsize=1)
def _locate_binary() -> str | None:
    """Resolve the Obscura executable once per process (cached).

    Priority: explicit `OBSCURA_BIN` (settings) → `obscura` / `obscura.exe` on PATH.
    Returns None when nothing is found — callers treat that as "Obscura unavailable".
    """
    configured = settings.obscura_bin
    if configured:
        # An explicit path wins even if not on PATH; accept it if it exists as a file,
        # otherwise fall back to resolving it as a command name on PATH.
        resolved = shutil.which(configured)
        if resolved:
            return resolved
        # `shutil.which` misses absolute paths lacking an executable extension on some
        # setups; trust a configured path that points at an existing file.
        from pathlib import Path

        if Path(configured).is_file():
            return configured
    return shutil.which("obscura") or shutil.which("obscura.exe")


def is_available() -> bool:
    """True if an Obscura binary can be located — lets a source skip cleanly up front."""
    return _locate_binary() is not None


def render(url: str, *, dump: str = "html", selector: str | None = None, timeout: int = 45) -> str:
    """Render `url` through Obscura and return the dumped content (fail-soft → "" on any error).

    `dump` ∈ {html, text, links, markdown}. `selector`, when given, is passed as a "wait for
    this element" hint (Obscura warns and dumps anyway if it never appears — never fatal).
    `timeout` is the overall subprocess wall-clock budget in seconds; Obscura's own navigation
    budget is set a little under it so its internal hard-timeout fires first on a hang.

    Runs `--stealth` (TLS/fingerprint impersonation + tracker blocking) and `--quiet` (logs to
    stderr off, so stdout is pure page content). Safe to call off the pipeline's main thread:
    it only spawns a subprocess and does no shared-state writes.
    """
    binary = _locate_binary()
    if binary is None:
        return ""
    if dump not in _DUMP_FORMATS:
        dump = "html"

    nav_timeout = max(_MIN_NAV_TIMEOUT_SECONDS, timeout - _SETTLE_HEADROOM_SECONDS)
    cmd = [binary, "fetch", url, "--dump", dump, "--stealth", "--quiet",
           "--timeout", str(nav_timeout)]
    if selector:
        cmd += ["--selector", selector]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"[headless] render timed out after {timeout}s: {url}", file=sys.stderr)
        return ""
    except FileNotFoundError:
        # Binary vanished between discovery and exec — treat as unavailable.
        return ""
    except Exception as exc:  # noqa: BLE001 — bridge must never propagate into a scan
        print(f"[headless] render failed ({type(exc).__name__}: {exc}): {url}", file=sys.stderr)
        return ""

    if proc.returncode != 0:
        # Obscura decodes its own errors to stderr; surface a short tail for debugging.
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
        note = tail[0] if tail else f"exit {proc.returncode}"
        print(f"[headless] render exit {proc.returncode} ({note}): {url}", file=sys.stderr)
        return ""

    # Obscura emits UTF-8; decode explicitly (Windows console default is cp1252 and would
    # mangle a rendered page). errors="replace" keeps a stray byte from killing the parse.
    return (proc.stdout or b"").decode("utf-8", "replace")
