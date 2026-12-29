"""Alerts on real PostgreSQL against a mocked OpenAlex: new works become one notification each
(deduplicated across alerts and runs), old ones are ignored, digests go out only to users who
opted in, and alerts are private to their owner."""

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.services.alerts import AlertService, Mailer
from app.services.platform import alerts
from tests.discovery_fixtures import OPENALEX_OTHER, OPENALEX_WORK, json_response
from tests.fakes import sign_in
from tests.test_discovery_integration import Env, _env

pytestmark = pytest.mark.integration

TODAY = datetime.now(UTC).date().isoformat()


def _recent() -> dict[str, Any]:
    work = copy.deepcopy(OPENALEX_WORK)
    work.update(publication_year=datetime.now(UTC).year, publication_date=TODAY)
    return work


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "api.openalex.org" and request.url.path == "/works":
        return json_response({"meta": {"count": 2}, "results": [_recent(), OPENALEX_OTHER]})
    if request.url.host == "api.openalex.org" and request.url.path.startswith("/authors"):
        return json_response(
            {"results": [{"id": "https://openalex.org/A1", "display_name": "Ada Lovelace"}]}
        )
    return httpx.Response(404)


class FakeMailer(Mailer):
    def __init__(self) -> None:
        super().__init__(None)
        self.sent: list[tuple[str, str, str]] = []

    @property
    def configured(self) -> bool:
        return True

    def send(self, to: str, subject: str, body: str) -> bool:
        self.sent.append((to, subject, body))
        return True

    def close(self) -> None:
        return None


@pytest.fixture
def env(sessions: sessionmaker[Session], database_url: str, tmp_path: Path) -> Iterator[Env]:
    yield from _env(sessions, database_url, tmp_path, handler)


def test_alerts_create_deduplicated_notifications(env: Env) -> None:
    client = env.client
    topic = client.post("/api/v1/alerts", json={"kind": "topic", "value": "graph attention"})
    assert topic.status_code == 201
    assert (
        client.post(
            "/api/v1/alerts", json={"kind": "topic", "value": "graph  attention"}
        ).status_code
        == 409
    )
    client.post("/api/v1/alerts", json={"kind": "keyword", "value": "protein folding"})

    first = client.post("/api/v1/alerts/check").json()
    assert first == {"checked": 2, "new_notifications": 1, "errors": []}
    notes = client.get("/api/v1/notifications").json()
    assert notes["unread"] == 1
    item = notes["items"][0]
    assert "Graph Attention for Synthetic Protein Folding" in item["title"]
    assert item["payload"]["paper"]["year"] == datetime.now(UTC).year
    assert client.post("/api/v1/alerts/check").json()["new_notifications"] == 0

    assert client.post("/api/v1/notifications/read", json={}).json() == {"updated": 1}
    assert client.get("/api/v1/notifications?unread_only=true").json()["items"] == []

    paused = client.patch(f"/api/v1/alerts/{topic.json()['id']}", json={"active": False})
    assert paused.json()["active"] is False
    assert client.post("/api/v1/alerts/check").json()["checked"] == 1

    other = TestClient(client.app)
    sign_in(other, "other@example.test", "Other")
    assert other.get("/api/v1/notifications").json()["unread"] == 0
    assert other.delete(f"/api/v1/alerts/{topic.json()['id']}").status_code == 404
    assert (
        other.post(
            "/api/v1/alerts", json={"kind": "paper_citations", "value": "not a doi"}
        ).status_code
        == 422
    )


def test_digest_only_for_opted_in_users(env: Env) -> None:
    mailer = FakeMailer()
    service = alerts(env.container)
    digest = AlertService(
        env.container.session_factory, env.container.extras["discovery"], mailer, "http://slip.test"
    )
    env.client.post("/api/v1/alerts", json={"kind": "topic", "value": "graph attention"})
    service.check_all()
    assert digest.send_digests() == 0
    env.client.patch("/api/v1/auth/me", json={"preferences": {"email_notifications": True}})
    assert digest.send_digests() == 1
    _to, subject, body = mailer.sent[0]
    assert subject == "SLIP: 1 new research alert(s)"
    assert "http://slip.test/app/notifications" in body
    assert digest.send_digests() == 0
