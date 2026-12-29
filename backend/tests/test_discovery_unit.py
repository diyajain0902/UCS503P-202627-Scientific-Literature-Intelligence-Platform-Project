"""Discovery: identifier normalisation, deduplication/merging and each adapter's parsing of a
(synthetic) provider response. No network: every provider runs on ``httpx.MockTransport``."""

import httpx
import pytest

from app.core.errors import UpstreamError
from app.discovery.models import (
    DiscoveredPaper,
    DiscoveryQuery,
    deduplicate,
    normalize_arxiv,
    normalize_doi,
    same_work,
)
from app.discovery.providers import (
    CoreProvider,
    CrossrefProvider,
    EuropePMCProvider,
    OpenAlexProvider,
    PubMedProvider,
    SemanticScholarProvider,
    safe_terms,
)
from tests.discovery_fixtures import DOI, default_router, json_response


def mock(handler: object = None) -> httpx.MockTransport:
    return httpx.MockTransport(handler or default_router())  # type: ignore[arg-type]


def test_identifier_normalisation() -> None:
    assert normalize_doi("https://doi.org/10.1000/ABC") == "10.1000/abc"
    assert normalize_doi("doi:10.5555/x.y ") == "10.5555/x.y"
    assert normalize_doi("not a doi") is None
    assert normalize_arxiv("arXiv:2301.01234v2") == "2301.01234"
    assert normalize_arxiv("https://arxiv.org/abs/hep-th/9901001") == "hep-th/9901001"
    paper = DiscoveredPaper(title="T", ids={"doi": "10.48550/arXiv.2301.01234"})
    assert paper.ids["arxiv"] == "2301.01234"


def test_dedup_by_shared_identifier_and_merge_priority() -> None:
    a = DiscoveredPaper(
        title="Some Paper",
        ids={"doi": DOI},
        venue=None,
        citation_count=3,
        citation_counts={"openalex": 3},
        providers=["openalex"],
        abstract="short",
    )
    b = DiscoveredPaper(
        title="Some paper",
        ids={"doi": DOI.upper(), "pmid": "1"},
        venue="Journal",
        citation_counts={"crossref": 5},
        providers=["crossref"],
        abstract="a much longer abstract text",
    )
    merged = deduplicate([a, b])
    assert len(merged) == 1
    work = merged[0]
    assert work.providers == ["crossref", "openalex"]
    assert work.venue == "Journal"
    assert work.ids == {"doi": DOI.lower(), "pmid": "1"}
    assert work.abstract == "a much longer abstract text"
    assert work.citation_count == 5
    assert work.citation_counts == {"openalex": 3, "crossref": 5}


def test_dedup_by_title_year_and_authors() -> None:
    a = DiscoveredPaper(
        title="Attention Is All You Need!",
        year=2017,
        authors=["Ashish Vaswani"],
        providers=["arxiv"],
    )
    b = DiscoveredPaper(
        title="Attention is all you need",
        year=2018,
        authors=["A. Vaswani"],
        providers=["semantic_scholar"],
    )
    c = DiscoveredPaper(
        title="Attention is all you need", year=2021, authors=["Someone Else"], providers=["core"]
    )
    assert same_work(a, b)
    assert not same_work(a, c)
    assert len(deduplicate([a, b, c])) == 2


def test_conflicting_identifiers_are_different_works() -> None:
    a = DiscoveredPaper(title="A Generic Title For Tests", ids={"doi": "10.1000/a"})
    b = DiscoveredPaper(title="A Generic Title For Tests", ids={"doi": "10.1000/b"})
    assert not same_work(a, b)
    # An arXiv DataCite DOI and the journal DOI of the same paper fall back to the title rule.
    pre = DiscoveredPaper(
        title="A Generic Title For Tests", year=2020, ids={"doi": "10.48550/arXiv.2001.00001"}
    )
    pub = DiscoveredPaper(title="A generic title for tests", year=2021, ids={"doi": "10.1000/c"})
    assert same_work(pre, pub)


def test_safe_terms_drops_query_syntax() -> None:
    assert safe_terms('graph" OR title:(x) AND [ti]') == ["graph", "OR", "title", "x", "AND", "ti"]


def test_openalex_parsing_and_filters() -> None:
    calls: list[httpx.Request] = []
    provider = OpenAlexProvider(5, "ops@example.org", transport=mock(default_router(calls)))
    query = DiscoveryQuery(
        text="graph attention",
        year_from=2020,
        open_access=True,
        min_citations=10,
        author="Lovelace",
        sort="citations",
    )
    results = provider.search(query)
    work = results[0]
    assert work.title == "Graph Attention for Synthetic Protein Folding"
    assert work.ids["doi"] == DOI and work.ids["openalex"] == "W100"
    assert work.ids["pmid"] == "999001"
    assert work.abstract == "We study graph attention."
    assert work.pages == "100-110" and work.institutions == ["Example University"]
    assert work.citation_counts == {"openalex": 42}
    search_call = calls[-1]
    assert search_call.url.params["mailto"] == "ops@example.org"
    flt = search_call.url.params["filter"]
    assert "from_publication_date:2020-01-01" in flt and "is_oa:true" in flt
    assert "cited_by_count:>9" in flt and "authorships.author.id:A1" in flt
    assert search_call.url.params["sort"] == "cited_by_count:desc"


def test_semantic_scholar_sends_key_and_parses() -> None:
    calls: list[httpx.Request] = []
    provider = SemanticScholarProvider(5, None, "secret-key", transport=mock(default_router(calls)))
    work = provider.search(DiscoveryQuery(text="graph", year_from=2020, year_to=2024))[0]
    assert calls[0].headers["x-api-key"] == "secret-key"
    assert calls[0].url.params["year"] == "2020-2024"
    assert work.ids["doi"] == DOI and work.ids["s2"] == "s2abc"
    citing = provider.edges({"doi": DOI}, "citations", 5)
    assert [p.title for p in citing] == ["Follow-up Work on Protein Graphs"]
    assert calls[-1].url.path == f"/graph/v1/paper/DOI:{DOI}/citations"


def test_crossref_pubmed_europepmc_parse_the_same_work() -> None:
    crossref = CrossrefProvider(5, transport=mock()).search(DiscoveryQuery(text="graph"))[0]
    pubmed = PubMedProvider(5, transport=mock()).search(DiscoveryQuery(text="graph"))[0]
    epmc = EuropePMCProvider(5, transport=mock()).search(DiscoveryQuery(text="graph"))[0]
    assert crossref.authors == ["Ada Lovelace", "Alan Turing"]
    assert crossref.publication_date == "2023-05-02" and crossref.publisher == "Example Press"
    assert pubmed.abstract == "Background text. Results text."
    assert pubmed.ids == {"pmid": "999001", "doi": DOI}
    assert epmc.authors == ["Lovelace A", "Turing A"] and epmc.year == 2023
    merged = deduplicate([crossref, pubmed, epmc])
    assert len(merged) == 1 and set(merged[0].providers) == {"crossref", "pubmed", "europepmc"}


def test_core_is_skipped_without_key() -> None:
    calls: list[httpx.Request] = []
    provider = CoreProvider(5, transport=mock(default_router(calls)))
    assert not provider.available
    assert provider.search(DiscoveryQuery(text="graph")) == []
    assert calls == []


def test_provider_errors_are_reported_not_hidden() -> None:
    provider = CrossrefProvider(5, transport=mock(lambda r: json_response({}, 429)))
    with pytest.raises(UpstreamError, match="rate limit"):
        provider.search(DiscoveryQuery(text="graph"))

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(UpstreamError, match="not reachable"):
        OpenAlexProvider(5, transport=mock(offline)).search(DiscoveryQuery(text="graph"))
