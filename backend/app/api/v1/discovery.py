"""DISCOVER endpoints: multi-source search, citation exploration, recommendations, import,
saved searches and history. Provider calls happen on the server; the UI never talks to providers.
"""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.discovery.models import DiscoveryQuery
from app.discovery.service import query_filters
from app.services.platform import discovery

router = APIRouter(prefix="/discover", tags=["discover"], responses={**ERRORS, 409: ERRORS[404]})

Mode = Literal["all", "keywords", "title", "author", "doi"]
Sort = Literal["relevance", "citations", "date"]
PubType = Literal["article", "conference", "review", "preprint", "book"]


class SearchIn(BaseModel):
    text: str = Field(default="", max_length=500)
    mode: Mode = "all"
    year_from: int | None = Field(default=None, ge=1600, le=2100)
    year_to: int | None = Field(default=None, ge=1600, le=2100)
    venue: str | None = Field(default=None, max_length=200)
    field: str | None = Field(default=None, max_length=200)
    publication_type: PubType | None = None
    open_access: bool = False
    min_citations: int | None = Field(default=None, ge=0, le=1_000_000)
    author: str | None = Field(default=None, max_length=200)
    must_mention: list[Annotated[str, Field(max_length=80)]] = Field(default=[], max_length=10)
    sort: Sort = "relevance"
    page: int = Field(default=1, ge=1, le=50)
    page_size: int = Field(default=10, ge=1, le=50)
    sources: list[str] | None = Field(default=None, max_length=10)

    def to_query(self) -> DiscoveryQuery:
        return DiscoveryQuery(
            text=self.text.strip(),
            mode=self.mode,
            year_from=self.year_from,
            year_to=self.year_to,
            venue=self.venue,
            field=self.field,
            publication_type=self.publication_type,
            open_access=self.open_access,
            min_citations=self.min_citations,
            author=self.author,
            must_mention=tuple(t.strip() for t in self.must_mention if t.strip()),
            sort=self.sort,
            page=self.page,
            page_size=self.page_size,
        )


Ids = dict[
    Literal["doi", "arxiv", "pmid", "pmcid", "s2", "openalex", "core"],
    Annotated[str, Field(max_length=200)],
]


def _ids(ids: Ids) -> dict[str, str]:
    return {str(k): v for k, v in ids.items()}


class ImportIn(BaseModel):
    ids: Ids


class ExploreIn(BaseModel):
    relation: Literal["references", "citations", "related", "author", "recent_citations"]
    paper_id: uuid.UUID | None = None
    ids: Ids = Field(default_factory=dict)
    author: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=20, ge=1, le=50)
    since_year: int | None = Field(default=None, ge=1600, le=2100)


class FeedbackIn(BaseModel):
    action: Literal["saved", "dismissed", "relevant", "irrelevant"]
    paper: dict[str, Any]


class InterestIn(BaseModel):
    label: str = Field(min_length=2, max_length=200)
    weight: float = Field(default=1.0, ge=0.1, le=5.0)


class SavedSearchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    search: SearchIn


@router.get("/sources")
def sources(container: ContainerDep, user: UserDep) -> list[dict[str, Any]]:
    return discovery(container).sources()


@router.post("/search")
def search(body: SearchIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return discovery(container).search(user.id, body.to_query(), body.sources)


@router.get("/suggest")
def suggest(
    container: ContainerDep, user: UserDep, q: Annotated[str, Query(max_length=200)] = ""
) -> list[str]:
    return discovery(container).suggestions(q)


@router.post("/lookup")
def lookup(body: ImportIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any] | None:
    found = discovery(container).lookup(_ids(body.ids))
    return found.as_dict() if found else None


@router.post("/import", status_code=status.HTTP_201_CREATED)
def import_paper(body: ImportIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    result = discovery(container).import_paper(user.id, _ids(body.ids))
    if result["kind"] == "ingestion_job" and result["created"]:
        container.runner.submit(uuid.UUID(result["job_id"]))
    return result


@router.post("/papers/{paper_id}/enrich")
def enrich(paper_id: uuid.UUID, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return discovery(container).enrich(user.id, paper_id)


@router.post("/explore")
def explore(body: ExploreIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return discovery(container).explore(
        user.id,
        body.relation,
        body.paper_id,
        _ids(body.ids),
        body.author,
        body.limit,
        body.since_year,
    )


@router.get("/recommendations")
def recommendations(
    container: ContainerDep, user: AIUserDep, limit: Annotated[int, Query(ge=1, le=50)] = 20
) -> dict[str, Any]:
    return discovery(container).recommendations(user.id, limit)


@router.post("/feedback", status_code=status.HTTP_204_NO_CONTENT)
def feedback(body: FeedbackIn, container: ContainerDep, user: UserDep) -> Response:
    discovery(container).feedback(user.id, body.paper, body.action)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/feedback")
def feedback_list(
    container: ContainerDep, user: UserDep, action: str | None = None
) -> list[dict[str, Any]]:
    return discovery(container).feedback_list(user.id, action)


@router.get("/interests")
def interests(container: ContainerDep, user: UserDep) -> list[dict[str, Any]]:
    return discovery(container).interests(user.id)


@router.post("/interests", status_code=status.HTTP_201_CREATED)
def add_interest(body: InterestIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return discovery(container).add_interest(user.id, body.label, body.weight)


@router.delete("/interests/{interest_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_interest(interest_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    discovery(container).remove_interest(user.id, interest_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/saved-searches")
def saved_searches(container: ContainerDep, user: UserDep) -> list[dict[str, Any]]:
    return discovery(container).saved_searches(user.id)


@router.post("/saved-searches", status_code=status.HTTP_201_CREATED)
def save_search(body: SavedSearchIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return discovery(container).save_search(user.id, body.name, body.search.to_query())


@router.post("/saved-searches/{saved_id}/run")
def run_saved_search(
    saved_id: uuid.UUID, container: ContainerDep, user: AIUserDep
) -> dict[str, Any]:
    service = discovery(container)
    name, query = service.saved_search(user.id, saved_id)
    result = service.search(user.id, query)
    result["saved_search"] = {"id": str(saved_id), "name": name, "filters": query_filters(query)}
    return result


@router.delete("/saved-searches/{saved_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_saved_search(saved_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    discovery(container).delete_saved_search(user.id, saved_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/history")
def history(
    container: ContainerDep, user: UserDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[dict[str, Any]]:
    return discovery(container).history(user.id, limit)


@router.delete("/history")
def clear_history(container: ContainerDep, user: UserDep) -> dict[str, int]:
    return {"deleted": discovery(container).clear_history(user.id)}
