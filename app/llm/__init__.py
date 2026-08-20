"""Provider-agnostic LLM layer (§15).

Import surface for the rest of the app:

    from .llm import get_provider, LLMError

`get_provider()` returns a ready `LLMProvider`, or `None` when analysis is disabled
(provider == "none") or no API key is configured — the caller treats `None` as
"skip analysis, ingestion still works". No provider is coupled into the app: adding
one means adding an adapter here, not touching analyze.py.
"""

from __future__ import annotations

from .base import LLMError, LLMProvider, extract_json, get_provider

__all__ = ["LLMError", "LLMProvider", "extract_json", "get_provider"]
