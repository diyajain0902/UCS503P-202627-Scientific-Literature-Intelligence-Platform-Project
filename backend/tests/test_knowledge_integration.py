"""Knowledge graph and claim verification on real PostgreSQL with synthetic papers, a scripted
model and a mocked OpenAlex."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.generation.provider import GenerationRequest
from app.ingestion.chunking import ChunkingConfig
from app.main import create_app
from tests.fakes import FakeArxiv, FakeProvider, make_pdf, make_test_container, sign_in
from tests.fakes import synthetic_metadata as meta
from tests.test_research_integration import TEXT_A, TEXT_B, _label_with, _papers, openalex
from tests.test_research_integration import responder as research_responder

pytestmark = pytest.mark.integration


def _judge(verdict: str, quote: str, prompt: str, confidence: float = 0.8) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "quote": quote,
            "citation": _label_with(prompt, quote[:30]) if quote else "",
            "explanation": f"Model says {verdict}.",
            "confidence": confidence,
        }
    )


def responder(request: GenerationRequest) -> str:
    props = request.json_schema.get("properties", {})
    prompt = request.prompt
    if "verdict" in props:
        if "stable over" in prompt:  # fabricated quote: must not be accepted
            return _judge("supports", "Training was perfectly stable across all seeds.", prompt)
        if "improves with depth on ProtBank" in prompt and "does not improve" in prompt:
            return _judge(
                "contradicts", "Accuracy does not improve with depth in our runs.", prompt
            )
        if "Accuracy improves with depth in every run." in prompt:
            return _judge("supports", "Accuracy improves with depth in every run.", prompt)
        return _judge("unrelated", "", prompt, 0.6)
    return research_responder(request)


@pytest.fixture
def client(
    sessions: sessionmaker[Session], database_url: str, tmp_path: Path
) -> Iterator[TestClient]:
    settings = Settings(
        database_url=database_url,
        ollama_base_url="http://127.0.0.1:1",
        discovery_providers=["openalex"],
    )
    arxiv = FakeArxiv()
    arxiv.add(meta("2101.00001", title="GraphNet on molecules"), make_pdf([TEXT_A * 2]))
    arxiv.add(meta("2101.00002", title="TreeNet on proteins"), make_pdf([TEXT_B * 2]))
    container = make_test_container(
        settings,
        sessions,
        tmp_path / "s",
        arxiv=arxiv,
        provider=FakeProvider(responder=responder),
        chunking=ChunkingConfig(48, 6),
        discovery_transport=httpx.MockTransport(openalex),
    )
    with TestClient(create_app(container=container)) as test_client:
        sign_in(test_client)
        yield test_client
    container.close()


MANUSCRIPT = """Introduction

Deeper GraphNet models are more accurate on SynthMol-9 [1]. Accuracy improves with depth on
ProtBank-2 as well [2]. Training was stable over 500 epochs [1]. Accuracy improves with depth in
95% of runs [1]. Graph methods dominate computational chemistry [3]. These results were later
replicated [4]. This sentence has no citation at all and is skipped.

References

[1] Author, T. (2020). GraphNet on molecules. arXiv:2101.00001.
[2] Author, T. (2020). TreeNet on proteins. arXiv:2101.00002.
[3] Nobody, A. (2019). A paper that does not exist. https://doi.org/10.9999/nothing.123
"""


def test_claim_verification_pipeline(client: TestClient) -> None:
    a, b = _papers(client)
    started = client.post("/api/v1/claims/reports", json={"title": "Draft", "text": MANUSCRIPT})
    assert started.status_code == 202, started.text
    report = client.get(f"/api/v1/claims/reports/{started.json()['report_id']}").json()
    assert report["status"] == "completed", report
    verdicts = [(i["claim_text"][:30], i["verdict"]) for i in report["items"]]
    assert [v for _, v in verdicts] == [
        "SUPPORTED",
        "CONTRADICTED",
        "NOT_ENOUGH_EVIDENCE",
        "PARTIALLY_SUPPORTED",
        "CITATION_NOT_FOUND",
        "CITATION_NOT_FOUND",
    ], verdicts
    items = report["items"]
    supported = items[0]
    assert supported["paper_id"] == a and supported["evidence"]
    assert any(e["decisive"] and "improves with depth" in e["text"] for e in supported["evidence"])
    assert items[1]["paper_id"] == b and "GraphNet on molecules" in (
        items[1]["suggested_correction"] or ""
    )
    assert "quote was not found" in items[2]["explanation"]
    assert "95" in items[3]["explanation"]
    assert report["references"][0]["status"] == "library"
    assert "1 sentence(s) without a citation" in report["reason"]

    reviewed = client.patch(
        f"/api/v1/claims/items/{items[2]['id']}",
        json={"human_verdict": "SUPPORTED", "human_note": "Checked p. 1"},
    )
    assert reviewed.json()["final_verdict"] == "SUPPORTED"
    assert reviewed.json()["verdict"] == "NOT_ENOUGH_EVIDENCE"
    csv_text = client.get(f"/api/v1/claims/reports/{report['id']}/export").content.decode()
    assert "Checked p. 1" in csv_text and "CITATION_NOT_FOUND" in csv_text

    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/claims/reports/{report['id']}").status_code == 404
    assert (
        other.patch(
            f"/api/v1/claims/items/{items[0]['id']}", json={"human_verdict": "CONTRADICTED"}
        ).status_code
        == 404
    )


def test_claims_from_upload_and_author_year(client: TestClient) -> None:
    a, _b = _papers(client)
    text = (
        "Accuracy improves with depth in deep graph models (Author, 2020). Smith (2018) "
        "reported something else entirely.\n\nReferences\n\nAuthor, T. (2020). GraphNet "
        "on molecules. arXiv.\n\nSmith, J. (2018). Unrelated work. Journal of Things."
    )
    upload = client.post(
        "/api/v1/claims/reports/upload",
        files={"file": ("draft.md", text.encode(), "text/markdown")},
        data={"title": "Upload", "resolve_external": "false"},
    )
    assert upload.status_code == 202, upload.text
    report = client.get(f"/api/v1/claims/reports/{upload.json()['report_id']}").json()
    first, second = report["items"]
    assert first["verdict"] == "SUPPORTED" and first["paper_id"] == a
    assert second["verdict"] == "NOT_ENOUGH_EVIDENCE"
    assert "could not be matched" in second["explanation"]
    bad = client.post(
        "/api/v1/claims/reports/upload",
        files={"file": ("x.exe", b"MZ" * 40, "application/octet-stream")},
    )
    assert bad.status_code == 422


def test_knowledge_graph(client: TestClient) -> None:
    a, b = _papers(client)
    for pid in (a, b):
        client.post(f"/api/v1/papers/{pid}/methodology")
    built = client.post("/api/v1/graph/build", json={})
    assert built.status_code == 202 and built.json()["status"] == "completed"
    data = client.get("/api/v1/graph").json()
    nodes = {n["data"]["label"]: n["data"] for n in data["elements"]["nodes"]}
    assert {
        "GraphNet on molecules",
        "TreeNet on proteins",
        "Test Author",
        "SynthMol-9",
        "GraphNet-7",
        "ProtBank-2",
    } <= set(nodes)
    assert nodes["SynthMol-9"]["type"] == "dataset" and nodes["GraphNet-7"]["type"] == "method"
    edges = [e["data"] for e in data["elements"]["edges"]]
    authored = [e for e in edges if e["type"] == "authored_by"]
    assert len(authored) == 2 and all(e["verified"] and e["origin"] == "metadata" for e in authored)
    dataset_edges = [e for e in edges if e["type"] == "uses_dataset"]
    assert dataset_edges and all(
        not e["verified"] and e["origin"] == "extraction" and e["provenance"]["pages"]
        for e in dataset_edges
    )
    verified = client.get("/api/v1/graph?verified_only=true").json()
    assert all(e["data"]["verified"] for e in verified["elements"]["edges"])

    pa, pb = nodes["GraphNet on molecules"]["id"], nodes["TreeNet on proteins"]["id"]
    route = client.get(f"/api/v1/graph/path?source={pa}&target={pb}").json()
    assert route["found"] and route["nodes"][0]["id"] == pa and route["nodes"][-1]["id"] == pb
    similar = [e for e in edges if e["type"] == "similar_to"]
    assert all(e["origin"] == "computed" and not e["verified"] for e in similar)
    added = client.post(
        "/api/v1/graph/edges",
        json={
            "source": pb,
            "target": pa,
            "edge_type": "contradicts",
            "note": "Depth effect differs",
        },
    )
    assert added.status_code == 201 and added.json()["origin"] == "user"
    client.post("/api/v1/graph/build", json={"similarity": False})
    rebuilt = client.get("/api/v1/graph?edge_types=contradicts").json()
    assert len(rebuilt["elements"]["edges"]) == 1  # user edges survive rebuilds
    current = client.get("/api/v1/graph?edge_types=authored_by").json()["elements"]["edges"]
    generated = current[0]["data"]
    assert client.delete(f"/api/v1/graph/edges/{generated['id']}").status_code == 422
    assert client.delete(f"/api/v1/graph/edges/{added.json()['id']}").status_code == 204
    assert [n["label"] for n in client.get("/api/v1/graph/search?q=synthmol").json()] == [
        "SynthMol-9"
    ]

    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/graph/nodes/{pa}").status_code == 404
    assert other.get("/api/v1/graph").json()["counts"]["nodes"] == 0
