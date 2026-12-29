"""Literature matrix endpoints."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.services.matrix import presets
from app.services.platform import matrix

router = APIRouter(prefix="/matrices", tags=["matrix"], responses=ERRORS)


class CustomColumn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    instruction: str | None = Field(default=None, max_length=300)
    """Leave empty for a column that only people fill in."""


class MatrixCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    paper_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    columns: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=30)
    custom_columns: list[CustomColumn] = Field(default_factory=list, max_length=30)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    fill: bool = True


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class Papers(BaseModel):
    paper_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    fill: bool = True


class ColumnIn(BaseModel):
    preset: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=120)
    instruction: str | None = Field(default=None, max_length=300)
    fill: bool = True


class CellIn(BaseModel):
    value: str | None = Field(default=None, max_length=10000)


class FillIn(BaseModel):
    regenerate: bool = False
    row_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    column_ids: list[uuid.UUID] | None = Field(default=None, max_length=30)
    include_manual: bool = False


@router.get("/presets")
def list_presets(user: UserDep) -> list[dict[str, str]]:
    return presets()


@router.get("")
def list_matrices(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    return matrix(container).list_matrices(user.id, project_id, workspace_id)


@router.post("", status_code=status.HTTP_201_CREATED)
def create(body: MatrixCreate, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    service = matrix(container)
    out = service.create(
        user.id,
        body.name,
        body.paper_ids,
        body.columns,
        [c.model_dump() for c in body.custom_columns],
        body.project_id,
        body.workspace_id,
    )
    if body.fill and out["rows"]:
        out["fill"] = service.fill(user.id, uuid.UUID(out["id"]))
    return out


@router.get("/{matrix_id}")
def get(matrix_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return matrix(container).get(user.id, matrix_id)


@router.patch("/{matrix_id}")
def rename(
    matrix_id: uuid.UUID, body: Rename, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return matrix(container).rename(user.id, matrix_id, body.name)


@router.delete("/{matrix_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(matrix_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    matrix(container).delete(user.id, matrix_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{matrix_id}/papers")
def add_papers(
    matrix_id: uuid.UUID, body: Papers, container: ContainerDep, user: AIUserDep
) -> dict[str, Any]:
    service = matrix(container)
    out = service.add_papers(user.id, matrix_id, body.paper_ids)
    if body.fill:
        out["fill"] = service.fill(user.id, matrix_id)
    return out


@router.delete("/{matrix_id}/rows/{row_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_row(
    matrix_id: uuid.UUID, row_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    matrix(container).remove_row(user.id, matrix_id, row_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{matrix_id}/columns")
def add_column(
    matrix_id: uuid.UUID, body: ColumnIn, container: ContainerDep, user: AIUserDep
) -> dict[str, Any]:
    service = matrix(container)
    out = service.add_column(user.id, matrix_id, body.preset, body.label, body.instruction)
    if body.fill:
        out["fill"] = service.fill(user.id, matrix_id)
    return out


@router.delete("/{matrix_id}/columns/{column_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_column(
    matrix_id: uuid.UUID, column_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    matrix(container).remove_column(user.id, matrix_id, column_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{matrix_id}/cells/{cell_id}")
def set_cell(
    matrix_id: uuid.UUID, cell_id: uuid.UUID, body: CellIn, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return matrix(container).set_cell(user.id, matrix_id, cell_id, body.value)


@router.post("/{matrix_id}/fill")
def fill(
    matrix_id: uuid.UUID, body: FillIn, container: ContainerDep, user: AIUserDep
) -> dict[str, Any]:
    return matrix(container).fill(
        user.id, matrix_id, body.regenerate, body.row_ids, body.column_ids, body.include_manual
    )


@router.get("/{matrix_id}/export")
def export(
    matrix_id: uuid.UUID,
    container: ContainerDep,
    user: UserDep,
    format: Literal["csv", "xlsx", "pdf"] = "csv",
) -> Response:
    content, media, filename = matrix(container).export(user.id, matrix_id, format)
    return Response(
        content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
