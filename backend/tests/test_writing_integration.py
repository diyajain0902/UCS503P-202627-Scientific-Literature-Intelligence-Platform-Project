"""Writing documents on real PostgreSQL: grounded generation, citation markers and styles, edits
with version conflicts, the assistant's safeguards, quality checks and the four export formats.
Model replies are scripted; papers are synthetic."""

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import docx
import httpx
import pymupdf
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


def responder(request: GenerationRequest) -> str:
    props = request.json_schema.get("properties", {})
    prompt = request.prompt
    if "themes" in props:
        return json.dumps(
            {
                "themes": [
                    {"heading": "Model depth", "query": "accuracy depth"},
                    {"heading": "Datasets", "query": "dataset molecules"},
                ]
            }
        )
    if "paragraphs" in props:
        if "Datasets section" in prompt:  # an invalid label: must be flagged, not trusted
            return json.dumps(
                {"paragraphs": [{"text": "Datasets vary widely.", "citations": ["P99"]}]}
            )
        return json.dumps(
            {
                "paragraphs": [
                    {
                        "text": "Accuracy and depth were studied.",
                        "citations": [
                            _label_with(prompt, "GraphNet-7"),
                            _label_with(prompt, "TreeNet-3"),
                        ],
                    }
                ]
            }
        )
    if "items" in props:
        return json.dumps({"items": ["Characterise depth effects.", "Compare architectures."]})
    if "notes" in props:
        text = prompt.split("Text:\n", 1)[1]
        if "drop" in text:
            return json.dumps({"text": "A rewritten sentence with 42 new results.", "notes": []})
        return json.dumps({"text": "Rephrased: " + text, "notes": ["Reworded opening."]})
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


def _sections(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["key"] or s["heading"]: s for s in doc["sections"]}


def test_literature_review_generation_and_exports(client: TestClient) -> None:
    a, b = _papers(client)
    created = client.post(
        "/api/v1/writing/documents",
        json={
            "kind": "literature_review",
            "title": "Depth in molecular models",
            "topic": "model depth",
            "paper_ids": [a, b],
            "generate": True,
            "authors": ["A. Researcher"],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["generation_job"]["status"] == "completed"
    doc = client.get(f"/api/v1/writing/documents/{created.json()['id']}").json()
    sections = _sections(doc)
    assert list(sections) == ["introduction", "theme_1", "theme_2", "gaps", "conclusion"]
    intro = sections["introduction"]["content"]
    assert f"[[cite:{a},{b}]]" in intro or f"[[cite:{b},{a}]]" in intro
    datasets = sections["theme_2"]
    assert "[unsupported: no valid source cited]" in datasets["content"]
    assert any("cite no valid source" in n for n in datasets["notes"])
    rendered = doc["rendered"]
    assert len(rendered["references"]) == 2 and rendered["missing_citations"] == []
    assert "(Author, 2020" in rendered["sections"][0]["paragraphs"][0]

    doc_id = doc["id"]
    word = client.get(f"/api/v1/writing/documents/{doc_id}/export?format=docx")
    paragraphs = [p.text for p in docx.Document(io.BytesIO(word.content)).paragraphs]
    assert "Depth in molecular models" in paragraphs and "References" in paragraphs
    pdf = client.get(f"/api/v1/writing/documents/{doc_id}/export?format=pdf&style=ieee")
    text = pymupdf.open(stream=pdf.content, filetype="pdf")[0].get_text()
    assert "Depth in molecular models" in text and "[1]" in text
    latex = client.get(f"/api/v1/writing/documents/{doc_id}/export?format=latex&template=ieee")
    archive = zipfile.ZipFile(io.BytesIO(latex.content))
    main = archive.read("main.tex").decode()
    assert "\\documentclass[conference]{IEEEtran}" in main and "\\cite{" in main
    assert "@misc{" in archive.read("references.bib").decode()
    markdown = client.get(f"/api/v1/writing/documents/{doc_id}/export?format=markdown").text
    assert markdown.startswith("# Depth in molecular models") and "## References" in markdown


def test_proposal_from_gap_with_edits_and_conflicts(client: TestClient) -> None:
    a, b = _papers(client)
    report = client.post(
        "/api/v1/research/gaps", json={"topic": "molecules", "paper_ids": [a, b]}
    ).json()
    gaps = client.get(f"/api/v1/research/gap-reports/{report['report_id']}").json()["gaps"]
    created = client.post(
        "/api/v1/writing/documents",
        json={
            "kind": "proposal",
            "title": "Scaling to proteins",
            "paper_ids": [a, b],
            "gap_id": gaps[0]["id"],
            "duration_months": 12,
            "generate": True,
        },
    ).json()
    doc = client.get(f"/api/v1/writing/documents/{created['id']}").json()
    sections = _sections(doc)
    assert sections["gap"]["kind"] == "gap" and "[[cite:" in sections["gap"]["content"]
    assert "not a claim that the topic is unexplored" in sections["gap"]["notes"][0]
    assert sections["objectives"]["kind"] == "planning"
    assert sections["objectives"]["content"].startswith("1. Characterise depth effects.")
    assert sections["timeline"]["content"].startswith("Months 1\u20132:")

    edited = [dict(s) for s in doc["sections"]]
    edited[0] = {**edited[0], "content": "My own background.", "edited": True}
    saved = client.patch(
        f"/api/v1/writing/documents/{doc['id']}",
        json={"version": doc["version"], "sections": edited},
    )
    assert saved.status_code == 200
    stale = client.patch(
        f"/api/v1/writing/documents/{doc['id']}", json={"version": doc["version"], "title": "Other"}
    )
    assert stale.status_code == 409
    client.post(f"/api/v1/writing/documents/{doc['id']}/generate", json={})
    again = client.get(f"/api/v1/writing/documents/{doc['id']}").json()
    assert _sections(again)["background"]["content"] == "My own background."

    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/writing/documents/{doc['id']}").status_code == 404
    mine = other.post("/api/v1/writing/documents", json={"kind": "manuscript", "title": "M"})
    bad = other.patch(
        f"/api/v1/writing/documents/{mine.json()['id']}",
        json={"version": 1, "sections": [{"heading": "x", "content": f"Text [[cite:{a}]]"}]},
    )
    assert bad.status_code == 422


def test_assistant_citations_and_quality(client: TestClient) -> None:
    a, _b = _papers(client)
    kept = client.post(
        "/api/v1/writing/assist",
        json={"action": "paraphrase", "text": f"Depth helps accuracy [[cite:{a}]] in our runs."},
    ).json()
    assert f"[[cite:{a}]]" in kept["suggestion"] and kept["warnings"] == []
    dropped = client.post(
        "/api/v1/writing/assist",
        json={"action": "academic", "text": f"Please drop this claim [[cite:{a}]] now."},
    ).json()
    assert any("citation" in w for w in dropped["warnings"])
    assert any("42" in w for w in dropped["warnings"])

    suggestions = client.post(
        "/api/v1/writing/suggest-citations", json={"text": "accuracy improves with depth"}
    ).json()
    assert suggestions["suggestions"][0]["paper_id"] in {a, _b}

    copied = (
        "We train GraphNet-7 on the SynthMol-9 dataset. Accuracy improves with depth in "
        "every run. A limitation is that we only evaluate small molecules."
    )
    doc = client.post(
        "/api/v1/writing/documents", json={"kind": "manuscript", "title": "Draft", "paper_ids": [a]}
    ).json()
    sections = [dict(s) for s in doc["sections"]]
    sections[0]["content"] = (
        f"{copied} [[cite:{a}]]\n\n"
        + "The GNN model and the GNN baseline were compared on many molecular property "
        "benchmarks using several settings that we describe at length in this paragraph "
        "without any supporting citation at all."
    )
    client.patch(
        f"/api/v1/writing/documents/{doc['id']}",
        json={"version": doc["version"], "sections": sections},
    )
    report = client.post(f"/api/v1/writing/documents/{doc['id']}/quality-check").json()
    types = {i["type"] for i in report["issues"]}
    assert {"source_overlap", "uncited", "acronyms", "empty"} <= types
    assert "not a plagiarism score" in report["note"]
    assert report["stats"]["distinct_sources"] == 1
