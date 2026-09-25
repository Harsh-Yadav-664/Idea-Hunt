"""Anthropic Claude adapter (§15) — raw Messages API over the shared injected HTTP client.

Paid, so it is never auto-chained: it only runs when the owner sets LLM_PROVIDER (or
LLM_ANALYZE_PROVIDER) to `anthropic` with ANTHROPIC_API_KEY. The whole LLM layer is raw HTTP on one
injected client (offline-testable), so this adapter stays raw HTTP too.

Request shape for current models: the system prompt is a top-level `system` string; no sampling params
(`temperature` returns a 400 on Claude Opus 5); `output_config.effort = "low"` because this route is
short structured classification; `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`)
re-runs a safety-declined request server-side instead of failing. Adaptive thinking is on by default,
so the reply can start with a `thinking` block — the answer is the first `text` block.
"""

from __future__ import annotations

from .base import LLMError, LLMProvider, extract_json

DEFAULT_MODEL = "claude-opus-5"  # override with LLM_MODEL / LLM_ANALYZE_MODEL
URL = "https://api.anthropic.com/v1/messages"
VERSION = "2023-06-01"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, *, model: str, api_key: str, client=None):
        super().__init__(model=model or DEFAULT_MODEL, api_key=api_key, client=client)

    def complete_json(self, system: str, user: str) -> dict:
        payload = {
            "model": self.model,
            "max_tokens": 16000,  # thinking tokens count toward it; the JSON answer itself is short
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": "low"},
            "fallbacks": "default",
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": VERSION,
            "anthropic-beta": FALLBACK_BETA,
            "Content-Type": "application/json",
        }
        try:
            data = self._http().post_json(URL, json=payload, headers=headers)
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"anthropic request failed: {exc}") from exc
        if data.get("stop_reason") == "refusal":
            raise LLMError(f"anthropic declined the request: {(data.get('stop_details') or {}).get('category')}")
        text = next((b.get("text") for b in data.get("content") or []
                     if isinstance(b, dict) and b.get("type") == "text" and b.get("text")), None)
        if not text:
            raise LLMError(f"anthropic returned no text (stop_reason={data.get('stop_reason')})")
        return extract_json(text)
