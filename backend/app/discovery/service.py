"""Academic discovery: fan-out search, citation exploration, recommendations and import.

Every provider call is real; a provider that fails or is not configured is reported per search
(``sources`` in the response) instead of being silently dropped or replaced by invented data.
Ranking combines each provider's own rank (reciprocal-rank fusion) with local embedding similarity
between the query and title+abstract, and the score is returned so the UI can show it.
"""

import logging
import math
import re
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConflictError, InvalidInputError, NotFoundError, UpstreamError
from app.db.models import Paper, PaperSource
from app.db.platform_models import (
    LibraryItem,
    RecommendationFeedback,
    ResearchInterest,
    SavedSearch,
    SearchHistory,
)
from app.discovery.models import (
    DiscoveredPaper,
    DiscoveryQuery,
    deduplicate,
    normalize_arxiv,
    normalize_doi,
    normalize_title,
)
from app.discovery.providers import (
    ArxivProvider,
    CoreProvider,
    CrossrefProvider,
    EuropePMCProvider,
    OpenAlexProvider,
    Provider,
    PubMedProvider,
    SemanticScholarProvider,
)
from app.retrieval.embedding import Embedder
from app.services.access import AccessService, accessible_paper_ids_query

logger = logging.getLogger(__name__)

MODES = ("all", "keywords", "title", "author", "doi")
SORTS = ("relevance", "citations", "date")
FEEDBACK_ACTIONS = ("saved", "dismissed", "relevant", "irrelevant")
_RRF_K = 60
_TYPE_WORDS = {
    "conference": ("conference", "proceedings"),
    "article": ("article", "journal"),
    "review": ("review",),
    "preprint": ("preprint", "posted", "repository"),
    "book": ("book",),
}
_FEEDBACK_KEYS = ("title", "authors", "year", "venue", "ids", "url")
_LOOKUP_ORDER = ("openalex", "semantic_scholar", "crossref", "pubmed")
_BARE_ARXIV = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")


def build_providers(
    settings: Any,
    arxiv_search: Callable[[str, int], list[Any]] | None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Provider]:
    """Providers enabled in ``SLIP_DISCOVERY_PROVIDERS`` (keys/contacts from settings)."""
    timeout = settings.discovery_timeout_seconds
    contact = settings.contact_email
    factories: dict[str, Callable[[], Provider]] = {
        "openalex": lambda: OpenAlexProvider(timeout, contact, transport=transport),
        "semantic_scholar": lambda: SemanticScholarProvider(
            timeout, contact, settings.semantic_scholar_api_key, transport=transport
        ),
        "crossref": lambda: CrossrefProvider(timeout, contact, transport=transport),
        "pubmed": lambda: PubMedProvider(
            timeout, contact, settings.ncbi_api_key, transport=transport
        ),
        "europepmc": lambda: EuropePMCProvider(timeout, contact, transport=transport),
        "core": lambda: CoreProvider(timeout, contact, settings.core_api_key, transport=transport),
    }
    if arxiv_search is not None:
        factories["arxiv"] = lambda: ArxivProvider(arxiv_search)
    return {name: factories[name]() for name in settings.discovery_providers if name in factories}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _paper_text(paper: DiscoveredPaper) -> str:
    return f"{paper.title}. {(paper.abstract or '')[:1500]}"


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(value[: len(fmt) + 2], fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


class DiscoveryService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        providers: dict[str, Provider],
        embedder: Embedder,
        access: AccessService,
        ingestion: Any,
        max_workers: int = 8,
    ) -> None:
        self._sessions = session_factory
        self.providers = providers
        self._embedder = embedder
        self._access = access
        self._ingestion = ingestion
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="discovery")

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        for provider in self.providers.values():
            close = getattr(provider, "close", None)
            if callable(close):
                close()

    # ---- provider status ------------------------------------------------------------------------

    def sources(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "available": provider.available,
                "reason": None if provider.available else "API key not configured",
            }
            for name, provider in self.providers.items()
        ]

    def _provider(self, name: str) -> Any | None:
        provider = self.providers.get(name)
        return provider if provider is not None and provider.available else None

    # ---- search ---------------------------------------------------------------------------------

    @staticmethod
    def validate(query: DiscoveryQuery) -> None:
        if not query.text.strip() and not query.author:
            raise InvalidInputError("Enter search text")
        if len(query.text) > 500:
            raise InvalidInputError("Search text must be at most 500 characters")
        if query.mode not in MODES:
            raise InvalidInputError(f"mode must be one of {', '.join(MODES)}")
        if query.sort not in SORTS:
            raise InvalidInputError(f"sort must be one of {', '.join(SORTS)}")
        if query.year_from and query.year_to and query.year_from > query.year_to:
            raise InvalidInputError("year_from must not be after year_to")
        if not 1 <= query.page <= 50 or not 1 <= query.page_size <= 50:
            raise InvalidInputError("page must be 1-50 and page_size 1-50")
        if query.mode == "doi" and normalize_doi(query.text) is None:
            raise InvalidInputError("That does not look like a DOI")

    def search(
        self,
        user_id: uuid.UUID,
        query: DiscoveryQuery,
        sources: Iterable[str] | None = None,
        record: bool = True,
    ) -> dict[str, Any]:
        self.validate(query)
        wanted = list(sources) if sources else list(self.providers)
        unknown = [s for s in wanted if s not in self.providers]
        if unknown:
            raise InvalidInputError(f"Unknown or disabled sources: {', '.join(unknown)}")
        statuses: list[dict[str, Any]] = []
        futures = {}
        for name in wanted:
            provider = self.providers[name]
            if not provider.available:
                statuses.append(
                    {
                        "name": name,
                        "status": "skipped",
                        "count": 0,
                        "message": "API key not configured",
                    }
                )
                continue
            futures[name] = self._pool.submit(provider.search, query)
        # A bare DOI or arXiv id is resolved exactly, so the paper itself comes first.
        pinned = self._identifier_match(query.text)
        records: list[DiscoveredPaper] = [pinned] if pinned else []
        for name, future in futures.items():
            try:
                found = future.result()
            except (UpstreamError, httpx.HTTPError, ValueError, LookupError, TypeError) as exc:
                message = (
                    exc.message
                    if isinstance(exc, UpstreamError)
                    else "endpoint not found (HTTP 404)"
                    if type(exc) is LookupError
                    else type(exc).__name__
                )
                logger.warning("discovery provider %s failed: %s", name, message)
                statuses.append({"name": name, "status": "error", "count": 0, "message": message})
                continue
            statuses.append({"name": name, "status": "ok", "count": len(found), "message": None})
            records.extend(p for p in found if p.title)
        merged = [p for p in deduplicate(records) if self._passes(p, query)]
        ranked = self._rank(query, merged)
        if pinned:
            keys = {f"{k}:{v.lower()}" for k, v in pinned.ids.items()}
            exact = [p for p in ranked if keys & {f"{k}:{v.lower()}" for k, v in p.ids.items()}]
            ranked = exact + [p for p in ranked if p not in exact]
            for paper in exact:
                paper.explanation = "Exact identifier match"

        self._mark_library(user_id, ranked)
        if record:
            self._record_history(user_id, query, len(ranked))
        return {
            "results": [p.as_dict() for p in ranked],
            "sources": statuses,
            "total": len(ranked),
            "raw_count": len(records),
            "page": query.page,
            "page_size": query.page_size,
        }

    def _identifier_match(self, text: str) -> DiscoveredPaper | None:
        """Resolve the query when it is nothing but a DOI or an arXiv identifier."""
        raw = text.strip()
        if not raw or " " in raw:
            return None
        lowered = raw.lower()
        doi_like = lowered.startswith(("10.", "doi:", "https://doi.org/"))
        doi = normalize_doi(raw) if doi_like else None
        arxiv = None if doi else normalize_arxiv(raw)
        if arxiv and not (lowered.startswith(("arxiv:", "http")) or _BARE_ARXIV.match(raw)):
            arxiv = None
        # arXiv registers a DOI for every paper, which more providers can resolve than the bare id.
        if doi:
            ids = {"doi": doi}
        elif arxiv:
            ids = {"arxiv": arxiv, "doi": f"10.48550/arxiv.{arxiv}"}
        else:
            return None
        try:
            return self.lookup(ids)
        except (UpstreamError, httpx.HTTPError, ValueError, LookupError, TypeError) as exc:
            logger.warning("identifier lookup failed: %s", exc)
            return None

    @staticmethod
    def _passes(paper: DiscoveredPaper, query: DiscoveryQuery) -> bool:
        """Applied after merging so every provider's results obey the same filters."""
        if query.year_from and (paper.year is None or paper.year < query.year_from):
            return False
        if query.year_to and (paper.year is None or paper.year > query.year_to):
            return False
        if query.open_access and paper.open_access is not True:
            return False
        if query.min_citations and (paper.citation_count or 0) < query.min_citations:
            return False
        if query.venue and paper.venue and query.venue.lower() not in paper.venue.lower():
            return False
        if query.publication_type:
            kinds = f"{paper.publication_type or ''} {paper.venue_type or ''}".lower()
            wanted = _TYPE_WORDS.get(query.publication_type, (query.publication_type,))
            if kinds.strip() and not any(w in kinds for w in wanted):
                return False
        if query.must_mention:
            haystack = f"{paper.title} {paper.abstract or ''}".lower()
            if not all(term.lower() in haystack for term in query.must_mention):
                return False
        return True

    def _rank(self, query: DiscoveryQuery, papers: list[DiscoveredPaper]) -> list[DiscoveredPaper]:
        if not papers:
            return []
        fused = [sum(1.0 / (_RRF_K + r + 1) for r in p.provider_ranks.values()) for p in papers]
        top = max(fused) or 1.0
        similarity = [0.0] * len(papers)
        if query.text.strip() and query.mode != "doi":
            try:
                vectors = self._embedder.embed([query.text] + [_paper_text(p) for p in papers])
                similarity = [_cosine(vectors[0], v) for v in vectors[1:]]
            except (RuntimeError, ValueError, OSError):
                logger.warning("embedding unavailable; ranking by provider order only")
        for paper, f, s in zip(papers, fused, similarity, strict=True):
            paper.relevance = round(0.6 * max(s, 0.0) + 0.4 * (f / top), 4)
            sources = len(paper.providers)
            paper.explanation = (
                f"Semantic similarity {max(s, 0.0):.2f}; returned by {sources} "
                f"source{'s' if sources != 1 else ''}"
            )
        if query.sort == "citations":
            return sorted(papers, key=lambda p: p.citation_count or -1, reverse=True)
        if query.sort == "date":
            return sorted(
                papers, key=lambda p: p.publication_date or str(p.year or ""), reverse=True
            )
        return sorted(papers, key=lambda p: p.relevance or 0.0, reverse=True)

    def _mark_library(self, user_id: uuid.UUID, papers: list[DiscoveredPaper]) -> None:
        if not papers:
            return
        with self._sessions() as session:
            rows = session.execute(
                select(Paper.id, Paper.doi, Paper.arxiv_id, Paper.external_ids).where(
                    Paper.id.in_(accessible_paper_ids_query(user_id))
                )
            ).all()
        index: dict[str, str] = {}
        for pid, doi, arxiv_id, external in rows:
            if doi:
                index[f"doi:{doi.lower()}"] = str(pid)
            if arxiv_id:
                index[f"arxiv:{arxiv_id.lower()}"] = str(pid)
            for key, value in (external or {}).items():
                index[f"{key}:{str(value).lower()}"] = str(pid)
        for paper in papers:
            for key, value in paper.ids.items():
                hit = index.get(f"{key}:{value.lower()}")
                if hit:
                    paper.in_library = hit
                    break

    def _record_history(self, user_id: uuid.UUID, query: DiscoveryQuery, count: int) -> None:
        with self._sessions() as session:
            session.add(
                SearchHistory(
                    user_id=user_id,
                    query=query.text[:500],
                    filters=query_filters(query),
                    result_count=count,
                )
            )
            session.commit()

    def suggestions(self, text: str) -> list[str]:
        openalex = self._provider("openalex")
        if openalex is None or len(text.strip()) < 3:
            return []
        try:
            return list(openalex.autocomplete(text))
        except (UpstreamError, httpx.HTTPError, ValueError, KeyError):
            return []

    # ---- lookup / enrichment / import -----------------------------------------------------------

    def lookup(self, ids: dict[str, str]) -> DiscoveredPaper | None:
        """Re-resolve a work by identifier across providers and merge what they report."""
        clean = {k: v for k, v in ids.items() if v}
        if not clean:
            raise InvalidInputError("Give at least one identifier (doi, arxiv, pmid, s2, openalex)")
        found: list[DiscoveredPaper] = []
        errors = []
        for name in _LOOKUP_ORDER:
            provider = self._provider(name)
            if provider is None or not hasattr(provider, "lookup"):
                continue
            try:
                paper = provider.lookup(clean)
            except (UpstreamError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                errors.append(name)
                logger.warning("lookup via %s failed: %s", name, type(exc).__name__)
                continue
            if paper is not None and paper.title:
                found.append(paper)
                clean = {**paper.ids, **clean}
        if not found and errors:
            raise UpstreamError(f"Metadata sources unavailable: {', '.join(errors)}")
        if not found:
            return None
        # Records that do not agree on identity are not merged; the first resolver wins.
        return deduplicate(found)[0]

    def import_paper(self, user_id: uuid.UUID, ids: dict[str, str]) -> dict[str, Any]:
        """Add a discovered work to the user's library. Metadata is resolved on the server from
        the identifiers (never trusted from the client). arXiv works go through the full-text
        ingestion pipeline; others become metadata-only papers that a PDF can later be attached to.
        """
        arxiv = normalize_arxiv(ids.get("arxiv"))
        if arxiv:
            job, created = self._ingestion.request_arxiv_import(arxiv, user_id)
            return {
                "kind": "ingestion_job",
                "job_id": str(job.id),
                "created": created,
                "paper_id": str(job.paper_id) if job.paper_id else None,
            }
        resolved = self.lookup(ids)
        if resolved is None:
            raise NotFoundError("No metadata source recognised that identifier")
        resolved_arxiv = resolved.ids.get("arxiv")
        if resolved_arxiv:
            job, created = self._ingestion.request_arxiv_import(resolved_arxiv, user_id)
            return {
                "kind": "ingestion_job",
                "job_id": str(job.id),
                "created": created,
                "paper_id": str(job.paper_id) if job.paper_id else None,
            }
        with self._sessions() as session:
            paper = self._match_existing(session, resolved)
            created = paper is None
            if paper is None:
                paper = Paper(
                    source=PaperSource.METADATA.value, title=resolved.title, created_by=user_id
                )
                session.add(paper)
            self._fill(paper, resolved)
            session.flush()
            if session.get(LibraryItem, (user_id, paper.id)) is None:
                session.add(LibraryItem(user_id=user_id, paper_id=paper.id))
            session.commit()
            return {"kind": "paper", "paper_id": str(paper.id), "created": created}

    def enrich(self, user_id: uuid.UUID, paper_id: uuid.UUID) -> dict[str, Any]:
        """Fill missing metadata of a library paper from external sources (never overwrites)."""
        self._access.require_papers(user_id, [paper_id])
        with self._sessions() as session:
            paper = session.get(Paper, paper_id)
            if paper is None:
                raise NotFoundError("Paper not found")
            ids = {**(paper.external_ids or {})}
            if paper.doi:
                ids["doi"] = paper.doi
            if paper.arxiv_id:
                ids["arxiv"] = paper.arxiv_id
            if not ids:
                raise InvalidInputError("This paper has no identifier to look up")
        resolved = self.lookup(ids)
        if resolved is None:
            return {"paper_id": str(paper_id), "updated": []}
        with self._sessions() as session:
            paper = session.get(Paper, paper_id)
            if paper is None:
                raise NotFoundError("Paper not found")
            if resolved.ids.get("doi") and not paper.doi:
                clash = session.scalar(
                    select(Paper.id).where(
                        func.lower(Paper.doi) == resolved.ids["doi"].lower(), Paper.id != paper_id
                    )
                )
                if clash is not None:
                    resolved.ids.pop("doi")
            updated = self._fill(paper, resolved)
            session.commit()
        return {"paper_id": str(paper_id), "updated": updated}

    @staticmethod
    def _match_existing(session: Session, paper: DiscoveredPaper) -> Paper | None:
        doi = paper.ids.get("doi")
        if doi:
            hit = session.scalar(select(Paper).where(func.lower(Paper.doi) == doi.lower()))
            if hit is not None:
                return hit
        for key, value in paper.ids.items():
            if key in ("doi", "arxiv"):
                continue
            hit = session.scalar(select(Paper).where(Paper.external_ids[key].astext == value))
            if hit is not None:
                return hit
        if paper.year:
            target = normalize_title(paper.title)
            words = [w for w in target.split() if len(w) > 4][:2]
            if not words or len(target) < 12:
                return None
            conditions = [Paper.title.ilike(f"%{w}%") for w in words]
            candidates = session.scalars(
                select(Paper)
                .where(
                    *conditions,
                    or_(Paper.year.between(paper.year - 1, paper.year + 1), Paper.year.is_(None)),
                )
                .limit(50)
            )
            for candidate in candidates:
                if normalize_title(candidate.title) == target:
                    return candidate
        return None

    @staticmethod
    def _fill(paper: Paper, found: DiscoveredPaper) -> list[str]:
        """Copy reported values into empty fields only; returns the fields changed."""
        changed = []

        def put(attr: str, value: Any) -> None:
            if value in (None, "", [], {}):
                return
            if getattr(paper, attr) in (None, "", [], {}):
                setattr(paper, attr, value)
                changed.append(attr)

        put("authors", list(found.authors))
        put("abstract", found.abstract)
        put("doi", found.ids.get("doi"))
        put("venue", found.venue)
        put("publication_type", found.publication_type)
        put("year", found.year)
        put(
            "published_at",
            _parse_date(found.publication_date)
            or (datetime(found.year, 1, 1, tzinfo=UTC) if found.year else None),
        )
        put("volume", (found.volume or "")[:32] or None)
        put("issue", (found.issue or "")[:32] or None)
        put("pages", (found.pages or "")[:32] or None)
        put("publisher", found.publisher)
        put("url", found.url)
        put("open_access", found.open_access)
        put("keywords", list(found.keywords))
        put("categories", list(found.fields[:6]))
        external = dict(paper.external_ids or {})
        additions = {
            k: v
            for k, v in found.ids.items()
            if k not in ("doi", "arxiv") and v and k not in external
        }
        if additions:
            paper.external_ids = {**external, **additions}
            changed.append("external_ids")
        if found.citation_count is not None and paper.citation_count != found.citation_count:
            paper.citation_count = found.citation_count
            changed.append("citation_count")
        provenance = sorted(set(paper.provenance or []) | set(found.providers))
        if provenance != sorted(paper.provenance or []):
            paper.provenance = provenance
        return changed

    # ---- citation exploration -------------------------------------------------------------------

    def _ids_for(
        self, user_id: uuid.UUID, paper_id: uuid.UUID | None, ids: dict[str, str]
    ) -> tuple[dict[str, str], str | None]:
        if paper_id is None:
            return {k: v for k, v in ids.items() if v}, None
        self._access.require_papers(user_id, [paper_id])
        with self._sessions() as session:
            paper = session.get(Paper, paper_id)
            if paper is None:
                raise NotFoundError("Paper not found")
            found = {**(paper.external_ids or {})}
            if paper.doi:
                found["doi"] = paper.doi
            if paper.arxiv_id:
                found["arxiv"] = paper.arxiv_id
            seed_text = f"{paper.title}. {(paper.abstract or '')[:1500]}"
        return found, seed_text

    def explore(
        self,
        user_id: uuid.UUID,
        relation: str,
        paper_id: uuid.UUID | None = None,
        ids: dict[str, str] | None = None,
        author: str | None = None,
        limit: int = 20,
        since_year: int | None = None,
    ) -> dict[str, Any]:
        """``references`` / ``citations`` / ``related`` / ``author`` works of a seed paper."""
        if relation not in ("references", "citations", "related", "author", "recent_citations"):
            raise InvalidInputError("Unknown relation")
        limit = max(1, min(limit, 50))
        seed_text: str | None
        if relation == "author":
            if not author or not author.strip():
                raise InvalidInputError("Give an author name")
            results, source = self._author_works(author, limit)
            seed_text = author
        else:
            seed_ids, seed_text = self._ids_for(user_id, paper_id, ids or {})
            if not seed_ids:
                raise InvalidInputError("The seed paper has no external identifier")
            direction = "references" if relation == "references" else "citations"
            if relation == "related":
                results, source = self._related(seed_ids, limit)
            else:
                results, source = self._edges(
                    seed_ids, direction, limit * 2 if relation == "recent_citations" else limit
                )
            if relation == "recent_citations":
                floor = since_year or (datetime.now(UTC).year - 2)
                results = [p for p in results if p.year and p.year >= floor][:limit]
        results = deduplicate(results)
        for paper in results:
            paper.relation = relation
        if seed_text:
            self._score_against(seed_text, results)
            results.sort(key=lambda p: p.relevance or 0.0, reverse=True)
        self._mark_library(user_id, results)
        return {
            "relation": relation,
            "source": source,
            "results": [p.as_dict() for p in results],
            "total": len(results),
        }

    def _score_against(self, text: str, papers: list[DiscoveredPaper]) -> None:
        if not papers:
            return
        try:
            vectors = self._embedder.embed([text] + [_paper_text(p) for p in papers])
        except (RuntimeError, ValueError, OSError):
            return
        for paper, vector in zip(papers, vectors[1:], strict=True):
            score = max(_cosine(vectors[0], vector), 0.0)
            paper.relevance = round(score, 4)
            paper.explanation = f"Semantic similarity to the seed {score:.2f}"

    def _try(
        self, attempts: list[tuple[str, Callable[[], list[DiscoveredPaper]]]]
    ) -> tuple[list[DiscoveredPaper], str]:
        errors = []
        for name, call in attempts:
            try:
                return call(), name
            except (UpstreamError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                logger.warning("%s failed: %s", name, type(exc).__name__)
                errors.append(name)
        if errors:
            raise UpstreamError(f"Citation sources unavailable: {', '.join(errors)}")
        raise UpstreamError("No citation source is enabled")

    def _edges(
        self, ids: dict[str, str], direction: str, limit: int
    ) -> tuple[list[DiscoveredPaper], str]:
        attempts: list[tuple[str, Callable[[], list[DiscoveredPaper]]]] = []
        s2 = self._provider("semantic_scholar")
        if s2 is not None:
            attempts.append(("semantic_scholar", lambda: s2.edges(ids, direction, limit)))
        openalex = self._provider("openalex")
        if openalex is not None:

            def via_openalex() -> list[DiscoveredPaper]:
                oa_id: str | None = ids.get("openalex")
                if not oa_id:
                    seed = openalex.lookup(ids)
                    oa_id = seed.ids.get("openalex") if seed else None
                if not oa_id:
                    return []
                relation = "cites" if direction == "citations" else "cited_by"
                return list(openalex.related(oa_id, relation, limit))

            attempts.append(("openalex", via_openalex))
        epmc = self._provider("europepmc")
        if epmc is not None and ids.get("pmid"):
            attempts.append(("europepmc", lambda: epmc.edges(ids["pmid"], direction, limit)))
        return self._try(attempts)

    def _related(self, ids: dict[str, str], limit: int) -> tuple[list[DiscoveredPaper], str]:
        attempts: list[tuple[str, Callable[[], list[DiscoveredPaper]]]] = []
        s2 = self._provider("semantic_scholar")
        if s2 is not None:
            attempts.append(("semantic_scholar", lambda: s2.recommendations(ids, limit)))
        openalex = self._provider("openalex")
        if openalex is not None:

            def via_openalex() -> list[DiscoveredPaper]:
                oa_id: str | None = ids.get("openalex")
                if not oa_id:
                    seed = openalex.lookup(ids)
                    oa_id = seed.ids.get("openalex") if seed else None
                return list(openalex.related_works(oa_id, limit)) if oa_id else []

            attempts.append(("openalex", via_openalex))
        return self._try(attempts)

    def _author_works(self, author: str, limit: int) -> tuple[list[DiscoveredPaper], str]:
        attempts: list[tuple[str, Callable[[], list[DiscoveredPaper]]]] = []
        openalex = self._provider("openalex")
        if openalex is not None:
            attempts.append(("openalex", lambda: openalex.author_works(author, limit)))
        s2 = self._provider("semantic_scholar")
        if s2 is not None:
            attempts.append(("semantic_scholar", lambda: s2.author_works(author, limit)))
        return self._try(attempts)

    # ---- recommendations ------------------------------------------------------------------------

    def recommendations(self, user_id: uuid.UUID, limit: int = 20) -> dict[str, Any]:
        """Candidates come from the user's interests (provider search) and library (related works);
        each is ranked by embedding similarity to the user's library and interests and explained
        by the closest item. Dismissed and already-held works are excluded."""
        with self._sessions() as session:
            interests = list(
                session.scalars(
                    select(ResearchInterest)
                    .where(ResearchInterest.user_id == user_id)
                    .order_by(ResearchInterest.weight.desc())
                    .limit(5)
                )
            )
            library = session.execute(
                select(
                    Paper.id,
                    Paper.title,
                    Paper.abstract,
                    Paper.doi,
                    Paper.arxiv_id,
                    Paper.external_ids,
                )
                .join(LibraryItem, LibraryItem.paper_id == Paper.id)
                .where(LibraryItem.user_id == user_id)
                .order_by(LibraryItem.starred.desc(), LibraryItem.added_at.desc())
                .limit(25)
            ).all()
            dismissed = set(
                session.scalars(
                    select(RecommendationFeedback.paper_key).where(
                        RecommendationFeedback.user_id == user_id,
                        RecommendationFeedback.action.in_(("dismissed", "irrelevant")),
                    )
                )
            )
            interest_rows = [(i.label, i.weight) for i in interests]
        if not interest_rows and not library:
            return {
                "results": [],
                "sources": [],
                "basis": [],
                "message": "Add research interests or papers to your library to get "
                "recommendations.",
            }
        statuses: list[dict[str, Any]] = []
        candidates: list[DiscoveredPaper] = []
        futures: list[tuple[str, Future[Any]]] = []
        for label, _weight in interest_rows[:3]:
            query = DiscoveryQuery(text=label, page_size=10, year_from=datetime.now(UTC).year - 4)
            futures.append(
                (f"interest:{label}", self._pool.submit(self.search, user_id, query, None, False))
            )
        for row in library[:3]:
            ids = {**(row.external_ids or {})}
            if row.doi:
                ids["doi"] = row.doi
            if row.arxiv_id:
                ids["arxiv"] = row.arxiv_id
            if ids:
                futures.append(
                    (f"related:{row.title[:60]}", self._pool.submit(self._related, ids, 10))
                )
        for label, future in futures:
            try:
                value = future.result()
            except (UpstreamError, InvalidInputError, httpx.HTTPError, LookupError) as exc:
                statuses.append(
                    {
                        "name": label,
                        "status": "error",
                        "message": getattr(exc, "message", type(exc).__name__),
                    }
                )
                continue
            if isinstance(value, dict):
                candidates.extend(DiscoveredPaper(**_from_dict(r)) for r in value["results"])
            else:
                candidates.extend(value[0])
            statuses.append({"name": label, "status": "ok", "message": None})
        candidates = [c for c in deduplicate(candidates) if c.key not in dismissed]
        self._mark_library(user_id, candidates)
        candidates = [c for c in candidates if not c.in_library]
        basis = [(f"interest “{label}”", label) for label, _ in interest_rows] + [
            (f"“{row.title}” in your library", f"{row.title}. {(row.abstract or '')[:800]}")
            for row in library
        ]
        if candidates and basis:
            try:
                vectors = self._embedder.embed(
                    [text for _, text in basis] + [_paper_text(c) for c in candidates]
                )
            except (RuntimeError, ValueError, OSError):
                vectors = []
            if vectors:
                anchors, others = vectors[: len(basis)], vectors[len(basis) :]
                for candidate, vector in zip(candidates, others, strict=True):
                    scores = [_cosine(a, vector) for a in anchors]
                    best = max(range(len(scores)), key=scores.__getitem__)
                    candidate.relevance = round(max(scores[best], 0.0), 4)
                    candidate.explanation = (
                        f"Similar to {basis[best][0]} (similarity {scores[best]:.2f})"
                    )
        candidates.sort(key=lambda c: c.relevance or 0.0, reverse=True)
        return {
            "results": [c.as_dict() for c in candidates[:limit]],
            "sources": statuses,
            "basis": [label for label, _ in basis[:10]],
            "message": None,
        }

    def feedback(self, user_id: uuid.UUID, paper: dict[str, Any], action: str) -> None:
        if action not in FEEDBACK_ACTIONS:
            raise InvalidInputError(f"action must be one of {', '.join(FEEDBACK_ACTIONS)}")
        key = str(paper.get("key") or "")
        title = str(paper.get("title") or "")
        if not key or not title:
            raise InvalidInputError("paper needs key and title")
        with self._sessions() as session:
            session.execute(
                delete(RecommendationFeedback).where(
                    RecommendationFeedback.user_id == user_id,
                    RecommendationFeedback.paper_key == key[:300],
                )
            )
            session.add(
                RecommendationFeedback(
                    user_id=user_id,
                    paper_key=key[:300],
                    action=action,
                    title=title[:2000],
                    paper={k: paper.get(k) for k in _FEEDBACK_KEYS},
                )
            )
            session.commit()

    def feedback_list(self, user_id: uuid.UUID, action: str | None = None) -> list[dict[str, Any]]:
        with self._sessions() as session:
            stmt = select(RecommendationFeedback).where(RecommendationFeedback.user_id == user_id)
            if action:
                stmt = stmt.where(RecommendationFeedback.action == action)
            rows = session.scalars(
                stmt.order_by(RecommendationFeedback.created_at.desc()).limit(200)
            )
            return [
                {
                    "id": str(r.id),
                    "paper_key": r.paper_key,
                    "action": r.action,
                    "title": r.title,
                    "paper": r.paper,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    # ---- interests ------------------------------------------------------------------------------

    def interests(self, user_id: uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(ResearchInterest)
                .where(ResearchInterest.user_id == user_id)
                .order_by(ResearchInterest.created_at)
            )
            return [{"id": str(r.id), "label": r.label, "weight": r.weight} for r in rows]

    def add_interest(self, user_id: uuid.UUID, label: str, weight: float = 1.0) -> dict[str, Any]:
        label = " ".join(label.split())
        if not 2 <= len(label) <= 200:
            raise InvalidInputError("Interest must be 2-200 characters")
        with self._sessions() as session:
            exists = session.scalar(
                select(ResearchInterest).where(
                    ResearchInterest.user_id == user_id,
                    func.lower(ResearchInterest.label) == label.lower(),
                )
            )
            if exists is not None:
                raise ConflictError("You already have that interest")
            row = ResearchInterest(user_id=user_id, label=label, weight=max(0.1, min(weight, 5.0)))
            session.add(row)
            session.commit()
            return {"id": str(row.id), "label": row.label, "weight": row.weight}

    def remove_interest(self, user_id: uuid.UUID, interest_id: uuid.UUID) -> None:
        with self._sessions() as session:
            result = session.execute(
                delete(ResearchInterest).where(
                    ResearchInterest.id == interest_id, ResearchInterest.user_id == user_id
                )
            )
            if not getattr(result, "rowcount", 0):
                raise NotFoundError("Interest not found")
            session.commit()

    # ---- saved searches and history -------------------------------------------------------------

    def save_search(self, user_id: uuid.UUID, name: str, query: DiscoveryQuery) -> dict[str, Any]:
        self.validate(query)
        name = name.strip()
        if not 1 <= len(name) <= 200:
            raise InvalidInputError("Name must be 1-200 characters")
        with self._sessions() as session:
            row = SavedSearch(
                user_id=user_id, name=name, query=query.text, filters=query_filters(query)
            )
            session.add(row)
            session.commit()
            return _saved(row)

    def saved_searches(self, user_id: uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(SavedSearch)
                .where(SavedSearch.user_id == user_id)
                .order_by(SavedSearch.created_at.desc())
            )
            return [_saved(r) for r in rows]

    def saved_search(self, user_id: uuid.UUID, saved_id: uuid.UUID) -> tuple[str, DiscoveryQuery]:
        with self._sessions() as session:
            row = session.get(SavedSearch, saved_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("Saved search not found")
            return row.name, query_from(row.query, row.filters)

    def delete_saved_search(self, user_id: uuid.UUID, saved_id: uuid.UUID) -> None:
        with self._sessions() as session:
            row = session.get(SavedSearch, saved_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("Saved search not found")
            session.delete(row)
            session.commit()

    def history(self, user_id: uuid.UUID, limit: int = 50) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(SearchHistory)
                .where(SearchHistory.user_id == user_id)
                .order_by(SearchHistory.created_at.desc())
                .limit(max(1, min(limit, 200)))
            )
            return [
                {
                    "id": str(r.id),
                    "query": r.query,
                    "filters": r.filters,
                    "result_count": r.result_count,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    def clear_history(self, user_id: uuid.UUID) -> int:
        with self._sessions() as session:
            result = session.execute(delete(SearchHistory).where(SearchHistory.user_id == user_id))
            session.commit()
            return int(getattr(result, "rowcount", 0) or 0)


_FILTER_KEYS = (
    "mode",
    "year_from",
    "year_to",
    "venue",
    "field",
    "publication_type",
    "open_access",
    "min_citations",
    "author",
    "must_mention",
    "sort",
    "page_size",
)


def query_filters(query: DiscoveryQuery) -> dict[str, object]:
    out: dict[str, object] = {}
    for key in _FILTER_KEYS:
        value = getattr(query, key)
        if value not in (None, "", (), False):
            out[key] = list(value) if isinstance(value, tuple) else value
    return out


def query_from(text: str, filters: dict[str, Any]) -> DiscoveryQuery:
    clean = {k: v for k, v in (filters or {}).items() if k in _FILTER_KEYS}
    if "must_mention" in clean:
        clean["must_mention"] = tuple(str(t) for t in clean["must_mention"])
    return replace(DiscoveryQuery(text=text), **clean)


def _saved(row: SavedSearch) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "query": row.query,
        "filters": row.filters,
        "created_at": row.created_at.isoformat(),
    }


_PAPER_FIELDS = set(DiscoveredPaper.__dataclass_fields__)


def _from_dict(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k in _PAPER_FIELDS}
