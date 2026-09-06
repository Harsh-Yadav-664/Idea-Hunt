"""LLM pre-filter (triage) — a cheap yes/no gate before storage (§7, §12).

Uses a small LLM call to discard vague, unbuildable noise that passes keyword
filters. Fail-open: if the LLM fails, we return True (actionable) rather than
lose a potential opportunity.
"""

from __future__ import annotations

import sys

from .llm import LLMError, LLMProvider
from .models import RawItem

_SYSTEM_PROMPT = (
    "You are a filter for a software project sourcing tool. Read the provided "
    "post title and description and decide if it represents a concrete, actionable "
    "software build request, gig, or opportunity. Ignore whether it is paid or not. "
    "Respond ONLY with a JSON object containing a single boolean key 'is_actionable'."
)


class LLMTriage:
    def __init__(self, provider: LLMProvider):
        self._provider = provider

    def is_actionable(self, item: RawItem) -> bool:
        """Returns True if the item looks like a concrete build opportunity, False if it's noise.
        Fails open (returns True) on any LLM error."""
        if not item.title and not item.description:
            return False

        prompt = f"Title: {item.title}\n\nDescription: {item.description or ''}"
        try:
            resp = self._provider.complete_json(_SYSTEM_PROMPT, prompt)
            val = resp.get("is_actionable", True)
            if isinstance(val, str):
                return val.lower() == "true"
            return bool(val)
        except LLMError as exc:
            print(f"[triage] LLM check failed, assuming actionable: {exc}", file=sys.stderr)
            return True
