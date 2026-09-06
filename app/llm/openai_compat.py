"""OpenAI-compatible chat providers: Groq, NVIDIA NIM, and OpenAI itself.

All three speak the same wire protocol — `POST {base}/chat/completions` with a
`messages` array and `response_format={"type":"json_object"}` — so one class covers
them, parameterized by endpoint. Groq is the default (free tier, fast). The only
per-vendor difference is the base URL and the sensible default model, captured in
`_Endpoint`; everything else is shared.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import LLMError, LLMProvider, LLMRateLimitError, _is_rate_limit, extract_json


@dataclass(frozen=True)
class _Endpoint:
    name: str
    base_url: str
    default_model: str


# Model names drift — providers rename and retire them. These are current sensible
# defaults; override any of them with LLM_MODEL rather than editing here.
ENDPOINTS: dict[str, _Endpoint] = {
    "groq": _Endpoint("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "nvidia": _Endpoint(
        "nvidia", "https://integrate.api.nvidia.com/v1", "meta/llama-3.3-70b-instruct"
    ),
    "openai": _Endpoint("openai", "https://api.openai.com/v1", "gpt-4o-mini"),
}


class OpenAICompatProvider(LLMProvider):
    def __init__(self, endpoint: _Endpoint, *, model: str, api_key: str, client=None):
        super().__init__(model=model or endpoint.default_model, api_key=api_key, client=client)
        self.name = endpoint.name
        self._endpoint = endpoint

    def complete_json(self, system: str, user: str) -> dict:
        url = f"{self._endpoint.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,  # low: we want consistent structured extraction, not prose
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            data = self._http().post_json(url, json=payload, headers=headers)
            content = data["choices"][0]["message"]["content"]
        except LLMError:
            raise
        except Exception as exc:  # network error, non-200, unexpected shape
            if _is_rate_limit(exc):
                # 429 / quota / transient overload → let MultiProvider fail over to the next one.
                raise LLMRateLimitError(f"{self.name} rate-limited: {exc}") from exc
            raise LLMError(f"{self.name} request failed: {exc}") from exc
        return extract_json(content)
