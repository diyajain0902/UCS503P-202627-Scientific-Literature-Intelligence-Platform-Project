"""UNDERSTAND / INNOVATE endpoints: methodology, evidence analysis, trends and research gaps.

Long analyses run as background jobs (``/background-jobs/{id}``); the response names the job and
the analysis or report it will fill.
"""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.services.platform import research

router = APIRouter(tags=["research"], responses=ERRORS)


class Scope(BaseModel):
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None


class CompareIn(Scope):
    paper_ids: list[uuid.UUID] = Field(min_length=2, max_length=12)
    title: str | None = Field(default=None, max_length=300)


class EvidenceIn(Scope):
    question: str = Field(min_length=5, max_length=500)
    paper_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)


class TrendsIn(Scope):
    topic: str | None = Field(default=None, max_length=300)
    include_external: bool = True
    save: bool = False


class GapsIn(Scope):
    topic: str = Field(min_length=3, max_length=300)
    paper_ids: list[uuid.UUID] = Field(min_length=2, max_length=30)
    title: str | None = Field(default=None, max_length=300)


class GapReview(BaseModel):
    decision: Literal["accepted", "rejected"] | None


@router.post("/papers/{paper_id}/methodology")
def methodology(paper_id: uuid.UUID, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return research(container).methodology(user.id, paper_id)


@router.post("/research/methodology-comparisons", status_code=status.HTTP_202_ACCEPTED)
def compare(body: CompareIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return research(container).compare_methodologies(
        user.id, body.paper_ids, body.title, body.project_id, body.workspace_id
    )


@router.post("/research/evidence", status_code=status.HTTP_202_ACCEPTED)
def evidence(body: EvidenceIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return research(container).evidence_analysis(
        user.id, body.question, body.paper_ids, body.project_id, body.workspace_id
    )


@router.post("/research/trends")
def trends(body: TrendsIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    service = research(container)
    if body.save:
        return service.save_trends(user.id, body.topic, body.project_id, body.workspace_id)
    return service.trends(
        user.id, body.topic, body.project_id, body.workspace_id, body.include_external
    )


@router.get("/research/analyses")
def list_analyses(
    container: ContainerDep,
    user: UserDep,
    kind: Annotated[
        Literal["methodology_comparison", "evidence", "trends", "quality_check"] | None, Query()
    ] = None,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    return research(container).list_analyses(user.id, kind, project_id, workspace_id)


@router.get("/research/analyses/{analysis_id}")
def get_analysis(analysis_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return research(container).get_analysis(user.id, analysis_id)


@router.delete("/research/analyses/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_analysis(analysis_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    research(container).delete_analysis(user.id, analysis_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/research/gaps", status_code=status.HTTP_202_ACCEPTED)
def gaps(body: GapsIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return research(container).gap_analysis(
        user.id, body.topic, body.paper_ids, body.title, body.project_id, body.workspace_id
    )


@router.get("/research/gap-reports")
def gap_reports(
    container: ContainerDep, user: UserDep, project_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    return research(container).list_gap_reports(user.id, project_id)


@router.get("/research/gap-reports/{report_id}")
def gap_report(report_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return research(container).get_gap_report(user.id, report_id)


@router.patch("/research/gaps/{gap_id}")
def review_gap(
    gap_id: uuid.UUID, body: GapReview, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return research(container).review_gap(user.id, gap_id, body.decision)


@router.post("/research/gaps/{gap_id}/related-work")
def related_work(gap_id: uuid.UUID, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return research(container).related_work_for_gap(user.id, gap_id)
