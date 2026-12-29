"""Reference manager endpoints (personal, project or workspace scope)."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, ContainerDep, UserDep
from app.core.errors import InvalidInputError
from app.services.platform import references

router = APIRouter(prefix="/references", tags=["references"], responses=ERRORS)

Style = Literal["apa", "ieee", "mla", "harvard", "vancouver", "chicago"]
Fmt = Literal["bibtex", "ris", "csl-json"]
EntryType = Literal[
    "article",
    "inproceedings",
    "book",
    "incollection",
    "misc",
    "techreport",
    "phdthesis",
    "mastersthesis",
    "preprint",
    "webpage",
]
_MEDIA = {
    "bibtex": ("application/x-bibtex", "bib"),
    "ris": ("application/x-research-info-systems", "ris"),
    "csl-json": ("application/vnd.citationstyles.csl+json", "json"),
}


class Name(BaseModel):
    family: str | None = Field(default=None, max_length=200)
    given: str | None = Field(default=None, max_length=200)
    literal: str | None = Field(default=None, max_length=300)


class RefFields(BaseModel):
    title: str | None = Field(default=None, max_length=2000)
    authors: list[Name] | None = Field(default=None, max_length=200)
    entry_type: EntryType | None = None
    year: int | None = Field(default=None, ge=1000, le=2100)
    journal: str | None = Field(default=None, max_length=500)
    booktitle: str | None = Field(default=None, max_length=500)
    volume: str | None = Field(default=None, max_length=32)
    issue: str | None = Field(default=None, max_length=32)
    pages: str | None = Field(default=None, max_length=32)
    publisher: str | None = Field(default=None, max_length=300)
    doi: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=2000)
    arxiv_id: str | None = Field(default=None, max_length=32)
    abstract: str | None = Field(default=None, max_length=20000)
    citekey: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9_:\-.]+$")
    tags: list[Annotated[str, Field(max_length=60)]] | None = Field(default=None, max_length=30)

    def data(self) -> dict[str, Any]:
        out = self.model_dump(exclude_unset=True)
        if "authors" in out and out["authors"] is not None:
            out["authors"] = [{k: v for k, v in a.items() if v} for a in out["authors"]]
        return out


class RefCreate(RefFields):
    title: str = Field(min_length=1, max_length=2000)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None


class FromPapers(BaseModel):
    paper_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None


class Selection(BaseModel):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=2000)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None


class BibliographyIn(Selection):
    style: Style = "apa"


class ExportIn(Selection):
    format: Fmt = "bibtex"


class MergeIn(BaseModel):
    keep_id: uuid.UUID
    remove_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)


@router.get("")
def list_refs(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    tag: Annotated[str | None, Query(max_length=60)] = None,
) -> list[dict[str, Any]]:
    return references(container).list_refs(user.id, project_id, workspace_id, q, tag)


@router.post("", status_code=status.HTTP_201_CREATED)
def create(body: RefCreate, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    data = body.data()
    data["project_id"], data["workspace_id"] = body.project_id, body.workspace_id
    return references(container).create(user.id, data)


@router.post("/from-papers", status_code=status.HTTP_201_CREATED)
def from_papers(body: FromPapers, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return references(container).from_papers(
        user.id, body.paper_ids, body.project_id, body.workspace_id
    )


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_file(
    container: ContainerDep,
    user: UserDep,
    file: Annotated[UploadFile, File()],
    format: Annotated[Fmt | None, Form()] = None,
    project_id: Annotated[uuid.UUID | None, Form()] = None,
    workspace_id: Annotated[uuid.UUID | None, Form()] = None,
    skip_duplicates: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    raw = await file.read(5_000_001)
    if len(raw) > 5_000_000:
        raise InvalidInputError("The file is larger than 5 MB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return references(container).import_text(
        user.id, text, format, project_id, workspace_id, skip_duplicates
    )


@router.post("/bibliography")
def bibliography(body: BibliographyIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return references(container).bibliography(
        user.id, body.style, body.ids, body.project_id, body.workspace_id
    )


@router.post("/export")
def export(body: ExportIn, container: ContainerDep, user: UserDep) -> Response:
    text = references(container).export(
        user.id, body.format, body.ids, body.project_id, body.workspace_id
    )
    media, ext = _MEDIA[body.format]
    return Response(
        text,
        media_type=f"{media}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="references.{ext}"'},
    )


@router.get("/duplicates")
def duplicates(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[list[dict[str, Any]]]:
    return references(container).duplicates(user.id, project_id, workspace_id)


@router.post("/merge")
def merge(body: MergeIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return references(container).merge(user.id, body.keep_id, body.remove_ids)


@router.get("/{ref_id}")
def get(ref_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return references(container).get(user.id, ref_id)


@router.patch("/{ref_id}")
def update(
    ref_id: uuid.UUID, body: RefFields, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return references(container).update(user.id, ref_id, body.data())


@router.delete("/{ref_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(ref_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    references(container).delete(user.id, ref_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
