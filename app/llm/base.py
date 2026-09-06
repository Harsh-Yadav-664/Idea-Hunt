"""The provider contract + the config-driven factory (§15).

Every provider implements one method — `complete_json(system, user) -> dict` — so the
analysis layer is written once and works against any vendor. `get_provider()` reads
`settings` and returns the selected provider, or `None` when analysis is off. Providers
take an injected HTTP client (default: a `RateLimitedClient`), mirroring `currency.py`,
so the whole layer is exercised offline in tests with a fake client — the suite never
spends a real token.
"""

from __future__ import annotations

import json
import re
import threading
import time
from abc import ABC, abstractmethod

from ..config import Settings
from ..config import settings as default_settings

# Providers are told to answer with JSON, but models still wrap it in ```json fences or
# add a stray sentence. These recover the object without a hard failure.
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class LLMError(RuntimeError):
    """Any failure talking to a provider or parsing its reply. `analyze.py` catches this
    per-item, so one bad response is skipped rather than aborting the whole run."""


class LLMRateLimitError(LLMError):
    """A provider refused for rate-limit / quota / transient-overload reasons (HTTP 429, or a
    5xx that survived net.py's retries). `MultiProvider` treats this as "this provider is busy,
    try the next one"; a plain `LLMError` (a genuine request failure) is NOT retried across
    providers — it would fail everywhere, so it surfaces per-item immediately."""


# Statuses that mean "this provider is busy, another might not be": 429 (rate limit) plus the
# transient 5xx family net.py already retries. A wrapped failure carrying one of these is
# promoted to LLMRateLimitError so MultiProvider can fail over instead of dropping the item.
_RATE_LIMIT_STATUS = frozenset({429, 500, 502, 503, 504})

# Message fragments that signal a quota/rate problem when no clean status code is available.
_RATE_LIMIT_HINTS = ("rate limit", "rate_limit", "too many requests", "quota",
                     "insufficient_quota", "overloaded")


def _is_rate_limit(exc: Exception) -> bool:
    """Whether `exc` looks like a provider rate-limit/overload. Duck-typed on `.response
    .status_code` (httpx.HTTPStatusError carries it) so this module needn't import httpx, with a
    conservative message-substring fallback for providers that signal quota without a status."""
    resp = getattr(exc, "response", None)
    if getattr(resp, "status_code", None) in _RATE_LIMIT_STATUS:
        return True
    text = str(exc).lower()
    return any(hint in text for hint in _RATE_LIMIT_HINTS)


def extract_json(text: str) -> dict:
    """Parse a model reply into a dict, tolerating fences and surrounding prose.

    Tries, in order: a straight parse, a fenced ```json block, then the first `{…}` span.
    Raises LLMError if none yields a JSON object — the caller skips that item."""
    text = (text or "").strip()
    if not text:
        raise LLMError("empty model response")

    candidates = [text]
    m = _FENCE_RE.search(text)
    if m:
        candidates.append(m.group(1).strip())
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])

    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise LLMError(f"could not parse JSON from response: {text[:200]}")


class LLMProvider(ABC):
    """Base for every provider. Subclasses implement `complete_json` and set `name`."""

    name: str = "base"

    def __init__(self, *, model: str, api_key: str, client=None):
        self.model = model
        self.api_key = api_key
        self._client = client
        self._owns_client = client is None

    @abstractmethod
    def complete_json(self, system: str, user: str) -> dict:
        """Return the model's reply parsed as a dict, or raise LLMError."""
        raise NotImplementedError

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()

    def _http(self):
        """The injected client, or a lazily-built one with a generous timeout — LLM
        completions routinely take longer than the 30s a source fetch assumes."""
        if self._client is None:
            from ..net import RateLimitedClient

            self._client = RateLimitedClient(default_settings.request_delay_seconds, timeout=120.0)
        return self._client


class _Pacer:
    """Thread-safe per-provider minimum-interval spacer for the concurrent analyze pool.

    `wait(name)` blocks just long enough that successive calls to the SAME provider are at least
    `min_interval` apart across all analyze threads — proactive RPM throttling (NVIDIA ≈ 40 rpm ⇒
    1.6s ≈ 37 rpm) so we stay under the ceiling instead of only reacting to 429s. Scheduling is
    serialized under a lock but the sleep happens outside it, so N threads hitting one provider get
    spaced out rather than all parked on the lock. `min_interval <= 0` disables it (no-op)."""

    def __init__(self, min_interval: float):
        self._min = max(0.0, min_interval)
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}

    def wait(self, name: str) -> None:
        if self._min <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next.get(name, 0.0))
            self._next[name] = start + self._min
            sleep_for = start - now
        if sleep_for > 0:
            time.sleep(sleep_for)


class MultiProvider(LLMProvider):
    """An ordered chain of providers that fails over on rate-limit/overload (Wave 4).

    `get_provider_for("analyze")` wraps the real analyze provider(s) in one of these: each
    `complete_json` tries the providers in order, advancing to the next ONLY on an
    `LLMRateLimitError` (429 / transient 5xx). A genuine `LLMError` surfaces immediately — it would
    fail on every provider, so retrying the chain just burns tokens. With ≥2 keys (e.g. Groq +
    NVIDIA) this makes "Groq is low, NVIDIA takes over" automatic; with one it still provides the
    per-provider pacing the concurrent pool needs. Thread-safe: each sub-provider owns its own
    httpx client and the pacer is locked, so one instance is shared across the analyze workers."""

    def __init__(self, providers: list[LLMProvider], *, min_interval: float = 0.0):
        if not providers:
            raise LLMError("MultiProvider needs at least one provider")
        self._providers = providers
        self._pacer = _Pacer(min_interval)
        self.name = (providers[0].name if len(providers) == 1
                     else "multi(" + "→".join(p.name for p in providers) + ")")
        # Sub-providers manage their own clients; the base close()/_http() machinery is unused.
        self._client = None
        self._owns_client = False
        # Wave 6 — round-robin start index so concurrent analyze calls SPREAD across providers
        # (Groq + NVIDIA run in parallel, ~2× throughput) instead of all piling onto providers[0]
        # and only spilling to the next on a 429. Failover order is preserved: each call still
        # walks the whole chain, just starting from a rotating offset.
        self._rr_lock = threading.Lock()
        self._rr = 0

    def complete_json(self, system: str, user: str) -> dict:
        n = len(self._providers)
        with self._rr_lock:
            start = self._rr
            self._rr = (self._rr + 1) % n
        last: LLMRateLimitError | None = None
        for offset in range(n):
            provider = self._providers[(start + offset) % n]
            self._pacer.wait(provider.name)
            try:
                return provider.complete_json(system, user)
            except LLMRateLimitError as exc:  # busy — fall through to the next provider in the chain
                last = exc
                continue
        # Every provider was rate-limited: re-raise the last so the item is skipped/retried later.
        raise last or LLMError(f"{self.name}: no providers available")

    def close(self) -> None:
        for provider in self._providers:
            provider.close()


def _build_provider(provider: str, model: str, api_key: str, client) -> "LLMProvider":
    """Construct a provider instance from an already-resolved (provider, model, key).

    Shared by get_provider (the legacy single-provider path) and get_provider_for
    (per-task routing). Providers are per-instance and take an injected client, so tests
    stay offline and triage/analysis can hold independent clients on different endpoints."""
    if provider in ("groq", "nvidia", "openai"):
        from .openai_compat import ENDPOINTS, OpenAICompatProvider

        return OpenAICompatProvider(ENDPOINTS[provider], model=model, api_key=api_key, client=client)
    if provider == "gemini":
        from .gemini import GeminiProvider

        return GeminiProvider(model=model, api_key=api_key, client=client)
    if provider == "anthropic":
        from .anthropic import AnthropicProvider

        return AnthropicProvider(model=model, api_key=api_key, client=client)

    raise LLMError(
        f"unknown LLM provider {provider!r} (expected groq/gemini/nvidia/openai/anthropic/none)"
    )


# Providers eligible as AUTOMATIC analyze fallbacks: the OpenAI-compatible endpoints, which
# self-default their model (so a fallback needs no per-provider model config). The primary
# analyze provider leads the chain regardless of its type; these fill in behind it, in order.
_FALLBACK_PROVIDERS = ("groq", "nvidia", "openai")


def _analyze_provider_chain(
    cfg: Settings, *, primary_provider: str, primary_model: str, primary_key: str
) -> list["LLMProvider"]:
    """Ordered `[primary, …fallbacks]` provider chain for analysis (Wave 4 MultiProvider).

    The primary (the resolved analyze provider) leads with its configured model; every OTHER
    OpenAI-compatible provider that has a key configured is appended as a fallback, built with its
    own default model. Length 1 (no extra keys) is normal — the chain still gives the concurrent
    pool its per-provider pacing; length ≥2 gives Groq↔NVIDIA-style automatic fail-over."""
    keys = getattr(cfg, "provider_keys", None) or {}
    chain = [_build_provider(primary_provider, primary_model, primary_key, None)]
    for prov in _FALLBACK_PROVIDERS:
        if prov == primary_provider:
            continue
        key = keys.get(prov)
        if key:
            chain.append(_build_provider(prov, "", key, None))
    return chain


def get_provider(cfg: Settings | None = None, *, client=None) -> "LLMProvider | None":
    """Build the configured provider, or None when analysis is disabled.

    None is returned when the provider is "none"/blank OR no API key is set — the caller
    (analyze.py) treats that as "skip analysis", so ingestion never depends on an LLM.
    An injected `client` (used by tests) is threaded through to the provider.
    """
    cfg = cfg or default_settings
    provider = (cfg.llm_provider or "").lower()
    if not provider or provider == "none":
        return None
    if not cfg.llm_api_key:
        return None
    return _build_provider(provider, cfg.llm_model, cfg.llm_api_key, client)


# When a role's model is left blank, triage wants a SMALL/fast model (not the provider's
# heavyweight default that analysis uses). Analysis intentionally has no entry here — a
# blank analyze model falls through to the provider's own default (e.g. groq gpt-oss-120b).
_TRIAGE_MODEL_DEFAULTS = {
    "groq": "llama-3.1-8b-instant",
    "nvidia": "meta/llama-3.1-8b-instruct",
    "openai": "gpt-4o-mini",
}


def get_provider_for(
    role: str, cfg: Settings | None = None, *, client=None
) -> "LLMProvider | None":
    """Build the provider for a task role ('triage' | 'analyze'), or None if unconfigured.

    Per-task routing (§15): the role's provider/model come from LLM_{ROLE}_PROVIDER/MODEL,
    each falling back to the generic LLM_PROVIDER/LLM_MODEL (resolved in config). The API key
    is looked up per-provider in cfg.provider_keys — so triage can run on Groq's small model
    while analysis runs on NVIDIA's big one, each using its own key. If the role's provider has
    no key, we fall back to the primary provider+key rather than fail. Returns None (caller
    skips, exactly like get_provider) when nothing is configured — ingestion never needs an LLM.
    """
    cfg = cfg or default_settings
    if role == "triage":
        provider = (cfg.llm_triage_provider or cfg.llm_provider or "").lower()
        model = cfg.llm_triage_model
    elif role == "analyze":
        provider = (cfg.llm_analyze_provider or cfg.llm_provider or "").lower()
        model = cfg.llm_analyze_model
    else:
        raise LLMError(f"unknown LLM role {role!r} (expected 'triage' or 'analyze')")

    if not provider or provider == "none":
        return None

    keys = getattr(cfg, "provider_keys", None) or {}
    api_key = keys.get(provider, "")
    if not api_key:
        # The role's provider has no key configured — fall back to the primary provider,
        # so setting only GROQ_API_KEY still powers both roles out of the box.
        primary = (cfg.llm_provider or "").lower()
        if primary and cfg.llm_api_key:
            provider, api_key = primary, cfg.llm_api_key
        else:
            return None

    # Wave 4 — for a real analysis run (client is None; injected test clients stay a bare single
    # provider), wrap the provider(s) so we (a) fail over Groq↔NVIDIA↔… whenever more than one key
    # is set and (b) proactively pace each provider under its RPM ceiling for the concurrent
    # analyze pool. A single key yields a one-element chain — same behaviour, plus that pacing.
    if role == "analyze" and client is None:
        chain = _analyze_provider_chain(
            cfg, primary_provider=provider, primary_model=model, primary_key=api_key
        )
        return MultiProvider(chain, min_interval=cfg.llm_min_interval_seconds)

    if not model and role == "triage":
        model = _TRIAGE_MODEL_DEFAULTS.get(provider, "")
    return _build_provider(provider, model, api_key, client)
