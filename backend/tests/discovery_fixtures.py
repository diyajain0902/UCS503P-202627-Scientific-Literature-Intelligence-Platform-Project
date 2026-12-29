"""Synthetic provider responses (shaped like each API's documented JSON/XML) and a router that
serves them through ``httpx.MockTransport``. No values here come from real records."""

import json
from collections.abc import Callable

import httpx

DOI = "10.1234/synthetic.2023.001"

OPENALEX_WORK = {
    "id": "https://openalex.org/W100",
    "doi": f"https://doi.org/{DOI}",
    "display_name": "Graph Attention for Synthetic Protein Folding",
    "publication_year": 2023,
    "publication_date": "2023-05-02",
    "authorships": [
        {
            "author": {"display_name": "Ada Lovelace"},
            "institutions": [{"display_name": "Example University"}],
        },
        {"author": {"display_name": "Alan Turing"}, "institutions": []},
    ],
    "primary_location": {
        "landing_page_url": f"https://doi.org/{DOI}",
        "source": {"display_name": "Journal of Synthetic Biology", "type": "journal"},
    },
    "type": "article",
    "cited_by_count": 42,
    "open_access": {"is_oa": True},
    "best_oa_location": {"pdf_url": "https://example.org/paper.pdf"},
    "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/999001"},
    "abstract_inverted_index": {"We": [0], "study": [1], "graph": [2], "attention.": [3]},
    "keywords": [{"display_name": "graph attention"}],
    "primary_topic": {"display_name": "Protein folding", "field": {"display_name": "Biology"}},
    "biblio": {"volume": "12", "issue": "3", "first_page": "100", "last_page": "110"},
    "referenced_works_count": 30,
}

OPENALEX_OTHER = {
    "id": "https://openalex.org/W200",
    "doi": None,
    "display_name": "A Different Survey of Transformer Models",
    "publication_year": 2021,
    "authorships": [{"author": {"display_name": "Grace Hopper"}}],
    "primary_location": {"source": None},
    "type": "review",
    "cited_by_count": 5,
    "open_access": {"is_oa": False},
    "ids": {},
}

S2_PAPER = {
    "paperId": "s2abc",
    "title": "Graph attention for synthetic protein folding",
    "abstract": "We study graph attention on synthetic proteins in considerable detail.",
    "year": 2023,
    "publicationDate": "2023-05-02",
    "authors": [{"name": "A. Lovelace"}, {"name": "A. Turing"}],
    "venue": "J. Synth. Biol.",
    "externalIds": {"DOI": DOI.upper(), "PubMed": "999001"},
    "citationCount": 40,
    "referenceCount": 30,
    "isOpenAccess": True,
    "openAccessPdf": {"url": "https://example.org/paper.pdf"},
    "url": "https://www.semanticscholar.org/paper/s2abc",
    "publicationTypes": ["JournalArticle"],
    "fieldsOfStudy": ["Biology"],
    "journal": {"name": "Journal of Synthetic Biology", "volume": "12", "pages": "100-110"},
}

S2_CITING = {
    "paperId": "s2cite",
    "title": "Follow-up Work on Protein Graphs",
    "year": 2024,
    "authors": [{"name": "Barbara Liskov"}],
    "externalIds": {},
    "citationCount": 1,
}

CROSSREF_ITEM = {
    "DOI": DOI,
    "title": ["Graph Attention for Synthetic Protein Folding"],
    "author": [{"given": "Ada", "family": "Lovelace"}, {"given": "Alan", "family": "Turing"}],
    "issued": {"date-parts": [[2023, 5, 2]]},
    "container-title": ["Journal of Synthetic Biology"],
    "type": "journal-article",
    "is-referenced-by-count": 41,
    "volume": "12",
    "issue": "3",
    "page": "100-110",
    "publisher": "Example Press",
    "URL": f"https://doi.org/{DOI}",
}

PUBMED_IDS = {"esearchresult": {"idlist": ["999001"]}}
PUBMED_XML = f"""<?xml version="1.0"?>
<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>999001</PMID><Article>
<Journal><JournalIssue><Volume>12</Volume><Issue>3</Issue><PubDate><Year>2023</Year></PubDate>
</JournalIssue><Title>Journal of Synthetic Biology</Title></Journal>
<ArticleTitle>Graph attention for synthetic protein folding.</ArticleTitle>
<Pagination><MedlinePgn>100-110</MedlinePgn></Pagination>
<Abstract><AbstractText>Background text.</AbstractText><AbstractText>Results text.</AbstractText>
</Abstract>
<AuthorList><Author><LastName>Lovelace</LastName><ForeName>Ada</ForeName></Author></AuthorList>
<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>
</Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="doi">{DOI}</ArticleId>
<ArticleId IdType="pubmed">999001</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle></PubmedArticleSet>"""

EPMC_RESULT = {
    "id": "999001",
    "source": "MED",
    "pmid": "999001",
    "doi": DOI,
    "title": "Graph attention for synthetic protein folding.",
    "authorString": "Lovelace A, Turing A.",
    "pubYear": "2023",
    "journalInfo": {"journal": {"title": "Journal of Synthetic Biology"}, "volume": "12"},
    "citedByCount": 39,
    "isOpenAccess": "Y",
}


Handler = Callable[[httpx.Request], httpx.Response]


def json_response(data: object, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(data).encode(), headers={"Content-Type": "application/json"}
    )


def default_router(calls: list[httpx.Request] | None = None) -> Handler:
    """Serves the synthetic records above for every provider."""

    def handle(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        host, path = request.url.host, request.url.path
        if host == "api.openalex.org":
            if path.startswith("/works/"):
                return json_response(OPENALEX_WORK)
            if path.startswith("/autocomplete"):
                return json_response({"results": [{"display_name": "Graph attention"}]})
            if path == "/authors":
                return json_response({"results": [{"id": "https://openalex.org/A1"}]})
            return json_response({"results": [OPENALEX_WORK, OPENALEX_OTHER]})
        if host == "api.semanticscholar.org":
            if path.endswith("/citations"):
                return json_response({"data": [{"citingPaper": S2_CITING}]})
            if path.endswith("/references"):
                return json_response({"data": []})
            if path.startswith("/graph/v1/paper/search"):
                return json_response({"data": [S2_PAPER]})
            if path.startswith("/graph/v1/paper/"):
                return json_response(S2_PAPER)
            if path.startswith("/recommendations"):
                return json_response({"recommendedPapers": [S2_CITING]})
            return json_response({"data": []})
        if host == "api.crossref.org":
            if path.startswith("/works/"):
                return json_response({"message": CROSSREF_ITEM})
            return json_response({"message": {"items": [CROSSREF_ITEM]}})
        if host == "eutils.ncbi.nlm.nih.gov":
            if path.endswith("esearch.fcgi"):
                return json_response(PUBMED_IDS)
            return httpx.Response(
                200, content=PUBMED_XML.encode(), headers={"Content-Type": "text/xml"}
            )
        if host == "www.ebi.ac.uk":
            return json_response({"resultList": {"result": [EPMC_RESULT]}})
        return httpx.Response(404)

    return handle
