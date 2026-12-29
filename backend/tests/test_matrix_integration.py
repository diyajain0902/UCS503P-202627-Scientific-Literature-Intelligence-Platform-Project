"""Literature matrix on real PostgreSQL: background fill through the cited field extractor (with a
scripted model), manual edits, regeneration, exports and isolation. All content is synthetic."""

import io
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.container import Container
from app.core.config import Settings
from app.generation.provider import GenerationRequest
from app.ingestion.chunking import ChunkingConfig
from app.main import create_app
from tests.fakes import (
    FakeArxiv,
    FakeProvider,
    make_pdf,
    make_test_container,
    sign_in,
    synthetic_metadata,
)

pytestmark = pytest.mark.integration

PAPER_TEXT = (
    "Our objective is to classify synthetic molecules with a graph transformer. "
    "We evaluate on the SynthMol-9 dataset of nine thousand molecules. "
    "The model reaches 91.2 percent accuracy on the held-out split. "
)

ANSWERS = {
    "objective": "Classify synthetic molecules with a graph transformer.",
    "dataset": "SynthMol-9 (nine thousand molecules).",
    "custom_reported_accuracy": "91.2 percent accuracy on the held-out split.",
}


def responder(request: GenerationRequest) -> str:
    keys = request.json_schema["properties"]["fields"]["items"]["properties"]["key"]["enum"]
    fields = []
    for key in keys:
        if key in ANSWERS:
            fields.append({"key": key, "citations": ["P1"], "value": ANSWERS[key]})
        else:
            fields.append({"key": key, "citations": [], "value": "Not reported"})
    return json.dumps({"fields": fields})


@pytest.fixture
def env(
    sessions: sessionmaker[Session], database_url: str, tmp_path: Path
) -> Iterator[tuple[TestClient, Container, FakeProvider]]:
    settings = Settings(database_url=database_url, ollama_base_url="http://127.0.0.1:1")
    arxiv = FakeArxiv()
    arxiv.add(
        synthetic_metadata("2101.00001", title="Graph Transformers for Molecules"),
        make_pdf([PAPER_TEXT * 3]),
    )
    llm = FakeProvider(responder=responder)
    container = make_test_container(
        settings,
        sessions,
        tmp_path / "s",
        arxiv=arxiv,
        provider=llm,
        chunking=ChunkingConfig(64, 8),
    )
    with TestClient(create_app(container=container)) as client:
        sign_in(client)
        yield client, container, llm
    container.close()


def _paper(client: TestClient) -> str:
    job = client.post("/api/v1/papers/arxiv", json={"arxiv_id": "2101.00001"}).json()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = client.get(f"/api/v1/jobs/{job['id']}").json()
        if state["state"] == "ready":
            paper_id: str = state["paper_id"]
            return paper_id
        assert state["state"] != "failed", state
        time.sleep(0.05)
    raise AssertionError("import did not finish")


def _cells(matrix: dict[str, Any]) -> dict[str, dict[str, Any]]:
    columns = {c["id"]: c["key"] for c in matrix["columns"]}
    row = matrix["rows"][0]
    return {columns[cid]: cell for cid, cell in row["cells"].items()}


def test_matrix_fill_edit_regenerate_export(
    env: tuple[TestClient, Container, FakeProvider],
) -> None:
    client, _container, llm = env
    paper_id = _paper(client)
    created = client.post(
        "/api/v1/matrices",
        json={
            "name": "Molecule methods",
            "paper_ids": [paper_id],
            "columns": ["objective", "dataset", "limitations"],
            "custom_columns": [
                {"label": "Reported accuracy", "instruction": "the headline accuracy reported"},
                {"label": "My notes"},
            ],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["fill"]["queued_cells"] == 4  # the manual-only column is not sent to the model
    matrix = client.get(f"/api/v1/matrices/{body['id']}").json()
    cells = _cells(matrix)
    assert cells["objective"]["status"] == "found"
    assert cells["objective"]["value"] == ANSWERS["objective"]
    citation = cells["objective"]["citations"][0]
    assert citation["paper_id"] == paper_id and "SynthMol-9" in citation["text"]
    assert cells["custom_reported_accuracy"]["status"] == "found"
    assert cells["limitations"]["status"] == "not_reported"
    assert cells["limitations"]["value"] == "Not reported"
    assert (
        cells["custom_my_notes"]["status"] == "manual" and cells["custom_my_notes"]["value"] is None
    )
    calls = len(llm.requests)

    edited = client.patch(
        f"/api/v1/matrices/{body['id']}/cells/{cells['objective']['id']}",
        json={"value": "Molecule classification (my wording)"},
    )
    assert edited.json()["status"] == "manual"
    # Refilling only touches pending/error cells, and results come from the cache.
    again = client.post(f"/api/v1/matrices/{body['id']}/fill", json={}).json()
    assert again == {"queued_cells": 0, "job": None}
    regen = client.post(f"/api/v1/matrices/{body['id']}/fill", json={"regenerate": True}).json()
    assert regen["queued_cells"] == 3 and regen["job"]["status"] == "completed"
    assert len(llm.requests) > calls
    cells = _cells(client.get(f"/api/v1/matrices/{body['id']}").json())
    assert cells["objective"]["value"] == "Molecule classification (my wording)"

    csv = client.get(f"/api/v1/matrices/{body['id']}/export?format=csv")
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    text = csv.content.decode("utf-8-sig")
    assert "Molecule classification (my wording) (edited)" in text
    assert "SynthMol-9 (nine thousand molecules). [p. 1]" in text and "Not reported" in text
    xlsx = client.get(f"/api/v1/matrices/{body['id']}/export?format=xlsx")
    book = openpyxl.load_workbook(io.BytesIO(xlsx.content))
    sheet = book.worksheets[0]
    assert sheet["A1"].value == "Paper" and sheet["A2"].value == "Graph Transformers for Molecules"
    assert book.sheetnames[1] == "About"
    pdf = client.get(f"/api/v1/matrices/{body['id']}/export?format=pdf")
    document = pymupdf.open(stream=pdf.content, filetype="pdf")
    assert "Molecule methods" in document[0].get_text()


def test_metadata_only_paper_is_not_reported(
    env: tuple[TestClient, Container, FakeProvider],
) -> None:
    client, container, llm = env
    from app.db.models import Paper
    from app.db.platform_models import LibraryItem

    me = client.get("/api/v1/auth/me").json()
    with container.session_factory() as session:
        paper = Paper(source="metadata", title="Abstract-only synthetic record", authors=[])
        session.add(paper)
        session.flush()
        session.add(LibraryItem(user_id=me["id"], paper_id=paper.id))
        session.commit()
        paper_id = str(paper.id)
    body = client.post(
        "/api/v1/matrices", json={"name": "M", "paper_ids": [paper_id], "columns": ["objective"]}
    ).json()
    cells = _cells(client.get(f"/api/v1/matrices/{body['id']}").json())
    assert cells["objective"]["status"] == "not_reported"
    assert llm.requests == []


def test_matrix_isolation_and_validation(
    env: tuple[TestClient, Container, FakeProvider],
) -> None:
    client, _container, _llm = env
    paper_id = _paper(client)
    body = client.post(
        "/api/v1/matrices",
        json={"name": "Private", "paper_ids": [paper_id], "columns": ["objective"], "fill": False},
    ).json()
    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/matrices/{body['id']}").status_code == 404
    assert other.get(f"/api/v1/matrices/{body['id']}/export").status_code == 404
    assert other.post(f"/api/v1/matrices/{body['id']}/fill", json={}).status_code == 404
    assert other.get("/api/v1/matrices").json() == []
    # Another user's paper cannot be put in a matrix.
    assert (
        other.post(
            "/api/v1/matrices",
            json={"name": "X", "paper_ids": [paper_id], "columns": ["objective"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/matrices", json={"name": "X", "paper_ids": [], "columns": ["nope"]}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/matrices/{body['id']}/columns", json={"preset": "objective"}
        ).status_code
        == 422
    )
