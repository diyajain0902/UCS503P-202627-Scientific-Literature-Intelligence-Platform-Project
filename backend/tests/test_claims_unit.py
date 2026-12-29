"""Reference parsing and title-based resolution in claim verification (no database)."""

import uuid
from typing import Any

from app.core.errors import UpstreamError
from app.discovery.models import DiscoveryQuery
from app.services.claims import ClaimService, parse_reference_list


class _Discovery:
    def __init__(self, results: list[dict[str, Any]], status: str = "ok", fail: bool = False):
        self.results, self.status, self.fail = results, status, fail
        self.queries: list[DiscoveryQuery] = []

    def search(self, user_id: uuid.UUID, query: DiscoveryQuery, record: bool = True) -> Any:
        assert record is False  # claim checks must not fill the user's search history
        self.queries.append(query)
        if self.fail:
            raise UpstreamError("all sources down")
        return {"results": self.results, "sources": [{"name": "openalex", "status": self.status}]}


def _service(discovery: _Discovery) -> ClaimService:
    service = object.__new__(ClaimService)
    service._discovery = discovery
    return service


def _work(title: str) -> dict[str, Any]:
    return {"title": title, "year": 2017, "authors": ["A. Vaswani"], "ids": {"doi": "10.1/x"}}


def test_reference_title_skips_author_initials_and_venue() -> None:
    refs = parse_reference_list(
        "[1] Nobody, X. A paper that does not exist in any index. Journal of Nothing, 2031.\n"
        "[2] Smith, J. K. Deep nets for small cats. Proc. CVPR, 2019."
    )
    assert [r["title"] for r in refs] == [
        "A paper that does not exist in any index",
        "Deep nets for small cats",
    ]


def test_title_only_reference_resolves_externally_by_close_title() -> None:
    discovery = _Discovery([_work("Unrelated thing"), _work("Attention is all you need")])
    out = _service(discovery)._resolve_by_title("Attention Is All You Need.", uuid.uuid4())
    assert out["status"] == "external" and out["external"]["ids"] == {"doi": "10.1/x"}
    assert discovery.queries[0].mode == "title"


def test_title_not_found_only_when_a_source_answered() -> None:
    user = uuid.uuid4()
    missing = _service(_Discovery([_work("Something else entirely")]))
    assert missing._resolve_by_title("A paper that does not exist", user) == {
        "status": "not_found",
        "searched": ["openalex"],
    }
    # Sources failing must never be reported as "the citation does not exist".
    down = _service(_Discovery([], status="error"))
    assert down._resolve_by_title("A paper that does not exist", user)["status"] == "unresolved"
    raised = _service(_Discovery([], fail=True))
    assert raised._resolve_by_title("A paper that does not exist", user)["status"] == "unresolved"


def test_truncated_model_explanation_is_cut_to_whole_sentences() -> None:
    from app.services.claims import _whole_sentences

    assert _whole_sentences("It says so. The claim is supported by a") == "It says so."
    assert _whole_sentences("Complete sentence.") == "Complete sentence."
    assert _whole_sentences("no boundary at all") == "no boundary at all…"
