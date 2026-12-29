"""Authentication, authorisation, tenant isolation and workspace RBAC on real PostgreSQL.

All accounts and papers are synthetic. Each test uses fresh accounts through the HTTP API.
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.container import Container
from app.core.config import Settings
from app.core.security import hash_password, hash_token, verify_password
from app.db.platform_models import AuthSession, LibraryItem
from app.ingestion.chunking import ChunkingConfig
from app.main import create_app
from tests.fakes import (
    TEST_PASSWORD,
    FakeArxiv,
    bearer,
    make_pdf,
    make_test_container,
    synthetic_metadata,
)

pytestmark = pytest.mark.integration


@dataclass
class Env:
    client: TestClient
    container: Container
    sessions: sessionmaker[Session]


@pytest.fixture
def env(sessions: sessionmaker[Session], database_url: str, tmp_path: Path) -> Iterator[Env]:
    settings = Settings(database_url=database_url, ollama_base_url="http://127.0.0.1:1")
    arxiv = FakeArxiv()
    arxiv.add(
        synthetic_metadata("2101.00001", title="Graph Transformers"),
        make_pdf(["Graph transformers apply attention over nodes of a graph. " * 5]),
    )
    container = make_test_container(
        settings, sessions, tmp_path / "s", arxiv=arxiv, chunking=ChunkingConfig(32, 4)
    )
    with TestClient(create_app(container=container)) as client:
        yield Env(client, container, sessions)
    container.close()


def _register(env: Env, email: str, name: str = "User") -> str:
    response = env.client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": TEST_PASSWORD, "display_name": name},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


def _upload(env: Env, token: str, text: str, name: str = "p.pdf") -> str:
    response = env.client.post(
        "/api/v1/papers/upload",
        files={"file": (name, make_pdf([text * 4]), "application/pdf")},
        headers=bearer(token),
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = env.client.get(f"/api/v1/jobs/{job_id}", headers=bearer(token)).json()
        if job["state"] == "ready":
            return str(job["paper_id"])
        assert job["state"] != "failed", job
        time.sleep(0.05)
    raise AssertionError("upload did not finish")


# ---- passwords and sessions --------------------------------------------------------------------


def test_password_hash_is_salted_scrypt_and_verifies() -> None:
    first, second = hash_password("a long passphrase"), hash_password("a long passphrase")
    assert first != second and first.startswith("scrypt$")
    assert verify_password("a long passphrase", first)
    assert not verify_password("another passphrase", first)
    assert not verify_password("x", "not-a-hash")


def test_unauthenticated_requests_are_rejected(env: Env) -> None:
    for method, path in [
        ("GET", "/api/v1/papers"),
        ("POST", "/api/v1/search"),
        ("GET", "/api/v1/projects"),
        ("GET", "/api/v1/stats"),
    ]:
        response = env.client.request(method, path, json={"query": "x"})
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "unauthenticated"
    assert env.client.get("/api/v1/health").status_code == 200


def test_register_login_logout_and_session_token_is_hashed(env: Env) -> None:
    token = _register(env, "alice@example.test", "Alice")
    with env.sessions() as session:
        stored = session.scalars(select(AuthSession.token_hash)).all()
    assert hash_token(token) in stored and token not in stored
    assert env.client.get("/api/v1/auth/me", headers=bearer(token)).json()["email"] == (
        "alice@example.test"
    )
    duplicate = env.client.post(
        "/api/v1/auth/register",
        json={"email": "ALICE@example.test", "password": TEST_PASSWORD, "display_name": "A"},
    )
    assert duplicate.status_code == 409
    wrong = env.client.post(
        "/api/v1/auth/login", json={"email": "alice@example.test", "password": "wrong-password!"}
    )
    unknown = env.client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.test", "password": "wrong-password!"}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert env.client.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 204
    assert env.client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_weak_password_rejected(env: Env) -> None:
    response = env.client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.test", "password": "short", "display_name": "Bob"},
    )
    assert response.status_code == 422


def test_cookie_session_requires_csrf_header_for_unsafe_methods(env: Env) -> None:
    _register(env, "carol@example.test")
    # TestClient keeps the HttpOnly cookie set by /register.
    assert env.client.get("/api/v1/projects").status_code == 200
    blocked = env.client.post("/api/v1/projects", json={"name": "P"})
    assert blocked.status_code == 403
    allowed = env.client.post("/api/v1/projects", json={"name": "P"}, headers={"X-SLIP-CSRF": "1"})
    assert allowed.status_code == 201


def test_password_change_ends_other_sessions(env: Env) -> None:
    first = _register(env, "dave@example.test")
    login = env.client.post(
        "/api/v1/auth/login", json={"email": "dave@example.test", "password": TEST_PASSWORD}
    )
    second = login.json()["token"]
    response = env.client.post(
        "/api/v1/auth/password",
        json={"current_password": TEST_PASSWORD, "new_password": "a different passphrase"},
        headers=bearer(first),
    )
    assert response.status_code == 204
    assert env.client.get("/api/v1/auth/me", headers=bearer(first)).status_code == 200
    assert env.client.get("/api/v1/auth/me", headers=bearer(second)).status_code == 401


def test_login_is_rate_limited(env: Env) -> None:
    statuses = [
        env.client.post(
            "/api/v1/auth/login", json={"email": "x@example.test", "password": "nope-nope-nope"}
        ).status_code
        for _ in range(env.container.settings.auth_rate_limit_per_minute + 2)
    ]
    assert statuses[-1] == 429


# ---- isolation ---------------------------------------------------------------------------------


def test_first_account_adopts_legacy_corpus(env: Env) -> None:
    from app.db.models import Paper

    with env.sessions() as session:
        legacy = Paper(source="upload", title="Legacy paper", authors=[], categories=[])
        session.add(legacy)
        session.commit()
        legacy_id = legacy.id
    first = _register(env, "first@example.test")
    second = _register(env, "second@example.test")
    titles = [
        p["title"] for p in env.client.get("/api/v1/papers", headers=bearer(first)).json()["items"]
    ]
    assert "Legacy paper" in titles
    assert env.client.get(f"/api/v1/papers/{legacy_id}", headers=bearer(second)).status_code == 404


def test_users_cannot_see_each_others_papers_search_or_pdfs(env: Env) -> None:
    alice = _register(env, "alice2@example.test")
    bob = _register(env, "bob2@example.test")
    paper_id = _upload(env, alice, "Confidential unpublished results on quantum annealing. ")

    assert env.client.get(f"/api/v1/papers/{paper_id}", headers=bearer(alice)).status_code == 200
    assert env.client.get(f"/api/v1/papers/{paper_id}", headers=bearer(bob)).status_code == 404
    assert env.client.get(f"/api/v1/papers/{paper_id}/pdf", headers=bearer(bob)).status_code == 404
    pdf = env.client.get(f"/api/v1/papers/{paper_id}/pdf", headers=bearer(alice))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert env.client.get("/api/v1/papers", headers=bearer(bob)).json()["total"] == 0
    hits = env.client.post(
        "/api/v1/search", json={"query": "quantum annealing"}, headers=bearer(bob)
    ).json()["results"]
    assert hits == []
    # Naming the paper explicitly does not bypass the boundary either.
    forced = env.client.post(
        "/api/v1/search",
        json={"query": "quantum annealing", "paper_ids": [paper_id]},
        headers=bearer(bob),
    ).json()["results"]
    assert forced == []
    assert env.client.delete(f"/api/v1/papers/{paper_id}", headers=bearer(bob)).status_code == 404
    summary = env.client.post(f"/api/v1/papers/{paper_id}/summary", headers=bearer(bob))
    assert summary.status_code == 404


def test_shared_paper_survives_one_users_removal(env: Env) -> None:
    alice = _register(env, "alice3@example.test")
    bob = _register(env, "bob3@example.test")
    first = env.client.post(
        "/api/v1/papers/arxiv", json={"arxiv_id": "2101.00001"}, headers=bearer(alice)
    )
    second = env.client.post(
        "/api/v1/papers/arxiv", json={"arxiv_id": "2101.00001"}, headers=bearer(bob)
    )
    assert first.status_code in (200, 202) and second.status_code in (200, 202)
    deadline = time.monotonic() + 30
    paper_id = None
    while time.monotonic() < deadline and paper_id is None:
        for token in (alice, bob):
            jobs = env.client.get("/api/v1/jobs", headers=bearer(token)).json()
            if jobs and all(j["state"] == "ready" for j in jobs):
                paper_id = jobs[0]["paper_id"]
        time.sleep(0.05)
    # If the second request arrived after the first job finished it ran its own job; either way
    # both users end with the same single paper.
    for token in (alice, bob):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            items = env.client.get("/api/v1/papers", headers=bearer(token)).json()["items"]
            if items:
                break
            time.sleep(0.05)
        assert [p["title"] for p in items] == ["Graph Transformers"]
    paper_id = items[0]["id"]
    assert env.client.delete(f"/api/v1/papers/{paper_id}", headers=bearer(alice)).status_code == 204
    assert env.client.get(f"/api/v1/papers/{paper_id}", headers=bearer(alice)).status_code == 404
    assert env.client.get(f"/api/v1/papers/{paper_id}", headers=bearer(bob)).status_code == 200


def test_history_is_private(env: Env) -> None:
    alice = _register(env, "alice4@example.test")
    bob = _register(env, "bob4@example.test")
    _upload(env, alice, "Sparse attention reduces memory for long documents. ")
    answer = env.client.post(
        "/api/v1/qa", json={"question": "What reduces memory?"}, headers=bearer(alice)
    ).json()
    assert env.client.get("/api/v1/qa", headers=bearer(bob)).json()["total"] == 0
    assert env.client.get(f"/api/v1/qa/{answer['id']}", headers=bearer(bob)).status_code == 404
    assert env.client.get(f"/api/v1/qa/{answer['id']}", headers=bearer(alice)).status_code == 200


def test_personal_projects_notes_and_tasks_are_private(env: Env) -> None:
    alice = _register(env, "alice5@example.test")
    bob = _register(env, "bob5@example.test")
    project = env.client.post(
        "/api/v1/projects", json={"name": "Secret"}, headers=bearer(alice)
    ).json()
    note = env.client.post(
        "/api/v1/notes", json={"title": "N", "project_id": project["id"]}, headers=bearer(alice)
    ).json()
    assert (
        env.client.get(f"/api/v1/projects/{project['id']}", headers=bearer(bob)).status_code == 404
    )
    assert env.client.get("/api/v1/projects", headers=bearer(bob)).json() == []
    patch = env.client.patch(
        f"/api/v1/notes/{note['id']}", json={"version": 1, "body": "x"}, headers=bearer(bob)
    )
    assert patch.status_code == 404
    assert (
        env.client.post(
            "/api/v1/tasks", json={"title": "T", "project_id": project["id"]}, headers=bearer(bob)
        ).status_code
        == 404
    )


# ---- workspaces --------------------------------------------------------------------------------


def _workspace_with(env: Env, owner: str, member: str, member_email: str, role: str) -> str:
    workspace = env.client.post(
        "/api/v1/workspaces", json={"name": "Lab"}, headers=bearer(owner)
    ).json()
    invite = env.client.post(
        f"/api/v1/workspaces/{workspace['id']}/invitations",
        json={"email": member_email, "role": role},
        headers=bearer(owner),
    )
    assert invite.status_code == 201, invite.text
    accepted = env.client.post(
        "/api/v1/invitations/accept", json={"token": invite.json()["token"]}, headers=bearer(member)
    )
    assert accepted.status_code == 200, accepted.text
    return str(workspace["id"])


def test_invitation_bound_to_email_single_use_and_revocable(env: Env) -> None:
    owner = _register(env, "owner@example.test")
    invitee = _register(env, "invitee@example.test")
    stranger = _register(env, "stranger@example.test")
    workspace = env.client.post(
        "/api/v1/workspaces", json={"name": "Lab"}, headers=bearer(owner)
    ).json()
    invite = env.client.post(
        f"/api/v1/workspaces/{workspace['id']}/invitations",
        json={"email": "invitee@example.test", "role": "viewer"},
        headers=bearer(owner),
    ).json()
    wrong = env.client.post(
        "/api/v1/invitations/accept", json={"token": invite["token"]}, headers=bearer(stranger)
    )
    assert wrong.status_code == 403
    ok = env.client.post(
        "/api/v1/invitations/accept", json={"token": invite["token"]}, headers=bearer(invitee)
    )
    assert ok.status_code == 200 and ok.json()["role"] == "viewer"
    again = env.client.post(
        "/api/v1/invitations/accept", json={"token": invite["token"]}, headers=bearer(invitee)
    )
    assert again.status_code == 409
    second = env.client.post(
        f"/api/v1/workspaces/{workspace['id']}/invitations",
        json={"email": "late@example.test", "role": "editor"},
        headers=bearer(owner),
    ).json()
    revoke = env.client.delete(
        f"/api/v1/workspaces/{workspace['id']}/invitations/{second['id']}", headers=bearer(owner)
    )
    assert revoke.status_code == 204
    late = _register(env, "late@example.test")
    assert (
        env.client.post(
            "/api/v1/invitations/accept", json={"token": second["token"]}, headers=bearer(late)
        ).status_code
        == 409
    )


def test_viewer_cannot_modify_and_editor_can(env: Env) -> None:
    owner = _register(env, "o2@example.test")
    viewer = _register(env, "v2@example.test")
    editor = _register(env, "e2@example.test")
    ws = _workspace_with(env, owner, viewer, "v2@example.test", "viewer")
    invite = env.client.post(
        f"/api/v1/workspaces/{ws}/invitations",
        json={"email": "e2@example.test", "role": "editor"},
        headers=bearer(owner),
    ).json()
    env.client.post(
        "/api/v1/invitations/accept", json={"token": invite["token"]}, headers=bearer(editor)
    )
    paper_id = _upload(env, owner, "Federated learning for medical image segmentation. ")
    assert (
        env.client.post(
            f"/api/v1/workspaces/{ws}/papers", json={"paper_ids": [paper_id]}, headers=bearer(owner)
        ).status_code
        == 200
    )
    # Members can read the shared paper and its PDF.
    assert (
        env.client.get(f"/api/v1/papers/{paper_id}/pdf", headers=bearer(viewer)).status_code == 200
    )
    # Viewer: no writes.
    for method, path, body in [
        ("POST", "/api/v1/projects", {"name": "X", "workspace_id": ws}),
        ("POST", "/api/v1/notes", {"title": "X", "workspace_id": ws}),
        ("POST", "/api/v1/tasks", {"title": "X", "workspace_id": ws}),
        (
            "POST",
            "/api/v1/annotations",
            {"paper_id": paper_id, "kind": "comment", "page": 1, "body": "x", "workspace_id": ws},
        ),
        ("POST", f"/api/v1/workspaces/{ws}/invitations", {"email": "z@example.test"}),
    ]:
        response = env.client.request(method, path, json=body, headers=bearer(viewer))
        assert response.status_code == 403, (path, response.text)
    # Editor: may create shared content.
    project = env.client.post(
        "/api/v1/projects", json={"name": "Shared", "workspace_id": ws}, headers=bearer(editor)
    )
    assert project.status_code == 201
    comment = env.client.post(
        "/api/v1/annotations",
        json={
            "paper_id": paper_id,
            "kind": "comment",
            "page": 1,
            "body": "Check @o2",
            "workspace_id": ws,
        },
        headers=bearer(editor),
    )
    assert comment.status_code == 201
    # Viewer sees shared content.
    assert [
        p["name"] for p in env.client.get("/api/v1/projects", headers=bearer(viewer)).json()
    ] == ["Shared"]
    shared = env.client.get(f"/api/v1/annotations?workspace_id={ws}", headers=bearer(viewer)).json()
    assert len(shared) == 1 and shared[0]["mentions"]
    # Editor cannot manage members.
    members = env.client.get(f"/api/v1/workspaces/{ws}/members", headers=bearer(editor)).json()
    viewer_id = next(m["user_id"] for m in members if m["email"] == "v2@example.test")
    assert (
        env.client.delete(
            f"/api/v1/workspaces/{ws}/members/{viewer_id}", headers=bearer(editor)
        ).status_code
        == 403
    )
    # Owner removes the viewer: access to the workspace paper ends.
    assert (
        env.client.delete(
            f"/api/v1/workspaces/{ws}/members/{viewer_id}", headers=bearer(owner)
        ).status_code
        == 204
    )
    assert env.client.get(f"/api/v1/papers/{paper_id}", headers=bearer(viewer)).status_code == 404
    activity = env.client.get(
        f"/api/v1/workspace-activity?workspace_id={ws}", headers=bearer(owner)
    ).json()
    verbs = {a["verb"] for a in activity}
    assert {"member_joined", "paper_added", "project_created", "member_removed"} <= verbs


def test_workspace_isolation_between_workspaces(env: Env) -> None:
    a = _register(env, "wa@example.test")
    b = _register(env, "wb@example.test")
    ws_a = env.client.post("/api/v1/workspaces", json={"name": "A"}, headers=bearer(a)).json()
    assert env.client.get(f"/api/v1/workspaces/{ws_a['id']}", headers=bearer(b)).status_code == 404
    assert (
        env.client.get(
            f"/api/v1/workspace-activity?workspace_id={ws_a['id']}", headers=bearer(b)
        ).status_code
        == 404
    )
    assert (
        env.client.post(
            "/api/v1/projects", json={"name": "X", "workspace_id": ws_a["id"]}, headers=bearer(b)
        ).status_code
        == 404
    )


def test_note_optimistic_concurrency(env: Env) -> None:
    owner = _register(env, "n1@example.test")
    note = env.client.post(
        "/api/v1/notes", json={"title": "Draft", "body": "v1"}, headers=bearer(owner)
    ).json()
    first = env.client.patch(
        f"/api/v1/notes/{note['id']}", json={"version": 1, "body": "edit A"}, headers=bearer(owner)
    )
    assert first.status_code == 200 and first.json()["version"] == 2
    stale = env.client.patch(
        f"/api/v1/notes/{note['id']}", json={"version": 1, "body": "edit B"}, headers=bearer(owner)
    )
    assert stale.status_code == 409
    current = env.client.get("/api/v1/notes", headers=bearer(owner)).json()[0]
    assert current["body"] == "edit A"


def test_library_items_created_for_importer(env: Env) -> None:
    token = _register(env, "lib@example.test")
    paper_id = _upload(env, token, "Library test paper about protein folding. ")
    with env.sessions() as session:
        assert [str(p) for p in session.scalars(select(LibraryItem.paper_id))] == [paper_id]
