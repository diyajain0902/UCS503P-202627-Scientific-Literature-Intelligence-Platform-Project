"""WRITE endpoints: documents (proposal, literature review, manuscript), generation, the writing
assistant, citation suggestions, quality checks and DOCX/PDF/LaTeX/Markdown export."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.services.platform import writing

router = APIRouter(prefix="/writing", tags=["writing"], responses={**ERRORS, 409: ERRORS[404]})

Kind = Literal["proposal", "literature_review", "manuscript"]
Style = Literal["apa", "ieee", "mla", "harvard", "vancouver", "chicago"]
Template = Literal["generic", "ieee", "acm", "springer"]


class SectionIn(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    key: str | None = Field(default=None, max_length=64)
    heading: str = Field(default="", max_length=300)
    content: str = Field(default="", max_length=60000)
    kind: str | None = Field(default=None, max_length=16)
    generated: bool = False
    edited: bool = False
    notes: list[str] = Field(default_factory=list, max_length=10)


class DocCreate(BaseModel):
    kind: Kind
    title: str = Field(min_length=1, max_length=500)
    topic: str | None = Field(default=None, max_length=300)
    paper_ids: list[uuid.UUID] = Field(default_factory=list, max_length=25)
    citation_style: Style = "apa"
    template: Template = "generic"
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    gap_id: uuid.UUID | None = None
    duration_months: int | None = Field(default=None, ge=3, le=60)
    authors: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=30
    )
    generate: bool = False


class DocUpdate(BaseModel):
    version: int
    title: str | None = Field(default=None, max_length=500)
    abstract: str | None = Field(default=None, max_length=5000)
    keywords: list[Annotated[str, Field(max_length=80)]] | None = Field(default=None, max_length=20)
    authors: list[Annotated[str, Field(max_length=200)]] | None = Field(default=None, max_length=30)
    status: Literal["draft", "in_review", "final"] | None = None
    citation_style: Style | None = None
    template: Template | None = None
    sections: list[SectionIn] | None = Field(default=None, max_length=60)
    paper_ids: list[uuid.UUID] | None = Field(default=None, max_length=25)


class GenerateIn(BaseModel):
    section_ids: list[str] | None = Field(default=None, max_length=60)


class AssistIn(BaseModel):
    action: Literal[
        "paraphrase", "clarity", "academic", "concise", "expand", "grammar", "transitions"
    ]
    text: str = Field(min_length=10, max_length=6000)


class SuggestIn(BaseModel):
    text: str = Field(min_length=10, max_length=2000)
    limit: int = Field(default=5, ge=1, le=10)
    paper_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


@router.get("/documents")
def list_docs(
    container: ContainerDep,
    user: UserDep,
    kind: Kind | None = None,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    return writing(container).list_docs(user.id, kind, project_id, workspace_id)


@router.post("/documents", status_code=status.HTTP_201_CREATED)
def create(body: DocCreate, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    service = writing(container)
    data = body.model_dump()
    out = service.create(user.id, data)
    if body.generate:
        out["generation_job"] = service.generate(user.id, uuid.UUID(out["id"]))
    return out


@router.get("/documents/{doc_id}")
def get(doc_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return writing(container).get(user.id, doc_id)


@router.patch("/documents/{doc_id}")
def update(
    doc_id: uuid.UUID, body: DocUpdate, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    if body.sections is not None:
        data["sections"] = [s.model_dump() for s in body.sections]
    return writing(container).update(user.id, doc_id, data)


@router.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(doc_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    writing(container).delete(user.id, doc_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{doc_id}/generate", status_code=status.HTTP_202_ACCEPTED)
def generate(
    doc_id: uuid.UUID, body: GenerateIn, container: ContainerDep, user: AIUserDep
) -> dict[str, Any]:
    return writing(container).generate(user.id, doc_id, body.section_ids)


@router.post("/documents/{doc_id}/quality-check")
def quality(doc_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return writing(container).quality_check(user.id, doc_id)


@router.get("/documents/{doc_id}/export")
def export(
    doc_id: uuid.UUID,
    container: ContainerDep,
    user: UserDep,
    format: Literal["docx", "pdf", "latex", "markdown"] = "docx",
    style: Style | None = None,
    template: Template | None = None,
) -> Response:
    content, media, filename = writing(container).export(user.id, doc_id, format, style, template)
    return Response(
        content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/assist")
def assist(body: AssistIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return writing(container).assist(user.id, body.action, body.text)


@router.post("/suggest-citations")
def suggest(body: SuggestIn, container: ContainerDep, user: AIUserDep) -> dict[str, Any]:
    return writing(container).suggest_citations(user.id, body.text, body.limit, body.paper_ids)
