"""Knowledge graph (Cytoscape.js elements) and claim verification endpoints."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.core.errors import InvalidInputError
from app.services.platform import claims, graph

router = APIRouter(tags=["knowledge"], responses=ERRORS)

Verdict = Literal[
    "SUPPORTED",
    "PARTIALLY_SUPPORTED",
    "CONTRADICTED",
    "NOT_ENOUGH_EVIDENCE",
    "CITATION_NOT_FOUND",
    "CITATION_MISMATCH",
]


class BuildIn(BaseModel):
    workspace_id: uuid.UUID | None = None
    similarity: bool = True


class EdgeIn(BaseModel):
    source: uuid.UUID
    target: uuid.UUID
    edge_type: Literal[
        "cites",
        "extends",
        "contradicts",
        "related_to",
        "uses_dataset",
        "uses_method",
        "evaluated_with",
        "about",
    ]
    note: str | None = Field(default=None, max_length=500)


class ClaimTextIn(BaseModel):
    title: str = Field(default="Claim check", max_length=300)
    text: str | None = Field(default=None, min_length=30, max_length=400_000)
    document_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    resolve_external: bool = True


class ReviewIn(BaseModel):
    human_verdict: Verdict | None = None
    human_note: str | None = Field(default=None, max_length=2000)


@router.post("/graph/build", status_code=status.HTTP_202_ACCEPTED)
def build(body: BuildIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return graph(container).build(user.id, body.workspace_id, body.similarity)


@router.get("/graph")
def get_graph(
    container: ContainerDep,
    user: UserDep,
    workspace_id: uuid.UUID | None = None,
    node_types: Annotated[list[str] | None, Query(max_length=10)] = None,
    edge_types: Annotated[list[str] | None, Query(max_length=12)] = None,
    verified_only: bool = False,
    paper_ids: Annotated[list[uuid.UUID] | None, Query(max_length=50)] = None,
) -> dict[str, Any]:
    return graph(container).graph(
        user.id, workspace_id, node_types, edge_types, verified_only, paper_ids
    )


@router.get("/graph/search")
def search(
    q: str, container: ContainerDep, user: UserDep, workspace_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    return graph(container).search(user.id, q, workspace_id)


@router.get("/graph/path")
def path(
    source: uuid.UUID, target: uuid.UUID, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return graph(container).path(user.id, source, target)


@router.get("/graph/nodes/{node_id}")
def node(node_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return graph(container).node(user.id, node_id)


@router.post("/graph/edges", status_code=status.HTTP_201_CREATED)
def add_edge(body: EdgeIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return graph(container).add_edge(user.id, body.source, body.target, body.edge_type, body.note)


@router.delete("/graph/edges/{edge_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_edge(edge_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    graph(container).delete_edge(user.id, edge_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/claims/reports", status_code=status.HTTP_202_ACCEPTED)
def create_report(body: ClaimTextIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return claims(container).create(
        user.id,
        body.title,
        body.text,
        body.document_id,
        None,
        body.project_id,
        body.workspace_id,
        body.resolve_external,
    )


@router.post("/claims/reports/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_report(
    container: ContainerDep,
    user: AIUserDep,
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form(max_length=300)] = "Claim check",
    project_id: Annotated[uuid.UUID | None, Form()] = None,
    workspace_id: Annotated[uuid.UUID | None, Form()] = None,
    resolve_external: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    data = await file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise InvalidInputError("File is larger than 20 MB")
    return claims(container).create(
        user.id,
        title,
        None,
        None,
        (file.filename or "upload", data),
        project_id,
        workspace_id,
        resolve_external,
    )


@router.get("/claims/reports")
def list_reports(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    return claims(container).list_reports(user.id, project_id, workspace_id)


@router.get("/claims/reports/{report_id}")
def get_report(report_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return claims(container).get(user.id, report_id)


@router.get("/claims/reports/{report_id}/export")
def export_report(report_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    return Response(
        claims(container).export_csv(user.id, report_id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="claim-report-{report_id}.csv"'},
    )


@router.delete("/claims/reports/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(report_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    claims(container).delete(user.id, report_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/claims/items/{item_id}")
def review(
    item_id: uuid.UUID, body: ReviewIn, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return claims(container).review(user.id, item_id, body.human_verdict, body.human_note)
