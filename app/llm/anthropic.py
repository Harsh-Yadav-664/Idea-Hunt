"""Anthropic Claude adapter (§15).

The Messages API takes the system prompt as a top-level `system` string (not a message),
requires an explicit `max_tokens`, and pins an `anthropic-version` header with the key in
`x-api-key`. The reply text lives at `content[0].text`. Anthropic has no dedicated JSON
mode, so we lean on the prompt + `extract_json`'s fence/brace tolerance. Same injected
client as the rest of the layer.
"""

from __future__ import annotations

from .base import LLMError, LLMProvider, extract_json

# Not a free tier, but supported for parity. Override with LLM_MODEL; "-latest" tracks the
# current snapshot. Verify the current model name for your account.
DEFAULT_MODEL = "claude-3-5-haiku-latest"
URL = "https://api.anthropic.com/v1/messages"
VERSION = "2023-06-01"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, *, model: str, api_key: str, client=None):
        super().__init__(model=model or DEFAULT_MODEL, api_key=api_key, client=client)

    def complete_json(self, system: str, user: str) -> dict:
        payload = {
            "model": self.model,
            "max_tokens": 2000,
            "temperature": 0.2,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": VERSION,
            "Content-Type": "application/json",
        }
        try:
            data = self._http().post_json(URL, json=payload, headers=headers)
            content = data["content"][0]["text"]
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"anthropic request failed: {exc}") from exc
        return extract_json(content)
