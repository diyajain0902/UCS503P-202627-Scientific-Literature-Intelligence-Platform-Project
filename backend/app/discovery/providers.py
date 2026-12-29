"""Source adapters for academic discovery. Each maps one provider's public API to
``DiscoveredPaper``; the frontend never talks to providers directly.

Only the user's search text or public identifiers are sent. Base URLs are fixed (no user-supplied
URLs are fetched), responses are size-bounded, and each provider's documented etiquette is followed:

* OpenAlex: free, no key; ``mailto`` joins the polite pool when ``SLIP_CONTACT_EMAIL`` is set.
* Semantic Scholar: free with shared rate limits; ``SLIP_SEMANTIC_SCHOLAR_API_KEY`` raises them.
* Crossref: free; ``mailto`` for the polite pool.
* PubMed (NCBI E-utilities): free; at most 3 requests/s without a key (10 with
  ``SLIP_NCBI_API_KEY``); ``tool`` and ``email`` identify the client.
* Europe PMC: free REST API.
* CORE: requires a free API key (``SLIP_CORE_API_KEY``); skipped when unset.
* arXiv: reuses the existing throttled client (3 s between requests).

Metadata (titles, abstracts, identifiers) is displayed and stored for the user's library; full
texts are only downloaded from arXiv (existing pipeline) or uploaded by the user.
"""

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol
from xml.etree.ElementTree import Element

import httpx
from defusedxml import ElementTree as SafeET

from app.core.errors import UpstreamError
from app.discovery.models import DiscoveredPaper, DiscoveryQuery, normalize_arxiv, normalize_doi

logger = logging.getLogger(__name__)

USER_AGENT = "SLIP/0.2 (scientific literature research tool)"
_MAX_BYTES = 5 * 1024 * 1024
_SAFE_TERM = re.compile(r"[\w.\-']+", re.UNICODE)


def safe_terms(text: str, limit: int = 20) -> list[str]:
    """Word-like tokens only: user input cannot inject provider query syntax."""
    return _SAFE_TERM.findall(text)[:limit]


def quoted(text: str) -> str:
    return '"' + " ".join(safe_terms(text)) + '"'


class Provider(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]: ...


class HttpProvider:
    name = "provider"
    base_url = ""
    min_interval = 0.0

    def __init__(
        self,
        timeout: float,
        contact_email: str | None = None,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._contact = contact_email
        self._api_key = api_key
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=5.0),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            transport=transport,
            follow_redirects=False,
        )
        self._lock = threading.Lock()
        self._last = 0.0

    @property
    def available(self) -> bool:
        return True

    def _throttle(self) -> None:
        if not self.min_interval:
            return
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def _get_raw(
        self, path: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        self._throttle()
        try:
            response = self._client.get(path, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            raise UpstreamError(f"{self.name} did not respond in time") from exc
        except httpx.TransportError as exc:
            raise UpstreamError(f"{self.name} is not reachable ({type(exc).__name__})") from exc
        if response.status_code == 429:
            raise UpstreamError(f"{self.name} rate limit reached; try again shortly")
        if response.status_code == 404:
            raise LookupError(path)
        if response.status_code >= 400:
            raise UpstreamError(f"{self.name} returned HTTP {response.status_code}")
        if len(response.content) > _MAX_BYTES:
            raise UpstreamError(f"{self.name} response was too large")
        return response

    def _get(
        self, path: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> Any:
        response = self._get_raw(path, params, headers)
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamError(f"{self.name} returned invalid JSON") from exc

    def close(self) -> None:
        self._client.close()


# ---- OpenAlex ----------------------------------------------------------------------------------

_OA_SELECT = (
    "id,doi,display_name,publication_year,publication_date,authorships,primary_location,type,"
    "cited_by_count,open_access,best_oa_location,ids,abstract_inverted_index,keywords,"
    "primary_topic,biblio,referenced_works_count"
)
_OA_TYPES = {
    "article": "article",
    "review": "review",
    "preprint": "preprint",
    "book": "book",
    "conference": "article",
}


def _inverted_to_text(index: dict[str, list[int]] | None) -> str | None:
    if not index:
        return None
    positions: list[tuple[int, str]] = [(p, w) for w, ps in index.items() for p in ps]
    return " ".join(w for _, w in sorted(positions)) or None


class OpenAlexProvider(HttpProvider):
    name = "openalex"
    base_url = "https://api.openalex.org"

    def _params(self, extra: dict[str, Any]) -> dict[str, Any]:
        params = {"select": _OA_SELECT, **extra}
        if self._contact:
            params["mailto"] = self._contact
        return params

    def _resolve_entity(self, kind: str, name: str) -> str | None:
        data = self._get(
            f"/{kind}",
            self._params({"search": " ".join(safe_terms(name)), "per-page": 1, "select": "id"}),
        )
        results = data.get("results") or []
        return str(results[0]["id"]).rsplit("/", 1)[-1] if results else None

    def _filters(self, query: DiscoveryQuery) -> list[str]:
        filters = []
        if query.year_from:
            filters.append(f"from_publication_date:{query.year_from}-01-01")
        if query.year_to:
            filters.append(f"to_publication_date:{query.year_to}-12-31")
        if query.open_access:
            filters.append("is_oa:true")
        if query.min_citations:
            filters.append(f"cited_by_count:>{query.min_citations - 1}")
        if query.publication_type in _OA_TYPES:
            filters.append(f"type:{_OA_TYPES[query.publication_type]}")
        author = query.author or (query.text if query.mode == "author" else None)
        if author:
            author_id = self._resolve_entity("authors", author)
            if author_id is None:
                raise LookupError("author")
            filters.append(f"authorships.author.id:{author_id}")
        if query.venue:
            source_id = self._resolve_entity("sources", query.venue)
            if source_id is None:
                raise LookupError("venue")
            filters.append(f"primary_location.source.id:{source_id}")
        if query.mode == "title":
            filters.append(f"title.search:{' '.join(safe_terms(query.text))}")
        return filters

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        if query.mode == "doi":
            found = self.lookup({"doi": query.text})
            return [found] if found else []
        try:
            filters = self._filters(query)
        except LookupError:
            return []
        params: dict[str, Any] = {"per-page": query.page_size, "page": query.page}
        text = " ".join(safe_terms(query.text, 30))
        if query.field:
            text = f"{text} {' '.join(safe_terms(query.field))}"
        if query.mode in ("all", "keywords") and text.strip():
            params["search"] = text
        if filters:
            params["filter"] = ",".join(filters)
        if query.sort == "citations":
            params["sort"] = "cited_by_count:desc"
        elif query.sort == "date":
            params["sort"] = "publication_date:desc"
        data = self._get("/works", self._params(params))
        return [self._paper(w, i) for i, w in enumerate(data.get("results") or [])]

    def lookup(self, ids: dict[str, str]) -> DiscoveredPaper | None:
        key = None
        if ids.get("openalex"):
            key = ids["openalex"]
        elif ids.get("doi"):
            key = f"doi:{normalize_doi(ids['doi'])}"
        elif ids.get("pmid"):
            key = f"pmid:{ids['pmid']}"
        elif ids.get("arxiv"):
            key = f"doi:10.48550/arxiv.{normalize_arxiv(ids['arxiv'])}"
        if not key:
            return None
        try:
            return self._paper(self._get(f"/works/{key}", self._params({})), 0)
        except LookupError:
            return None

    def related(self, openalex_id: str, relation: str, limit: int) -> list[DiscoveredPaper]:
        """``cites`` (works citing it), ``cited_by`` (its references) via OpenAlex filters."""
        params = {
            "filter": f"{relation}:{openalex_id}",
            "per-page": limit,
            "sort": "cited_by_count:desc",
        }
        data = self._get("/works", self._params(params))
        return [self._paper(w, i) for i, w in enumerate(data.get("results") or [])]

    def related_works(self, openalex_id: str, limit: int) -> list[DiscoveredPaper]:
        work = self._get(f"/works/{openalex_id}", {"select": "related_works"})
        ids = [str(u).rsplit("/", 1)[-1] for u in (work.get("related_works") or [])[:limit]]
        if not ids:
            return []
        data = self._get(
            "/works", self._params({"filter": f"openalex:{'|'.join(ids)}", "per-page": limit})
        )
        return [self._paper(w, i) for i, w in enumerate(data.get("results") or [])]

    def author_works(self, author_name: str, limit: int) -> list[DiscoveredPaper]:
        author_id = self._resolve_entity("authors", author_name)
        if author_id is None:
            return []
        data = self._get(
            "/works",
            self._params(
                {
                    "filter": f"authorships.author.id:{author_id}",
                    "per-page": limit,
                    "sort": "publication_date:desc",
                }
            ),
        )
        return [self._paper(w, i) for i, w in enumerate(data.get("results") or [])]

    def counts_by_year(self, text: str) -> list[tuple[int, int]]:
        params: dict[str, Any] = {
            "search": " ".join(safe_terms(text, 30)),
            "group_by": "publication_year",
        }
        if self._contact:
            params["mailto"] = self._contact
        data = self._get("/works", params)
        out = []
        for group in data.get("group_by") or []:
            try:
                out.append((int(group["key"]), int(group["count"])))
            except (KeyError, ValueError, TypeError):
                continue
        return sorted(out)

    def count(self, text: str) -> int:
        """Number of works whose indexed text matches the query (OpenAlex ``meta.count``)."""
        params: dict[str, Any] = {
            "search": " ".join(safe_terms(text, 30)),
            "per-page": 1,
            "select": "id",
        }
        if self._contact:
            params["mailto"] = self._contact
        data = self._get("/works", params)
        return int((data.get("meta") or {}).get("count") or 0)

    def autocomplete(self, text: str) -> list[str]:
        data = self._get("/autocomplete/works", {"q": " ".join(safe_terms(text, 12))})
        return [
            str(r.get("display_name")) for r in (data.get("results") or []) if r.get("display_name")
        ][:8]

    def _paper(self, work: dict[str, Any], rank: int) -> DiscoveredPaper:
        location = work.get("primary_location") or {}
        source = location.get("source") or {}
        best = work.get("best_oa_location") or {}
        biblio = work.get("biblio") or {}
        ids = work.get("ids") or {}
        oa = work.get("open_access") or {}
        authorships = work.get("authorships") or []
        landing = str(location.get("landing_page_url") or "")
        openalex_id = str(work.get("id") or "").rsplit("/", 1)[-1]
        topic = work.get("primary_topic") or {}
        fields = [
            str(topic[k]["display_name"])
            for k in ("field", "subfield")
            if isinstance(topic.get(k), dict) and topic[k].get("display_name")
        ]
        if topic.get("display_name"):
            fields.append(str(topic["display_name"]))
        pages = None
        if biblio.get("first_page"):
            pages = str(biblio["first_page"])
            if biblio.get("last_page"):
                pages += f"-{biblio['last_page']}"
        source_type = source.get("type")
        count = work.get("cited_by_count")
        return DiscoveredPaper(
            title=str(work.get("display_name") or ""),
            authors=[str((a.get("author") or {}).get("display_name") or "") for a in authorships],
            year=work.get("publication_year"),
            publication_date=work.get("publication_date"),
            venue=source.get("display_name"),
            venue_type={
                "journal": "journal",
                "conference": "conference",
                "repository": "repository",
            }.get(str(source_type)),
            publication_type=work.get("type"),
            abstract=_inverted_to_text(work.get("abstract_inverted_index")),
            citation_count=count,
            citation_counts={self.name: int(count)} if isinstance(count, int) else {},
            reference_count=work.get("referenced_works_count"),
            url=landing
            or (f"https://doi.org/{normalize_doi(work.get('doi'))}" if work.get("doi") else None),
            pdf_url=best.get("pdf_url"),
            open_access=oa.get("is_oa"),
            fields=fields,
            keywords=[
                str(k.get("display_name"))
                for k in (work.get("keywords") or [])
                if k.get("display_name")
            ][:10],
            institutions=sorted(
                {
                    str(i.get("display_name"))
                    for a in authorships
                    for i in (a.get("institutions") or [])
                    if i.get("display_name")
                }
            ),
            volume=biblio.get("volume"),
            issue=biblio.get("issue"),
            pages=pages,
            ids={
                "openalex": openalex_id,
                "doi": work.get("doi") or "",
                "pmid": str(ids.get("pmid") or "").rsplit("/", 1)[-1],
                "pmcid": str(ids.get("pmcid") or "").rsplit("/", 1)[-1],
                "arxiv": landing if "arxiv.org/abs/" in landing else "",
            },
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- Semantic Scholar --------------------------------------------------------------------------

_S2_FIELDS = (
    "title,abstract,year,publicationDate,authors,venue,publicationVenue,externalIds,citationCount,"
    "referenceCount,isOpenAccess,openAccessPdf,url,publicationTypes,fieldsOfStudy,journal"
)


class SemanticScholarProvider(HttpProvider):
    name = "semantic_scholar"
    base_url = "https://api.semanticscholar.org"
    min_interval = 1.0

    def _headers(self) -> dict[str, str] | None:
        return {"x-api-key": self._api_key} if self._api_key else None

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        if query.mode == "doi":
            found = self.lookup({"doi": query.text})
            return [found] if found else []
        if query.mode == "author":
            return self.author_works(query.text, query.page_size)
        text = " ".join(safe_terms(f"{query.text} {query.field or ''}", 30))
        if not text:
            return []
        params: dict[str, Any] = {
            "query": text,
            "fields": _S2_FIELDS,
            "limit": query.page_size,
            "offset": (query.page - 1) * query.page_size,
        }
        if query.year_from or query.year_to:
            params["year"] = f"{query.year_from or ''}-{query.year_to or ''}"
        if query.open_access:
            params["openAccessPdf"] = ""
        if query.min_citations:
            params["minCitationCount"] = query.min_citations
        if query.publication_type == "conference":
            params["publicationTypes"] = "Conference"
        elif query.publication_type == "review":
            params["publicationTypes"] = "Review"
        elif query.publication_type == "article":
            params["publicationTypes"] = "JournalArticle"
        if query.venue:
            params["venue"] = " ".join(safe_terms(query.venue))
        data = self._get("/graph/v1/paper/search", params, self._headers())
        return [self._paper(p, i) for i, p in enumerate(data.get("data") or [])]

    @staticmethod
    def _paper_ref(ids: dict[str, str]) -> str | None:
        if ids.get("s2"):
            return ids["s2"]
        if ids.get("doi"):
            return f"DOI:{normalize_doi(ids['doi'])}"
        if ids.get("arxiv"):
            return f"ARXIV:{normalize_arxiv(ids['arxiv'])}"
        if ids.get("pmid"):
            return f"PMID:{ids['pmid']}"
        return None

    def lookup(self, ids: dict[str, str]) -> DiscoveredPaper | None:
        ref = self._paper_ref(ids)
        if ref is None:
            return None
        try:
            data = self._get(f"/graph/v1/paper/{ref}", {"fields": _S2_FIELDS}, self._headers())
        except LookupError:
            return None
        return self._paper(data, 0)

    def edges(self, ids: dict[str, str], direction: str, limit: int) -> list[DiscoveredPaper]:
        """``citations`` (papers citing it) or ``references`` (papers it cites)."""
        ref = self._paper_ref(ids)
        if ref is None:
            return []
        key = "citingPaper" if direction == "citations" else "citedPaper"
        try:
            data = self._get(
                f"/graph/v1/paper/{ref}/{direction}",
                {"fields": _S2_FIELDS, "limit": limit},
                self._headers(),
            )
        except LookupError:
            return []
        return [
            self._paper(item[key], i)
            for i, item in enumerate(data.get("data") or [])
            if isinstance(item.get(key), dict) and item[key].get("title")
        ]

    def recommendations(self, ids: dict[str, str], limit: int) -> list[DiscoveredPaper]:
        ref = self._paper_ref(ids)
        if ref is None:
            return []
        try:
            data = self._get(
                f"/recommendations/v1/papers/forpaper/{ref}",
                {"fields": _S2_FIELDS, "limit": limit},
                self._headers(),
            )
        except LookupError:
            return []
        return [self._paper(p, i) for i, p in enumerate(data.get("recommendedPapers") or [])]

    def author_works(self, name: str, limit: int) -> list[DiscoveredPaper]:
        data = self._get(
            "/graph/v1/author/search",
            {"query": " ".join(safe_terms(name)), "limit": 1, "fields": "name"},
            self._headers(),
        )
        authors = data.get("data") or []
        if not authors:
            return []
        works = self._get(
            f"/graph/v1/author/{authors[0]['authorId']}/papers",
            {"fields": _S2_FIELDS, "limit": limit},
            self._headers(),
        )
        return [self._paper(p, i) for i, p in enumerate(works.get("data") or [])]

    def _paper(self, paper: dict[str, Any], rank: int) -> DiscoveredPaper:
        external = paper.get("externalIds") or {}
        pdf = paper.get("openAccessPdf") or {}
        journal = paper.get("journal") or {}
        venue_info = paper.get("publicationVenue") or {}
        types = paper.get("publicationTypes") or []
        count = paper.get("citationCount")
        venue_type = None
        if venue_info.get("type") in ("journal", "conference"):
            venue_type = venue_info["type"]
        return DiscoveredPaper(
            title=str(paper.get("title") or ""),
            authors=[str(a.get("name") or "") for a in paper.get("authors") or []],
            year=paper.get("year"),
            publication_date=paper.get("publicationDate"),
            venue=paper.get("venue") or journal.get("name") or None,
            venue_type=venue_type,
            publication_type=(types[0] if types else None),
            abstract=paper.get("abstract"),
            citation_count=count,
            citation_counts={self.name: int(count)} if isinstance(count, int) else {},
            reference_count=paper.get("referenceCount"),
            url=paper.get("url"),
            pdf_url=pdf.get("url") or None,
            open_access=paper.get("isOpenAccess"),
            fields=[str(f) for f in paper.get("fieldsOfStudy") or []],
            volume=journal.get("volume"),
            pages=(str(journal.get("pages")).strip() if journal.get("pages") else None),
            ids={
                "s2": str(paper.get("paperId") or ""),
                "doi": str(external.get("DOI") or ""),
                "arxiv": str(external.get("ArXiv") or ""),
                "pmid": str(external.get("PubMed") or ""),
                "pmcid": str(external.get("PubMedCentral") or ""),
            },
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- Crossref ----------------------------------------------------------------------------------

_CR_TYPES = {
    "article": "journal-article",
    "conference": "proceedings-article",
    "book": "book",
    "preprint": "posted-content",
}


class CrossrefProvider(HttpProvider):
    name = "crossref"
    base_url = "https://api.crossref.org"

    def _params(self, extra: dict[str, Any]) -> dict[str, Any]:
        return {**extra, **({"mailto": self._contact} if self._contact else {})}

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        if query.mode == "doi":
            found = self.lookup({"doi": query.text})
            return [found] if found else []
        params: dict[str, Any] = {
            "rows": query.page_size,
            "offset": (query.page - 1) * query.page_size,
        }
        text = " ".join(safe_terms(f"{query.text} {query.field or ''}", 30))
        if query.mode == "title":
            params["query.title"] = text
        elif query.mode == "author":
            params["query.author"] = text
        elif text:
            params["query.bibliographic"] = text
        if query.author and query.mode != "author":
            params["query.author"] = " ".join(safe_terms(query.author))
        if query.venue:
            params["query.container-title"] = " ".join(safe_terms(query.venue))
        filters = []
        if query.year_from:
            filters.append(f"from-pub-date:{query.year_from}")
        if query.year_to:
            filters.append(f"until-pub-date:{query.year_to}")
        if query.publication_type in _CR_TYPES:
            filters.append(f"type:{_CR_TYPES[query.publication_type]}")
        if filters:
            params["filter"] = ",".join(filters)
        if query.sort == "citations":
            params["sort"], params["order"] = "is-referenced-by-count", "desc"
        elif query.sort == "date":
            params["sort"], params["order"] = "published", "desc"
        data = self._get("/works", self._params(params))
        items = (data.get("message") or {}).get("items") or []
        return [self._paper(item, i) for i, item in enumerate(items)]

    def lookup(self, ids: dict[str, str]) -> DiscoveredPaper | None:
        doi = normalize_doi(ids.get("doi"))
        if not doi:
            return None
        try:
            data = self._get(f"/works/{doi}", self._params({}))
        except LookupError:
            return None
        return self._paper(data.get("message") or {}, 0)

    def _paper(self, item: dict[str, Any], rank: int) -> DiscoveredPaper:
        date_parts = (
            (item.get("issued") or item.get("published") or {}).get("date-parts") or [[None]]
        )[0]
        year = date_parts[0] if date_parts and isinstance(date_parts[0], int) else None
        date = (
            "-".join(
                f"{p:02d}" if i else str(p) for i, p in enumerate(date_parts) if isinstance(p, int)
            )
            if year
            else None
        )
        authors = []
        for a in item.get("author") or []:
            if a.get("family"):
                authors.append(f"{a.get('given', '')} {a['family']}".strip())
            elif a.get("name"):
                authors.append(str(a["name"]))
        pdf = next(
            (
                link.get("URL")
                for link in item.get("link") or []
                if link.get("content-type") == "application/pdf"
            ),
            None,
        )
        kind = item.get("type")
        count = item.get("is-referenced-by-count")
        return DiscoveredPaper(
            title=" ".join(item.get("title") or [""]),
            authors=authors,
            year=year,
            publication_date=date,
            venue=" ".join((item.get("container-title") or [])[:1]) or None,
            venue_type={"journal-article": "journal", "proceedings-article": "conference"}.get(
                str(kind)
            ),
            publication_type=kind,
            abstract=item.get("abstract"),
            citation_count=count,
            citation_counts={self.name: int(count)} if isinstance(count, int) else {},
            reference_count=item.get("references-count"),
            url=item.get("URL"),
            pdf_url=pdf,
            volume=item.get("volume"),
            issue=item.get("issue"),
            pages=item.get("page"),
            publisher=item.get("publisher"),
            keywords=[str(s) for s in item.get("subject") or []][:10],
            ids={"doi": str(item.get("DOI") or "")},
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- PubMed ------------------------------------------------------------------------------------


class PubMedProvider(HttpProvider):
    name = "pubmed"
    base_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    min_interval = 0.34

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self._api_key:
            self.min_interval = 0.11

    def _params(self, extra: dict[str, Any]) -> dict[str, Any]:
        params = {**extra, "tool": "slip"}
        if self._contact:
            params["email"] = self._contact
        if self._api_key:
            params["api_key"] = self._api_key
        return params

    def _term(self, query: DiscoveryQuery) -> str:
        terms = safe_terms(query.text, 30)
        field = {"title": "[ti]", "author": "[au]"}.get(query.mode, "")
        parts = [" ".join(f"{t}{field}" for t in terms)] if field else [" ".join(terms)]
        if query.mode == "doi":
            doi = normalize_doi(query.text)
            parts = [f'"{doi}"[aid]'] if doi else []
        if query.author and query.mode != "author":
            parts.append(" ".join(f"{t}[au]" for t in safe_terms(query.author)))
        if query.venue:
            parts.append(f"{quoted(query.venue)}[ta]")
        if query.year_from or query.year_to:
            parts.append(f"{query.year_from or 1800}:{query.year_to or 3000}[dp]")
        if query.publication_type == "review":
            parts.append("review[pt]")
        if query.open_access:
            parts.append("free full text[sb]")
        return " AND ".join(p for p in parts if p)

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        term = self._term(query)
        if not term:
            return []
        params = {
            "db": "pubmed",
            "term": term,
            "retmode": "json",
            "retmax": query.page_size,
            "retstart": (query.page - 1) * query.page_size,
        }
        if query.sort == "date":
            params["sort"] = "pub_date"
        found = self._get("/esearch.fcgi", self._params(params))
        ids = ((found.get("esearchresult") or {}).get("idlist")) or []
        return self.fetch(ids)

    def fetch(self, pmids: list[str]) -> list[DiscoveredPaper]:
        if not pmids:
            return []
        response = self._get_raw(
            "/efetch.fcgi", self._params({"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"})
        )
        root = SafeET.fromstring(response.content)
        out = []
        for rank, article in enumerate(root.findall(".//PubmedArticle")):
            paper = self._paper(article, rank)
            if paper is not None:
                out.append(paper)
        return out

    def _paper(self, node: Element, rank: int) -> DiscoveredPaper | None:
        def text(path: str) -> str | None:
            found = node.find(path)
            if found is None:
                return None
            value = "".join(found.itertext()).strip()
            return value or None

        title = text(".//ArticleTitle")
        if not title:
            return None
        authors = []
        for author in node.findall(".//AuthorList/Author"):
            last, fore = author.findtext("LastName"), author.findtext("ForeName")
            if last:
                authors.append(f"{fore or ''} {last}".strip())
            elif author.findtext("CollectiveName"):
                authors.append(str(author.findtext("CollectiveName")))
        abstract = (
            " ".join(
                "".join(p.itertext()).strip() for p in node.findall(".//Abstract/AbstractText")
            )
            or None
        )
        year_text = text(".//JournalIssue/PubDate/Year") or text(".//ArticleDate/Year")
        ids = {"pmid": text(".//PMID") or ""}
        for article_id in node.findall(".//ArticleIdList/ArticleId"):
            kind = article_id.get("IdType")
            if kind in ("doi", "pmc") and article_id.text:
                ids["doi" if kind == "doi" else "pmcid"] = article_id.text.strip()
        types = [t.text for t in node.findall(".//PublicationTypeList/PublicationType") if t.text]
        return DiscoveredPaper(
            title=title.rstrip("."),
            authors=authors,
            year=int(year_text) if year_text and year_text.isdigit() else None,
            venue=text(".//Journal/Title"),
            venue_type="journal",
            publication_type=types[0] if types else None,
            abstract=abstract,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{ids['pmid']}/",
            volume=text(".//JournalIssue/Volume"),
            issue=text(".//JournalIssue/Issue"),
            pages=text(".//Pagination/MedlinePgn"),
            keywords=[k.text for k in node.findall(".//KeywordList/Keyword") if k.text][:10],
            fields=[m.text for m in node.findall(".//MeshHeading/DescriptorName") if m.text][:8],
            open_access=True if "pmcid" in ids else None,
            ids=ids,
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- Europe PMC --------------------------------------------------------------------------------


class EuropePMCProvider(HttpProvider):
    name = "europepmc"
    base_url = "https://www.ebi.ac.uk/europepmc/webservices/rest"

    def _query(self, query: DiscoveryQuery) -> str:
        if query.mode == "doi":
            doi = normalize_doi(query.text)
            return f'DOI:"{doi}"' if doi else ""
        terms = " ".join(safe_terms(query.text, 30))
        parts = []
        if query.mode == "title":
            parts.append(f'TITLE:"{terms}"')
        elif query.mode == "author":
            parts.append(f'AUTH:"{terms}"')
        elif terms:
            parts.append(terms)
        if query.author and query.mode != "author":
            parts.append(f'AUTH:"{" ".join(safe_terms(query.author))}"')
        if query.venue:
            parts.append(f'JOURNAL:"{" ".join(safe_terms(query.venue))}"')
        if query.year_from or query.year_to:
            parts.append(f"PUB_YEAR:[{query.year_from or 1800} TO {query.year_to or 3000}]")
        if query.open_access:
            parts.append("OPEN_ACCESS:y")
        if query.publication_type == "review":
            parts.append('PUB_TYPE:"review"')
        if query.publication_type == "preprint":
            parts.append("SRC:PPR")
        if query.min_citations:
            parts.append(f"CITED:[{query.min_citations} TO 10000000]")
        return " AND ".join(parts)

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        text = self._query(query)
        if not text:
            return []
        sort = {"citations": "CITED desc", "date": "P_PDATE_D desc"}.get(query.sort)
        params: dict[str, Any] = {
            "query": text,
            "format": "json",
            "resultType": "core",
            "pageSize": query.page_size,
            "page": query.page,
        }
        if sort:
            params["sort"] = sort
        data = self._get("/search", params)
        results = (data.get("resultList") or {}).get("result") or []
        return [self._paper(r, i) for i, r in enumerate(results)]

    def edges(self, pmid: str, direction: str, limit: int) -> list[DiscoveredPaper]:
        """``citations`` or ``references`` of a MEDLINE record."""
        data = self._get(f"/MED/{pmid}/{direction}", {"format": "json", "pageSize": limit})
        key = "citationList" if direction == "citations" else "referenceList"
        inner = "citation" if direction == "citations" else "reference"
        items = (data.get(key) or {}).get(inner) or []
        return [self._paper(r, i) for i, r in enumerate(items) if r.get("title")]

    def _paper(self, r: dict[str, Any], rank: int) -> DiscoveredPaper:
        journal = r.get("journalInfo") or {}
        authors = [
            str(a.get("fullName"))
            for a in ((r.get("authorList") or {}).get("author") or [])
            if a.get("fullName")
        ]
        if not authors and r.get("authorString"):
            authors = [a.strip() for a in str(r["authorString"]).rstrip(".").split(",")]
        pdf = None
        for item in (r.get("fullTextUrlList") or {}).get("fullTextUrl") or []:
            if item.get("documentStyle") == "pdf" and item.get("availabilityCode") in ("OA", "F"):
                pdf = item.get("url")
                break
        year = r.get("pubYear")
        count = r.get("citedByCount")
        source = r.get("source")
        return DiscoveredPaper(
            title=str(r.get("title") or "").rstrip("."),
            authors=authors,
            year=int(str(year)) if str(year or "").isdigit() else None,
            publication_date=r.get("firstPublicationDate"),
            venue=((journal.get("journal") or {}).get("title")) or r.get("journalTitle"),
            venue_type="repository" if source == "PPR" else ("journal" if journal else None),
            publication_type="preprint"
            if source == "PPR"
            else (((r.get("pubTypeList") or {}).get("pubType") or [None])[0]),
            abstract=r.get("abstractText"),
            citation_count=count,
            citation_counts={self.name: int(count)} if isinstance(count, int) else {},
            url=(
                f"https://europepmc.org/article/{source}/{r.get('id')}"
                if source and r.get("id")
                else None
            ),
            pdf_url=pdf,
            open_access=(r.get("isOpenAccess") == "Y") if r.get("isOpenAccess") else None,
            volume=journal.get("volume"),
            issue=journal.get("issue"),
            pages=r.get("pageInfo"),
            keywords=[str(k) for k in ((r.get("keywordList") or {}).get("keyword") or [])][:10],
            ids={
                "pmid": str(r.get("pmid") or ""),
                "pmcid": str(r.get("pmcid") or ""),
                "doi": str(r.get("doi") or ""),
            },
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- CORE --------------------------------------------------------------------------------------


class CoreProvider(HttpProvider):
    """CORE aggregates open-access repositories. Requires a (free) API key; the terms allow
    metadata search and links to repository copies."""

    name = "core"
    base_url = "https://api.core.ac.uk/v3"

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        if not self._api_key:
            return []
        terms = " ".join(safe_terms(query.text, 30))
        if query.mode == "doi":
            doi = normalize_doi(query.text)
            q = f'doi:"{doi}"' if doi else ""
        elif query.mode == "title":
            q = f'title:"{terms}"'
        elif query.mode == "author":
            q = f'authors:"{terms}"'
        else:
            q = terms
        if query.year_from:
            q += f" AND yearPublished>={query.year_from}"
        if query.year_to:
            q += f" AND yearPublished<={query.year_to}"
        if not q.strip():
            return []
        data = self._get(
            "/search/works",
            {"q": q, "limit": query.page_size, "offset": (query.page - 1) * query.page_size},
            {"Authorization": f"Bearer {self._api_key}"},
        )
        return [self._paper(r, i) for i, r in enumerate(data.get("results") or [])]

    def _paper(self, r: dict[str, Any], rank: int) -> DiscoveredPaper:
        journals = r.get("journals") or []
        return DiscoveredPaper(
            title=str(r.get("title") or ""),
            authors=[str(a.get("name")) for a in r.get("authors") or [] if a.get("name")],
            year=r.get("yearPublished"),
            venue=(journals[0].get("title") if journals else None),
            publication_type=r.get("documentType"),
            abstract=r.get("abstract"),
            citation_count=r.get("citationCount"),
            url=(f"https://core.ac.uk/works/{r.get('id')}" if r.get("id") else None),
            pdf_url=r.get("downloadUrl") or None,
            open_access=True,
            publisher=r.get("publisher"),
            ids={
                "core": str(r.get("id") or ""),
                "doi": str(r.get("doi") or ""),
                "arxiv": str(r.get("arxivId") or ""),
            },
            providers=[self.name],
            provider_ranks={self.name: rank},
        )


# ---- arXiv (existing client) -------------------------------------------------------------------


class ArxivProvider:
    name = "arxiv"
    available = True

    def __init__(self, search_fn: Callable[[str, int], list[Any]]) -> None:
        self._search = search_fn

    def search(self, query: DiscoveryQuery) -> list[DiscoveredPaper]:
        if query.mode in ("doi", "author") or query.page > 1:
            # The arXiv API search used here is title/keyword based and first-page only.
            return []
        text = " ".join(safe_terms(query.text, 20))
        if not text:
            return []
        out = []
        for rank, (meta, _stored) in enumerate(self._search(text, min(query.page_size, 25))):
            year = meta.published_at.year if meta.published_at else None
            out.append(
                DiscoveredPaper(
                    title=meta.title,
                    authors=list(meta.authors),
                    year=year,
                    publication_date=meta.published_at.date().isoformat()
                    if meta.published_at
                    else None,
                    venue="arXiv",
                    venue_type="repository",
                    publication_type="preprint",
                    abstract=meta.abstract,
                    url=f"https://arxiv.org/abs/{meta.arxiv_id}",
                    pdf_url=f"https://arxiv.org/pdf/{meta.arxiv_id}v{meta.version}",
                    open_access=True,
                    fields=list(meta.categories),
                    ids={"arxiv": meta.arxiv_id},
                    providers=[self.name],
                    provider_ranks={self.name: rank},
                )
            )
        return out

    def close(self) -> None:
        return None
