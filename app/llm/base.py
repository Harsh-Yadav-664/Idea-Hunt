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
from abc import ABC, abstractmethod

from ..config import Settings
from ..config import settings as default_settings

# Providers are told to answer with JSON, but models still wrap it in ```json fences or
# add a stray sentence. These recover the object without a hard failure.
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class LLMError(RuntimeError):
    """Any failure talking to a provider or parsing its reply. `analyze.py` catches this
    per-item, so one bad response is skipped rather than aborting the whole run."""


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

    if provider in ("groq", "nvidia", "openai"):
        from .openai_compat import ENDPOINTS, OpenAICompatProvider

        return OpenAICompatProvider(
            ENDPOINTS[provider], model=cfg.llm_model, api_key=cfg.llm_api_key, client=client
        )
    if provider == "gemini":
        from .gemini import GeminiProvider

        return GeminiProvider(model=cfg.llm_model, api_key=cfg.llm_api_key, client=client)
    if provider == "anthropic":
        from .anthropic import AnthropicProvider

        return AnthropicProvider(model=cfg.llm_model, api_key=cfg.llm_api_key, client=client)

    raise LLMError(
        f"unknown LLM_PROVIDER {provider!r} (expected groq/gemini/nvidia/openai/anthropic/none)"
    )
