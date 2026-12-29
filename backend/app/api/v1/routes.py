"""Corpus, ingestion, and search endpoints."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response, status

from app.api.v1.deps import ERRORS, ContainerDep, UserDep, get_container
from app.api.v1.schemas import (
    ArxivImportRequest,
    JobOut,
    Page,
    PaperMetadataUpdate,
    PaperOut,
    SearchRequest,
    SearchResponse,
)
from app.core.errors import InvalidInputError
from app.services.corpus import PaperFilter

__all__ = ["ERRORS", "ContainerDep", "UserDep", "get_container", "router"]

router = APIRouter(responses=ERRORS)


@router.post(
    "/papers/arxiv",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["ingestion"],
    summary="Queue import of an arXiv paper (returns the in-flight job if one exists)",
)
def import_arxiv_paper(
    body: ArxivImportRequest, container: ContainerDep, response: Response, user: UserDep
) -> JobOut:
    job, created = container.ingestion.request_arxiv_import(body.arxiv_id, user.id)
    if created:
        container.runner.submit(job.id)
    else:
        response.status_code = status.HTTP_200_OK
    return JobOut.of(job)


@router.get("/jobs/{job_id}", response_model=JobOut, tags=["ingestion"])
def get_job(job_id: uuid.UUID, container: ContainerDep, user: UserDep) -> JobOut:
    return JobOut.of(container.corpus.get_job(job_id, user.id))


@router.get("/papers", response_model=Page[PaperOut], tags=["corpus"])
def list_papers(
    container: ContainerDep,
    user: UserDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    source: Annotated[Literal["arxiv", "upload", "metadata"] | None, Query()] = None,
    category: Annotated[str | None, Query(max_length=32)] = None,
    year: Annotated[int | None, Query(ge=1900, le=2100)] = None,
    q: Annotated[str | None, Query(max_length=200, description="title contains")] = None,
    author: Annotated[str | None, Query(max_length=200)] = None,
    venue: Annotated[str | None, Query(max_length=200)] = None,
    full_text: Annotated[bool | None, Query()] = None,
) -> Page[PaperOut]:
    filters = PaperFilter(
        source=source,
        category=category,
        year=year,
        title=q,
        user_id=user.id,
        author=author,
        venue=venue,
        has_full_text=full_text,
    )
    summaries, total = container.corpus.list_papers(limit, offset, filters)
    return Page[PaperOut](
        items=[PaperOut.of(s) for s in summaries], total=total, limit=limit, offset=offset
    )


@router.get("/papers/{paper_id}", response_model=PaperOut, tags=["corpus"])
def get_paper(paper_id: uuid.UUID, container: ContainerDep, user: UserDep) -> PaperOut:
    return PaperOut.of(container.corpus.get_paper(paper_id, user.id))


@router.patch(
    "/papers/{paper_id}",
    response_model=PaperOut,
    tags=["corpus"],
    summary="Edit title, authors, or abstract on an uploaded paper",
)
def update_paper(
    paper_id: uuid.UUID, body: PaperMetadataUpdate, container: ContainerDep, user: UserDep
) -> PaperOut:
    summary = container.corpus.update_metadata(
        paper_id, title=body.title, authors=body.authors, abstract=body.abstract, user_id=user.id
    )
    return PaperOut.of(summary)


@router.post("/search", response_model=SearchResponse, tags=["search"])
def search(body: SearchRequest, container: ContainerDep, user: UserDep) -> SearchResponse:
    settings = container.settings
    if len(body.query) > settings.search_max_query_chars:
        raise InvalidInputError(
            f"query must be at most {settings.search_max_query_chars} characters"
        )
    top_k = body.top_k or settings.search_default_top_k
    container.search.validate(body.query, top_k)
    result = container.search.search(
        body.query,
        top_k,
        body.paper_ids,
        search_mode=body.search_mode,
        allowed_paper_ids=container.access.paper_ids(user.id),
    )
    return SearchResponse.of(body.query, top_k, result)
