"""Dense, BM25, and hybrid vector/text search over persisted chunks (FR-08, FR-24)."""

import re
import uuid
from dataclasses import dataclass, replace

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models import Chunk, Document, Paper

# hnsw.iterative_scan (used below) was added in pgvector 0.8.0; older versions reject the setting.
MIN_PGVECTOR_VERSION = (0, 8, 0)


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a version like ``0.8.0`` into a comparable tuple; non-numeric parts end the parse."""
    parts: list[int] = []
    for piece in raw.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def installed_pgvector_version(session: Session) -> str | None:
    version: str | None = session.execute(
        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    ).scalar_one_or_none()
    return version


def pgvector_version_problem(version: str | None) -> str | None:
    """Return a user-readable problem if the installed pgvector cannot serve searches."""
    if version is None:
        return "pgvector extension not installed"
    if parse_version(version) < MIN_PGVECTOR_VERSION:
        required = ".".join(map(str, MIN_PGVECTOR_VERSION))
        return f"pgvector {version} is installed; {required} or newer is required"
    return None


@dataclass(frozen=True)
class ChunkHit:
    chunk: Chunk
    paper: Paper
    score: float
    """Cosine similarity between the query and chunk embeddings, in [-1, 1], in every search mode.
    Evidence thresholds (``qa_min_score``) are calibrated on this value. When Q&A adds candidates
    for a paper the question names (``SearchService._add_title_candidates``), it is the higher of
    the cosines with the question and with the question plus that paper's title."""
    rank_score: float | None = None
    """Mode-specific ordering score: BM25 ``ts_rank_cd``, RRF score, or cross-encoder logit.
    ``None`` for dense search, where ``score`` is the ordering score."""


def search_chunks(
    session: Session,
    query_vector: list[float],
    top_k: int,
    paper_ids: list[uuid.UUID] | None = None,
) -> list[ChunkHit]:
    """Dense semantic vector search via HNSW cosine distance (FR-08)."""
    session.execute(
        text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(max(40, top_k * 2))}
    )
    session.execute(text("SELECT set_config('hnsw.iterative_scan', 'strict_order', true)"))

    distance = Chunk.embedding.cosine_distance(query_vector).label("distance")
    statement = (
        select(Chunk, Paper, distance)
        .join(Document, Chunk.document_id == Document.id)
        .join(Paper, Document.paper_id == Paper.id)
        .order_by(distance, Chunk.id)
        .limit(top_k)
    )
    if paper_ids:
        statement = statement.where(Paper.id.in_(paper_ids))
    return [
        ChunkHit(chunk=chunk, paper=paper, score=1.0 - float(dist))
        for chunk, paper, dist in session.execute(statement).all()
    ]


MAX_EXPANSION_TITLES = 3
_MIN_ALIAS_CHARS = 3


def title_aliases(title: str) -> list[str]:
    """Short names a reader uses for a paper: the part before ':' and its first comma segment.

    "LLaMA: Open and Efficient ..." -> ["LLaMA"]; titles without a colon have no alias.
    """
    if ":" not in title:
        return []
    head = title.split(":", 1)[0].strip()
    aliases = [head, head.split(",", 1)[0].strip()]
    return list(dict.fromkeys(a for a in aliases if len(a) >= _MIN_ALIAS_CHARS))


def titles_named_in(question: str, titles: list[str]) -> list[str]:
    """Titles whose short name appears as a whole word in the question but whose full title does
    not, so the retrieval query can carry the descriptive title (a bare "LLaMA" embeds poorly)."""
    folded = question.casefold()
    matched: list[str] = []
    for title in titles:
        if title.casefold() in folded:
            continue
        for alias in title_aliases(title):
            if re.search(rf"(?<!\w){re.escape(alias.casefold())}(?!\w)", folded):
                matched.append(title)
                break
        if len(matched) == MAX_EXPANSION_TITLES:
            break
    return matched


DOMINANT_SHARE = 2 / 3


def dominant_paper(hits: list[ChunkHit], min_share: float = DOMINANT_SHARE) -> str | None:
    """Title of the paper that owns the top hit and at least ``min_share`` of all hits, if any."""
    if len(hits) < 2:
        return None
    top = hits[0].paper.id
    share = sum(1 for hit in hits if hit.paper.id == top) / len(hits)
    return hits[0].paper.title if share >= min_share else None


MIN_TERM_CHUNKS = 3
MIN_TERM_RATIO = 2.0
INTRO_CHUNKS = 3
_NAME_TOKEN = re.compile(r"\w+(?:[-.]\w+)*")


def looks_like_name(token: str) -> bool:
    """Model and method names carry a digit or an inner capital: GPT-3, T5, fastText, ELMo, LoRA.

    Plain words ("main", "score", "Transformer") are left out: a long paper would otherwise
    "own" generic words simply because it has the most chunks.
    """
    if len(token) < 2 or token.isdigit():
        return False
    return any(ch.isdigit() for ch in token) or any(ch.isupper() for ch in token[1:])


def papers_owning_terms(
    session: Session, question: str, paper_ids: list[uuid.UUID] | None = None
) -> list[str]:
    """Titles of papers that own a word of the question, measured on the indexed text.

    A paper owns a word if at least ``MIN_TERM_CHUNKS`` of its chunks contain the word (stemmed,
    stop words ignored, hyphenated names such as "GPT-3" kept whole) and it has at least
    ``MIN_TERM_RATIO`` times as many such chunks as any other paper, and it uses the word in its
    first ``INTRO_CHUNKS`` chunks (title, abstract, start of the introduction), where a paper
    introduces its own method's name. Model names that are not in a title ("GPT-3", "fastText",
    "ELMo") are found this way, for any paper added later, while words common to many papers
    ("attention") own nothing, and datasets or metrics that one long paper merely uses most
    ("WMT" in T5) are not taken for its name. A ratio rather than a share keeps the test stable
    as minor mentions accumulate in a growing library.
    """
    owners: list[str] = []
    terms = [t for t in _NAME_TOKEN.findall(question) if looks_like_name(t)]
    for term in dict.fromkeys(t.casefold() for t in terms):
        query = func.plainto_tsquery("english", term)
        statement = (
            select(
                Paper.title,
                func.count().label("n"),
                func.count().filter(Chunk.ordinal < INTRO_CHUNKS).label("intro"),
            )
            .select_from(Chunk)
            .join(Document, Chunk.document_id == Document.id)
            .join(Paper, Document.paper_id == Paper.id)
            .where(Chunk.text_tsv.op("@@")(query))
            .group_by(Paper.title)
            .order_by(func.count().desc(), Paper.title)
        )
        if paper_ids:
            statement = statement.where(Paper.id.in_(paper_ids))
        counts = session.execute(statement).all()
        if not counts:
            continue
        title, top, intro = counts[0]
        runner_up = counts[1][1] if len(counts) > 1 else 0
        owned = top >= MIN_TERM_CHUNKS and top >= MIN_TERM_RATIO * runner_up and intro > 0
        if owned and title not in owners:
            owners.append(title)
        if len(owners) == MAX_EXPANSION_TITLES:
            break
    return owners


def paper_rows(
    session: Session, paper_ids: list[uuid.UUID] | None = None
) -> list[tuple[uuid.UUID, str]]:
    """(id, title) of the papers in scope, ordered by title."""
    statement = select(Paper.id, Paper.title).order_by(Paper.title, Paper.id)
    if paper_ids:
        statement = statement.where(Paper.id.in_(paper_ids))
    return [(pid, title) for pid, title in session.execute(statement).all()]


_TERM = re.compile(r"\W+")


def bm25_terms(query_text: str) -> list[str]:
    """Reduce a query to alphanumeric terms that are safe inside a ``to_tsquery`` OR expression."""
    terms = (_TERM.sub("", word) for word in query_text.split())
    return [term for term in terms if len(term) > 1]


def search_bm25_chunks(
    session: Session,
    query_text: str,
    query_vector: list[float],
    top_k: int,
    paper_ids: list[uuid.UUID] | None = None,
) -> list[ChunkHit]:
    """Sparse full-text search ranked by ``ts_rank_cd`` over the stored ``text_tsv`` column
    (GIN-indexed, migration 0006). Each hit also carries its cosine similarity (``score``).
    """
    terms = bm25_terms(query_text)
    if terms:
        tsquery = func.to_tsquery("english", " | ".join(terms))
    else:
        tsquery = func.websearch_to_tsquery("english", query_text)

    rank = func.ts_rank_cd(Chunk.text_tsv, tsquery).label("rank")
    distance = Chunk.embedding.cosine_distance(query_vector).label("distance")
    statement = (
        select(Chunk, Paper, rank, distance)
        .join(Document, Chunk.document_id == Document.id)
        .join(Paper, Document.paper_id == Paper.id)
        .where(Chunk.text_tsv.op("@@")(tsquery))
        .order_by(rank.desc(), Chunk.id)
        .limit(top_k)
    )
    if paper_ids:
        statement = statement.where(Paper.id.in_(paper_ids))

    return [
        ChunkHit(chunk=chunk, paper=paper, score=1.0 - float(dist), rank_score=float(r))
        for chunk, paper, r, dist in session.execute(statement).all()
    ]


def search_hybrid_chunks(
    session: Session,
    query_vector: list[float],
    query_text: str,
    top_k: int,
    paper_ids: list[uuid.UUID] | None = None,
    candidate_k: int = 40,
    rrf_k: int = 60,
    dense_weight: float = 1.0,
    sparse_weight: float = 1.0,
) -> list[ChunkHit]:
    """Hybrid search combining dense HNSW and BM25 FTS with Reciprocal Rank Fusion (RRF) (FR-24).

    Hits are ordered by RRF score (``rank_score``, ties broken by chunk ID); ``score`` stays the
    cosine similarity so evidence thresholds mean the same thing in every mode.
    """
    dense_hits = search_chunks(session, query_vector, candidate_k, paper_ids)
    bm25_hits = search_bm25_chunks(session, query_text, query_vector, candidate_k, paper_ids)

    rrf_scores: dict[uuid.UUID, float] = {}
    hit_map: dict[uuid.UUID, ChunkHit] = {}
    for hits, weight in ((dense_hits, dense_weight), (bm25_hits, sparse_weight)):
        for rank_idx, hit in enumerate(hits, start=1):
            cid = hit.chunk.id
            hit_map.setdefault(cid, hit)
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + weight / (rrf_k + rank_idx)

    ordered = sorted(rrf_scores, key=lambda cid: (-rrf_scores[cid], str(cid)))
    return [replace(hit_map[cid], rank_score=rrf_scores[cid]) for cid in ordered[:top_k]]
