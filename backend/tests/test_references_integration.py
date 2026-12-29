"""Reference manager through the HTTP API on real PostgreSQL (synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from tests.discovery_fixtures import DOI
from tests.fakes import sign_in
from tests.test_discovery_integration import Env, _env

pytestmark = pytest.mark.integration

BIB = """@article{dup, title={Graph Attention for Synthetic Protein Folding}, year={2023},
  author={Lovelace, Ada}, doi={10.1234/SYNTHETIC.2023.001}}
@book{fresh, title={A Book About Careful Citation}, author={Zed Zulu}, year={2010},
  publisher={Example Press}}
@misc{bad, author={No Title}}
"""


@pytest.fixture
def env(sessions: sessionmaker[Session], database_url: str, tmp_path: Path) -> Iterator[Env]:
    yield from _env(sessions, database_url, tmp_path)


def _paper(env: Env) -> str:
    response = env.client.post("/api/v1/discover/import", json={"ids": {"doi": DOI}})
    paper_id: str = response.json()["paper_id"]
    return paper_id


def test_reference_lifecycle(env: Env) -> None:
    c = env.client
    paper_id = _paper(env)
    made = c.post("/api/v1/references/from-papers", json={"paper_ids": [paper_id]}).json()
    assert len(made["created"]) == 1
    ref = made["created"][0]
    assert ref["doi"] == DOI and ref["journal"] == "Journal of Synthetic Biology"
    assert ref["citekey"] == "lovelace2023graph" and ref["paper_id"] == paper_id
    again = c.post("/api/v1/references/from-papers", json={"paper_ids": [paper_id]}).json()
    assert again["created"] == [] and again["skipped_duplicates"] == [paper_id]

    imported = c.post(
        "/api/v1/references/import",
        files={"file": ("refs.bib", BIB.encode(), "application/x-bibtex")},
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["format"] == "bibtex" and body["created"] == 1
    assert body["skipped_duplicates"] == ["Graph Attention for Synthetic Protein Folding"]
    assert len(body["errors"]) == 1

    bib = c.post("/api/v1/references/bibliography", json={"style": "apa"}).json()
    texts = [e["text"] for e in bib["entries"]]
    assert texts[0].startswith("Lovelace, A., & Turing, A. (2023).")
    assert texts[1] == "Zulu, Z. (2010). A Book About Careful Citation. Example Press."
    ieee = c.post("/api/v1/references/bibliography", json={"style": "ieee"}).json()
    assert ieee["entries"][0]["in_text"] == "[1]"

    exported = c.post("/api/v1/references/export", json={"format": "ris"})
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    assert exported.text.count("ER  - ") == 2

    # Forced duplicate (skip_duplicates off), then detection and merge.
    c.post(
        "/api/v1/references/import",
        data={"skip_duplicates": "false"},
        files={"file": ("refs.bib", BIB.encode(), "text/plain")},
    )
    groups = c.get("/api/v1/references/duplicates").json()
    assert len(groups) == 2
    group = next(g for g in groups if any(r["doi"] == DOI for r in g))
    keep = next(r for r in group if r["paper_id"])
    merged = c.post(
        "/api/v1/references/merge",
        json={
            "keep_id": keep["id"],
            "remove_ids": [r["id"] for r in group if r["id"] != keep["id"]],
        },
    )
    assert merged.status_code == 200
    assert len(c.get("/api/v1/references/duplicates").json()) == 1

    patched = c.patch(f"/api/v1/references/{keep['id']}", json={"pages": "1-9", "tags": ["core"]})
    assert patched.json()["pages"] == "1-9"
    assert [r["id"] for r in c.get("/api/v1/references?tag=core").json()] == [keep["id"]]


def test_references_are_private_and_project_scoped(env: Env) -> None:
    c = env.client
    project = c.post("/api/v1/projects", json={"name": "Thesis"}).json()
    ref = c.post(
        "/api/v1/references", json={"title": "Only in the project", "project_id": project["id"]}
    ).json()
    assert [r["id"] for r in c.get(f"/api/v1/references?project_id={project['id']}").json()] == [
        ref["id"]
    ]
    assert c.get("/api/v1/references").json() == []  # personal list excludes project refs
    other = TestClient(c.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get(f"/api/v1/references/{ref['id']}").status_code == 404
    assert other.get(f"/api/v1/references?project_id={project['id']}").status_code == 404
    assert (
        other.post(
            "/api/v1/references/export", json={"format": "bibtex", "ids": [ref["id"]]}
        ).status_code
        == 404
    )
    assert other.delete(f"/api/v1/references/{ref['id']}").status_code == 404
    paper_id = _paper(env)
    denied = other.post("/api/v1/references/from-papers", json={"paper_ids": [paper_id]})
    assert denied.status_code == 404
