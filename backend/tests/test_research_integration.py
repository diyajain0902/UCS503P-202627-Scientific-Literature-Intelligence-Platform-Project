"""Methodology comparison, evidence analysis, trends and the gap engine on real PostgreSQL.

The model is scripted (it answers from the passages it is shown), OpenAlex is a mock transport, and
both papers are synthetic. The tests check the server-side guarantees: citations, quote
verification, Not reported, labelling of inferred/opportunity gaps, and access control.
"""

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.generation.provider import GenerationRequest
from app.ingestion.chunking import ChunkingConfig
from app.main import create_app
from tests.discovery_fixtures import json_response
from tests.fakes import (
    FakeArxiv,
    FakeProvider,
    make_pdf,
    make_test_container,
    sign_in,
    synthetic_metadata,
)

pytestmark = pytest.mark.integration

TEXT_A = (
    "We train GraphNet-7 on the SynthMol-9 dataset. Accuracy improves with depth in every run. "
    "A limitation is that we only evaluate small molecules. Future work should test larger "
    "proteins. "
)
TEXT_B = (
    "We train TreeNet-3 on the ProtBank-2 dataset. Accuracy does not improve with depth in our "
    "runs. A limitation is that we only evaluate small molecules. "
)
_PASSAGE = re.compile(r'<passage id="(P\d+)"[^>]*>\n(.*?)\n</passage>', re.S)


def _label_with(prompt: str, needle: str) -> str:
    for label, text in _PASSAGE.findall(prompt):
        if needle.lower() in " ".join(text.split()).lower():
            return str(label)
    return "P1"


def responder(request: GenerationRequest) -> str:
    props = request.json_schema.get("properties", {})
    prompt = request.prompt
    if "fields" in props:
        keys = props["fields"]["items"]["properties"]["key"]["enum"]
        a = "GraphNet-7" in prompt
        values = {
            "dataset": ("SynthMol-9 dataset" if a else "ProtBank-2 dataset", "dataset"),
            "methodology": ("GraphNet-7 training" if a else "TreeNet-3 training", "We train"),
            "algorithms": ("GraphNet-7" if a else "TreeNet-3", "We train"),
            "limitations": ("Only small molecules are evaluated.", "limitation"),
        }
        if a:
            values["future_work"] = ("Test larger proteins.", "Future work")
        fields = []
        for key in keys:
            if key in values:
                text, needle = values[key]
                fields.append(
                    {"key": key, "value": text, "citations": [_label_with(prompt, needle)]}
                )
            else:
                fields.append({"key": key, "value": "Not reported", "citations": []})
        return json.dumps({"fields": fields})
    if "stance" in props:
        if "stable" in prompt:  # a fabricated quote: must be caught by the server
            return json.dumps(
                {
                    "stance": "supports",
                    "finding": "Training is stable.",
                    "quote": "Training was perfectly stable across all seeds.",
                    "citation": "P1",
                    "conditions": "Not reported",
                }
            )
        if "does not improve" in prompt:
            quote, stance, cond = (
                "Accuracy does not improve with depth in our runs.",
                "contradicts",
                "ProtBank-2",
            )
        else:
            quote, stance, cond = (
                "Accuracy improves with depth in every run.",
                "supports",
                "SynthMol-9",
            )
        return json.dumps(
            {
                "stance": stance,
                "finding": quote,
                "quote": quote,
                "citation": _label_with(prompt, quote[:30]),
                "conditions": cond,
            }
        )
    if "why_it_matters" in props:
        return json.dumps(
            {
                "title": "Evaluation limited to small molecules",
                "description": "The analysed papers only evaluate small molecules.",
                "why_it_matters": "Results may not transfer to larger proteins.",
                "research_questions": ["Do the methods scale to large proteins?"],
                "directions": ["Benchmark on larger proteins"],
            }
        )
    raise AssertionError(f"unexpected request: {props}")


def openalex(request: httpx.Request) -> httpx.Response:
    if request.url.host == "api.openalex.org" and request.url.path == "/works":
        if "group_by" in request.url.params:
            return json_response(
                {"group_by": [{"key": "2019", "count": 4}, {"key": "2020", "count": 9}]}
            )
        return json_response({"meta": {"count": 3}, "results": []})
    return httpx.Response(404)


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
    arxiv.add(
        synthetic_metadata("2101.00001", title="GraphNet on molecules"), make_pdf([TEXT_A * 2])
    )
    arxiv.add(synthetic_metadata("2101.00002", title="TreeNet on proteins"), make_pdf([TEXT_B * 2]))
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


def _import(client: TestClient, arxiv_id: str) -> str:
    job = client.post("/api/v1/papers/arxiv", json={"arxiv_id": arxiv_id}).json()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = client.get(f"/api/v1/jobs/{job['id']}").json()
        if state["state"] == "ready":
            return str(state["paper_id"])
        assert state["state"] != "failed", state
        time.sleep(0.05)
    raise AssertionError("import did not finish")


def _papers(client: TestClient) -> tuple[str, str]:
    return _import(client, "2101.00001"), _import(client, "2101.00002")


def test_methodology_and_comparison(client: TestClient) -> None:
    a, b = _papers(client)
    single = client.post(f"/api/v1/papers/{a}/methodology").json()
    fields = {f["field"]: f for f in single["fields"]}
    assert fields["dataset"]["status"] == "found"
    assert "SynthMol-9" in fields["dataset"]["citations"][0]["text"]
    assert fields["hyperparameters"]["value"] == "Not reported"
    latest = client.get(f"/api/v1/papers/{a}/latest/methodology")
    assert latest.status_code == 200 and latest.json()["kind"] == "methodology"

    started = client.post("/api/v1/research/methodology-comparisons", json={"paper_ids": [a, b]})
    assert started.status_code == 202
    analysis = client.get(f"/api/v1/research/analyses/{started.json()['analysis_id']}").json()
    assert analysis["status"] == "completed"
    result = analysis["result"]
    assert result["shared"]["dataset"] == []
    assert any("not directly comparable" in c for c in result["caveats"])
    repro = {r["paper_id"]: r for r in result["reproducibility"]}
    assert repro[a]["reported"] == 1 and "Hyperparameters" in repro[a]["not_reported"]


def test_evidence_analysis_verifies_quotes(client: TestClient) -> None:
    a, b = _papers(client)
    started = client.post(
        "/api/v1/research/evidence",
        json={"question": "Does accuracy improve with model depth?", "paper_ids": [a, b]},
    ).json()
    result = client.get(f"/api/v1/research/analyses/{started['analysis_id']}").json()["result"]
    stances = {f["paper_id"]: f for f in result["findings"]}
    assert stances[a]["stance"] == "supports" and stances[a]["verified"]
    assert stances[b]["stance"] == "contradicts" and stances[b]["verified"]
    assert stances[a]["citation"]["paper_id"] == a
    assert result["tally"]["with_evidence"] == 2
    assert result["consensus"].startswith("Mixed")
    assert "conditions differ" in result["disagreements"][0]["explanation"]

    fabricated = client.post(
        "/api/v1/research/evidence", json={"question": "Is training stable?", "paper_ids": [a]}
    ).json()
    analysis = client.get(f"/api/v1/research/analyses/{fabricated['analysis_id']}").json()
    finding = analysis["result"]["findings"][0]
    assert finding["stance"] == "unverified" and finding["quote"] is None
    assert analysis["status"] == "insufficient_evidence"


def test_gap_engine(client: TestClient) -> None:
    a, b = _papers(client)
    started = client.post(
        "/api/v1/research/gaps", json={"topic": "molecule property prediction", "paper_ids": [a, b]}
    ).json()
    report = client.get(f"/api/v1/research/gap-reports/{started['report_id']}").json()
    assert report["status"] == "completed"
    by_type: dict[str, list[dict[str, Any]]] = {}
    for gap in report["gaps"]:
        by_type.setdefault(gap["gap_type"], []).append(gap)
        assert "not a claim that the topic is unexplored" in gap["novelty_note"]
    recurring = by_type["explicit"][0]
    assert recurring["title"] == "Evaluation limited to small molecules"
    assert recurring["evidence_coverage"] == 1.0
    assert {e["paper_id"] for e in recurring["evidence"]} == {a, b}
    assert all(e["passage"] for e in recurring["evidence"])
    opportunities = {g["title"] for g in by_type["opportunity"]}
    assert opportunities == {
        "Evaluate GraphNet-7 on ProtBank-2",
        "Evaluate TreeNet-3 on SynthMol-9",
    }
    assert "OpenAlex returns about 3 works" in by_type["opportunity"][0]["novelty_note"]
    reviewed = client.patch(
        f"/api/v1/research/gaps/{recurring['id']}", json={"decision": "accepted"}
    )
    assert reviewed.json()["user_status"] == "accepted"
    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/research/gap-reports/{report['id']}").status_code == 404
    assert (
        other.patch(
            f"/api/v1/research/gaps/{recurring['id']}", json={"decision": "rejected"}
        ).status_code
        == 404
    )
    assert (
        other.post(
            "/api/v1/research/gaps", json={"topic": "x y z", "paper_ids": [a, b]}
        ).status_code
        == 404
    )


def test_trends_are_labelled_by_source(client: TestClient) -> None:
    _papers(client)
    body = client.post("/api/v1/research/trends", json={"topic": "graph molecules"}).json()
    assert body["scope"] == "library"
    assert body["collection"]["papers"] == 1  # only the paper whose text matches the topic
    assert body["collection"]["by_year"] == [{"year": 2020, "count": 1}]
    assert body["external"]["source"] == "OpenAlex"
    assert any("not the field as a whole" in n for n in body["notes"])
    saved = client.post("/api/v1/research/trends", json={"save": True}).json()
    assert saved["collection"]["papers"] == 2
    listed = client.get("/api/v1/research/analyses?kind=trends").json()
    assert [r["id"] for r in listed] == [saved["analysis_id"]]
