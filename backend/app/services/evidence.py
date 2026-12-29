"""Labelled evidence passages gathered with the existing hybrid retrieval (+ rerank) pipeline.

Every AI feature builds its context through ``gather`` so provenance is uniform: each passage
snapshot carries paper ID and title, chunk ID, page range and text.
"""

import uuid
from dataclasses import dataclass, field

from app.generation.prompts import EvidencePassage
from app.retrieval.search import ChunkHit
from app.services.search import SearchService


@dataclass(frozen=True)
class EvidenceItem:
    label: str
    hit: ChunkHit

    @property
    def passage(self) -> EvidencePassage:
        return EvidencePassage(
            self.label,
            self.hit.chunk.text,
            self.hit.paper.title,
            self.hit.chunk.page_start,
            self.hit.chunk.page_end,
        )

    def snapshot(self) -> dict[str, object]:
        return {
            "label": self.label,
            "chunk_id": str(self.hit.chunk.id),
            "paper_id": str(self.hit.paper.id),
            "paper_title": self.hit.paper.title,
            "page_start": self.hit.chunk.page_start,
            "page_end": self.hit.chunk.page_end,
            "score": round(self.hit.score, 4),
            "text": self.hit.chunk.text,
        }


@dataclass
class EvidenceSet:
    items: list[EvidenceItem] = field(default_factory=list)

    @property
    def passages(self) -> list[EvidencePassage]:
        return [item.passage for item in self.items]

    @property
    def labels(self) -> set[str]:
        return {item.label for item in self.items}

    def by_label(self, label: str) -> EvidenceItem | None:
        clean = label.strip().strip("[]").upper()
        return next((item for item in self.items if item.label == clean), None)

    def __len__(self) -> int:
        return len(self.items)


def gather(
    search: SearchService,
    queries: list[tuple[str, uuid.UUID]],
    per_query_k: int,
    max_chars: int,
    min_score: float | None = None,
) -> EvidenceSet:
    """Search each (query, paper) pair; keep unique chunks in order within the character budget."""
    evidence = EvidenceSet()
    seen: set[uuid.UUID] = set()
    used = 0
    for query, paper_id in queries:
        for hit in search.search(query, per_query_k, [paper_id]).hits:
            if hit.chunk.id in seen or (min_score is not None and hit.score < min_score):
                continue
            if used + len(hit.chunk.text) > max_chars and evidence.items:
                return evidence
            seen.add(hit.chunk.id)
            used += len(hit.chunk.text)
            evidence.items.append(EvidenceItem(f"P{len(evidence.items) + 1}", hit))
    return evidence
