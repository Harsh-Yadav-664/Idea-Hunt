"""The Source contract.

A source's only job is to *produce* normalized `RawItem`s from some external feed.
It must not touch the database, dedup, or currency — those are the pipeline's job.
Adding a new source (Algora, Kaggle, …) means writing one `fetch()`; nothing
downstream changes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator

from ..models import RawItem


class Source(ABC):
    #: short identifier stored on item_sources.source_name later (github / algora / …)
    name: str = "base"
    #: category assigned when no reward is attached (PRD §9 source-default table)
    default_category: str = "opensource"
    #: top-level section this source feeds (Wave 4): ideas (default) / competitions / jobs.
    #: The pipeline stamps it onto every RawItem so the feed can be section-scoped even after
    #: the reward-first `paid-bounty` category promotion would otherwise hide competitions.
    section: str = "ideas"

    @abstractmethod
    def fetch(self) -> Iterator[RawItem]:
        """Yield RawItems. May raise on network errors — the pipeline isolates that."""
        raise NotImplementedError
