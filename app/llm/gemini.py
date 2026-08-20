"""Google Gemini adapter (§15).

Gemini's Generative Language API differs from the OpenAI shape: the system prompt goes
in `systemInstruction`, the user turn in `contents`, JSON mode is requested via
`generationConfig.response_mime_type`, and the key rides in an `x-goog-api-key` header.
The reply text is dug out of `candidates[0].content.parts[0].text`. Same injected-client
pattern as the others, so it's offline-testable.
"""

from __future__ import annotations

from .base import LLMError, LLMProvider, extract_json

# Free tier available with a Google AI Studio key. Override with LLM_MODEL; model names
# change (gemini-2.0-flash, gemini-1.5-flash, …) — verify the current one for your key.
DEFAULT_MODEL = "gemini-2.0-flash"
BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, *, model: str, api_key: str, client=None):
        super().__init__(model=model or DEFAULT_MODEL, api_key=api_key, client=client)

    def complete_json(self, system: str, user: str) -> dict:
        url = f"{BASE}/{self.model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2, "response_mime_type": "application/json"},
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        try:
            data = self._http().post_json(url, json=payload, headers=headers)
            content = data["candidates"][0]["content"]["parts"][0]["text"]
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"gemini request failed: {exc}") from exc
        return extract_json(content)
