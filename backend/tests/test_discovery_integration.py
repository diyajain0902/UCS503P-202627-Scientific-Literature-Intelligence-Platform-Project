"""Discovery through the HTTP API on real PostgreSQL; providers use synthetic mock transports."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.container import Container
from app.core.config import Settings
from app.db.models import Paper
from app.ingestion.chunking import ChunkingConfig
from app.main import create_app
from tests.discovery_fixtures import DOI, default_router, json_response
from tests.fakes import FakeArxiv, make_pdf, make_test_container, sign_in, synthetic_metadata

pytestmark = pytest.mark.integration


@dataclass
class Env:
    client: TestClient
    container: Container
    calls: list[httpx.Request]


def _env(
    sessions: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
    handler: object = None,
    calls: list[httpx.Request] | None = None,
) -> Iterator[Env]:
    settings = Settings(
        database_url=database_url,
        ollama_base_url="http://127.0.0.1:1",
        discovery_providers=[
            "openalex",
            "semantic_scholar",
            "crossref",
            "pubmed",
            "europepmc",
            "core",
        ],
    )
    calls = calls if calls is not None else []
    arxiv = FakeArxiv()
    arxiv.add(
        synthetic_metadata("2101.00001", title="Graph Transformers"),
        make_pdf(["Graph transformers apply attention over nodes. " * 5]),
    )
    container = make_test_container(
        settings,
        sessions,
        tmp_path / "s",
        arxiv=arxiv,
        chunking=ChunkingConfig(32, 4),
        discovery_transport=httpx.MockTransport(handler or default_router(calls)),  # type: ignore[arg-type]
    )
    with TestClient(create_app(container=container)) as client:
        sign_in(client)
        yield Env(client, container, calls)
    container.close()


@pytest.fixture
def env(sessions: sessionmaker[Session], database_url: str, tmp_path: Path) -> Iterator[Env]:
    yield from _env(sessions, database_url, tmp_path)


def test_search_merges_sources_and_reports_each(env: Env) -> None:
    response = env.client.post("/api/v1/discover/search", json={"text": "graph attention"})
    assert response.status_code == 200, response.text
    body = response.json()
    statuses = {s["name"]: s["status"] for s in body["sources"]}
    assert statuses == {
        "openalex": "ok",
        "semantic_scholar": "ok",
        "crossref": "ok",
        "pubmed": "ok",
        "europepmc": "ok",
        "core": "skipped",
    }
    titles = [r["title"].lower() for r in body["results"]]
    # The same synthetic work came back from five sources and is shown once.
    assert titles.count("graph attention for synthetic protein folding") == 1
    assert body["raw_count"] == 6 and body["total"] == 2
    merged = next(r for r in body["results"] if r["ids"].get("doi") == DOI)
    assert len(merged["providers"]) == 5 and merged["relevance"] is not None
    assert merged["citation_counts"]["crossref"] == 41 and merged["citation_count"] == 42
    history = env.client.get("/api/v1/discover/history").json()
    assert history[0]["query"] == "graph attention" and history[0]["result_count"] == 2


def test_bare_identifier_is_resolved_exactly_and_ranked_first(env: Env) -> None:
    body = env.client.post(
        "/api/v1/discover/search", json={"text": f"https://doi.org/{DOI}"}
    ).json()
    first = body["results"][0]
    assert first["ids"].get("doi") == DOI and first["explanation"] == "Exact identifier match"
    # A query that only looks like an identifier fragment is treated as text.
    plain = env.client.post("/api/v1/discover/search", json={"text": "graph 10.1234"}).json()
    assert all(r["explanation"] != "Exact identifier match" for r in plain["results"])


def test_filters_apply_after_merging(env: Env) -> None:
    body = env.client.post(
        "/api/v1/discover/search",
        json={
            "text": "graph",
            "year_from": 2022,
            "open_access": True,
            "must_mention": ["protein"],
        },
    ).json()
    assert [r["ids"].get("doi") for r in body["results"]] == [DOI]


def test_failed_source_is_reported(
    sessions: sessionmaker[Session], database_url: str, tmp_path: Path
) -> None:
    good = default_router()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.crossref.org":
            return json_response({}, 503)
        return good(request)

    for env in _env(sessions, database_url, tmp_path, handler):
        body = env.client.post("/api/v1/discover/search", json={"text": "graph"}).json()
        crossref = next(s for s in body["sources"] if s["name"] == "crossref")
        assert crossref["status"] == "error" and "503" in crossref["message"]
        assert body["total"] >= 1


def test_import_resolves_on_server_and_dedups(env: Env) -> None:
    first = env.client.post("/api/v1/discover/import", json={"ids": {"doi": DOI}})
    assert first.status_code == 201, first.text
    assert first.json()["kind"] == "paper" and first.json()["created"] is True
    paper_id = first.json()["paper_id"]
    again = env.client.post("/api/v1/discover/import", json={"ids": {"pmid": "999001"}})
    assert again.json() == {"kind": "paper", "paper_id": paper_id, "created": False}
    paper = env.client.get(f"/api/v1/papers/{paper_id}").json()
    assert paper["source"] == "metadata" and paper["doi"] == DOI
    assert paper["venue"] == "Journal of Synthetic Biology" and paper["year"] == 2023
    assert paper["has_full_text"] is False
    with env.container.session_factory() as session:
        row = session.scalars(select(Paper).where(Paper.id == paper_id)).one()
        assert set(row.provenance) >= {"crossref", "openalex"}
        assert row.external_ids["openalex"] == "W100"
    # The search now flags the work as already in the library.
    body = env.client.post("/api/v1/discover/search", json={"text": "graph"}).json()
    merged = next(r for r in body["results"] if r["ids"].get("doi") == DOI)
    assert merged["in_library"] == paper_id


def test_import_of_arxiv_work_uses_full_text_pipeline(env: Env) -> None:
    response = env.client.post("/api/v1/discover/import", json={"ids": {"arxiv": "2101.00001"}})
    assert response.status_code == 201
    assert response.json()["kind"] == "ingestion_job"


def test_explore_citations_ranks_and_scopes(env: Env) -> None:
    paper_id = env.client.post("/api/v1/discover/import", json={"ids": {"doi": DOI}}).json()[
        "paper_id"
    ]
    body = env.client.post(
        "/api/v1/discover/explore", json={"relation": "citations", "paper_id": paper_id}
    ).json()
    assert body["source"] == "semantic_scholar"
    assert [r["title"] for r in body["results"]] == ["Follow-up Work on Protein Graphs"]
    # Another user cannot explore from a paper they cannot read.
    other = TestClient(env.client.app)
    sign_in(other, "other@example.test", "Other")
    denied = other.post(
        "/api/v1/discover/explore", json={"relation": "citations", "paper_id": paper_id}
    )
    assert denied.status_code == 404


def test_saved_searches_interests_feedback_and_recommendations(env: Env) -> None:
    saved = env.client.post(
        "/api/v1/discover/saved-searches",
        json={"name": "Graphs", "search": {"text": "graph", "year_from": 2020}},
    ).json()
    assert saved["filters"] == {
        "mode": "all",
        "year_from": 2020,
        "sort": "relevance",
        "page_size": 10,
    }
    run = env.client.post(f"/api/v1/discover/saved-searches/{saved['id']}/run").json()
    assert run["saved_search"]["name"] == "Graphs"
    empty = env.client.get("/api/v1/discover/recommendations").json()
    assert empty["results"] == [] and "interests" in empty["message"]
    env.client.post("/api/v1/discover/interests", json={"label": "protein graph attention"})
    recs = env.client.get("/api/v1/discover/recommendations").json()
    assert recs["results"], recs
    top = recs["results"][0]
    assert "Similar to" in top["explanation"]
    response = env.client.post(
        "/api/v1/discover/feedback", json={"action": "dismissed", "paper": top}
    )
    assert response.status_code == 204
    after = env.client.get("/api/v1/discover/recommendations").json()
    assert top["key"] not in [r["key"] for r in after["results"]]
    assert env.client.delete("/api/v1/discover/history").json()["deleted"] >= 1


def test_input_validation(env: Env) -> None:
    assert env.client.post("/api/v1/discover/search", json={"text": ""}).status_code == 422
    assert (
        env.client.post("/api/v1/discover/search", json={"text": "x", "mode": "doi"}).status_code
        == 422
    )
    assert (
        env.client.post(
            "/api/v1/discover/search", json={"text": "x", "sources": ["nope"]}
        ).status_code
        == 422
    )
    assert env.client.post("/api/v1/discover/import", json={"ids": {}}).status_code == 422
