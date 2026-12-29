"""ORGANISE and COLLABORATE endpoints: library, PDF access, projects, collections, notes, tasks,
annotations, background jobs and workspaces. Every handler authorises on the server through the
services; the UI hiding a button is never the control."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, ContainerDep, UserDep
from app.api.v1.schemas import PaperOut
from app.core.errors import NotFoundError
from app.db.models import Document
from app.db.platform_models import (
    Annotation,
    BackgroundJob,
    Collection,
    Project,
    ResearchNote,
    ResearchTask,
    WorkspaceInvitation,
)

router = APIRouter(responses={**ERRORS, 409: ERRORS[404]})

Reading = Literal["to_read", "reading", "read"]


# ---- library -----------------------------------------------------------------------------------


class LibraryItemOut(BaseModel):
    paper_id: uuid.UUID
    reading_status: str
    tags: list[str]
    starred: bool
    added_at: datetime
    last_opened_at: datetime | None


class LibraryItemUpdate(BaseModel):
    reading_status: Reading | None = None
    tags: list[str] | None = Field(default=None, max_length=30)
    starred: bool | None = None
    opened: bool | None = None


class LibraryEntry(BaseModel):
    paper: PaperOut
    item: LibraryItemOut | None


def _item_out(item: Any) -> LibraryItemOut:
    return LibraryItemOut(
        paper_id=item.paper_id,
        reading_status=item.reading_status,
        tags=item.tags or [],
        starred=item.starred,
        added_at=item.added_at,
        last_opened_at=item.last_opened_at,
    )


@router.get("/library/{paper_id}", response_model=LibraryEntry, tags=["library"])
def library_entry(paper_id: uuid.UUID, container: ContainerDep, user: UserDep) -> LibraryEntry:
    paper = PaperOut.of(container.corpus.get_paper(paper_id, user.id))
    item = container.projects.library_item(user.id, paper_id)
    return LibraryEntry(paper=paper, item=_item_out(item) if item else None)


@router.patch("/library/{paper_id}", response_model=LibraryItemOut, tags=["library"])
def update_library_item(
    paper_id: uuid.UUID, body: LibraryItemUpdate, container: ContainerDep, user: UserDep
) -> LibraryItemOut:
    item = container.projects.update_library_item(
        user.id, paper_id, body.model_dump(exclude_unset=True)
    )
    return _item_out(item)


@router.post("/library/{paper_id}", status_code=status.HTTP_201_CREATED, tags=["library"])
def add_to_library(paper_id: uuid.UUID, container: ContainerDep, user: UserDep) -> dict[str, bool]:
    """Copy a paper shared with you (e.g. from a workspace) into your personal library."""
    return {"added": container.projects.add_to_library(user.id, paper_id)}


@router.get("/library-recent", response_model=list[LibraryEntry], tags=["library"])
def recent_papers(container: ContainerDep, user: UserDep) -> list[LibraryEntry]:
    out = []
    for paper, item in container.projects.recent_papers(user.id):
        out.append(
            LibraryEntry(
                paper=PaperOut.of(container.corpus.get_paper(paper.id)), item=_item_out(item)
            )
        )
    return out


@router.get(
    "/papers/{paper_id}/pdf",
    tags=["library"],
    responses={200: {"content": {"application/pdf": {}}}},
    summary="Stream the paper's PDF (authorised; never a public URL)",
)
def paper_pdf(paper_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.access.require_papers(user.id, [paper_id])
    with container.session_factory() as session:
        document = session.query(Document).filter(Document.paper_id == paper_id).one_or_none()
        key = document.storage_key if document else None
    if key is None or container.store is None or not container.store.exists(key):
        raise NotFoundError("This paper has no stored PDF (metadata only); attach one to read it")
    return Response(
        content=container.store.read(key),
        media_type="application/pdf",
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---- projects ----------------------------------------------------------------------------------


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=300)
    objectives: list[str] = Field(default_factory=list, max_length=20)
    research_questions: list[str] = Field(default_factory=list, max_length=20)
    status: Literal["planning", "active", "writing", "completed", "on_hold"] | None = None
    workspace_id: uuid.UUID | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=300)
    objectives: list[str] | None = Field(default=None, max_length=20)
    research_questions: list[str] | None = Field(default=None, max_length=20)
    status: Literal["planning", "active", "writing", "completed", "on_hold"] | None = None
    archived: bool | None = None


class ProjectOut(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    workspace_id: uuid.UUID | None
    name: str
    description: str | None
    topic: str | None
    objectives: list[str]
    research_questions: list[str]
    status: str
    archived: bool
    paper_count: int = 0
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, project: Project, paper_count: int = 0) -> "ProjectOut":
        return cls(
            id=project.id,
            owner_id=project.owner_id,
            workspace_id=project.workspace_id,
            name=project.name,
            description=project.description,
            topic=project.topic,
            objectives=project.objectives or [],
            research_questions=project.research_questions or [],
            status=project.status,
            archived=project.archived_at is not None,
            paper_count=paper_count,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )


class PaperIdsIn(BaseModel):
    paper_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class ProjectPaperOut(BaseModel):
    paper: PaperOut
    reading_status: str
    added_at: datetime


class ReadingStatusIn(BaseModel):
    reading_status: Reading


@router.post("/projects", response_model=ProjectOut, status_code=201, tags=["projects"])
def create_project(body: ProjectIn, container: ContainerDep, user: UserDep) -> ProjectOut:
    return ProjectOut.of(container.projects.create(user.id, body.model_dump()))


@router.get("/projects", response_model=list[ProjectOut], tags=["projects"])
def list_projects(
    container: ContainerDep,
    user: UserDep,
    include_archived: bool = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    workspace_id: uuid.UUID | None = None,
) -> list[ProjectOut]:
    return [
        ProjectOut.of(p, n)
        for p, n in container.projects.list_projects(user.id, include_archived, q, workspace_id)
    ]


@router.get("/projects/{project_id}", response_model=ProjectOut, tags=["projects"])
def get_project(project_id: uuid.UUID, container: ContainerDep, user: UserDep) -> ProjectOut:
    project = container.projects.require(user.id, project_id)
    return ProjectOut.of(project, len(container.projects.paper_ids(user.id, project_id)))


@router.patch("/projects/{project_id}", response_model=ProjectOut, tags=["projects"])
def update_project(
    project_id: uuid.UUID, body: ProjectUpdate, container: ContainerDep, user: UserDep
) -> ProjectOut:
    return ProjectOut.of(
        container.projects.update(user.id, project_id, body.model_dump(exclude_unset=True))
    )


@router.delete("/projects/{project_id}", status_code=204, tags=["projects"])
def delete_project(project_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.projects.delete(user.id, project_id)
    container.auth.audit("project.delete", user.id, "project", project_id)
    return Response(status_code=204)


@router.get(
    "/projects/{project_id}/papers", response_model=list[ProjectPaperOut], tags=["projects"]
)
def project_papers(
    project_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> list[ProjectPaperOut]:
    links = container.projects.paper_links(user.id, project_id)
    return [
        ProjectPaperOut(
            paper=PaperOut.of(container.corpus.get_paper(link.paper_id)),
            reading_status=link.reading_status,
            added_at=link.added_at,
        )
        for link in links
    ]


@router.post("/projects/{project_id}/papers", tags=["projects"])
def add_project_papers(
    project_id: uuid.UUID, body: PaperIdsIn, container: ContainerDep, user: UserDep
) -> dict[str, int]:
    return {"added": container.projects.add_papers(user.id, project_id, body.paper_ids)}


@router.delete("/projects/{project_id}/papers/{paper_id}", status_code=204, tags=["projects"])
def remove_project_paper(
    project_id: uuid.UUID, paper_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    container.projects.remove_paper(user.id, project_id, paper_id)
    return Response(status_code=204)


@router.patch("/projects/{project_id}/papers/{paper_id}", status_code=204, tags=["projects"])
def set_project_reading_status(
    project_id: uuid.UUID,
    paper_id: uuid.UUID,
    body: ReadingStatusIn,
    container: ContainerDep,
    user: UserDep,
) -> Response:
    container.projects.set_reading_status(user.id, project_id, paper_id, body.reading_status)
    return Response(status_code=204)


@router.get("/projects/{project_id}/search", tags=["projects"])
def search_project(
    project_id: uuid.UUID,
    container: ContainerDep,
    user: UserDep,
    q: Annotated[str, Query(min_length=2, max_length=200)],
) -> dict[str, list[dict[str, Any]]]:
    return container.projects.search(user.id, project_id, q)


@router.get("/projects/{project_id}/progress", tags=["projects"])
def project_progress(
    project_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return container.projects.progress(user.id, project_id)


# ---- collections -------------------------------------------------------------------------------


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None


class CollectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    parent_id: uuid.UUID | None = None


class CollectionOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    project_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    parent_id: uuid.UUID | None
    owner_id: uuid.UUID
    paper_count: int
    created_at: datetime

    @classmethod
    def of(cls, c: Collection, n: int = 0) -> "CollectionOut":
        return cls(
            id=c.id,
            name=c.name,
            description=c.description,
            project_id=c.project_id,
            workspace_id=c.workspace_id,
            parent_id=c.parent_id,
            owner_id=c.owner_id,
            paper_count=n,
            created_at=c.created_at,
        )


@router.post("/collections", response_model=CollectionOut, status_code=201, tags=["collections"])
def create_collection(body: CollectionIn, container: ContainerDep, user: UserDep) -> CollectionOut:
    return CollectionOut.of(container.projects.create_collection(user.id, body.model_dump()))


@router.get("/collections", response_model=list[CollectionOut], tags=["collections"])
def list_collections(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
) -> list[CollectionOut]:
    return [
        CollectionOut.of(c, n)
        for c, n in container.projects.list_collections(user.id, project_id, workspace_id)
    ]


@router.patch("/collections/{collection_id}", response_model=CollectionOut, tags=["collections"])
def update_collection(
    collection_id: uuid.UUID, body: CollectionUpdate, container: ContainerDep, user: UserDep
) -> CollectionOut:
    return CollectionOut.of(
        container.projects.update_collection(
            user.id, collection_id, body.model_dump(exclude_unset=True)
        )
    )


@router.delete("/collections/{collection_id}", status_code=204, tags=["collections"])
def delete_collection(collection_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.projects.delete_collection(user.id, collection_id)
    return Response(status_code=204)


@router.get(
    "/collections/{collection_id}/papers", response_model=list[PaperOut], tags=["collections"]
)
def collection_papers(
    collection_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> list[PaperOut]:
    return [
        PaperOut.of(container.corpus.get_paper(pid))
        for pid in container.projects.collection_papers(user.id, collection_id)
    ]


@router.post("/collections/{collection_id}/papers", tags=["collections"])
def add_collection_papers(
    collection_id: uuid.UUID, body: PaperIdsIn, container: ContainerDep, user: UserDep
) -> dict[str, int]:
    return {"added": container.projects.add_to_collection(user.id, collection_id, body.paper_ids)}


@router.delete(
    "/collections/{collection_id}/papers/{paper_id}", status_code=204, tags=["collections"]
)
def remove_collection_paper(
    collection_id: uuid.UUID, paper_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    container.projects.remove_from_collection(user.id, collection_id, paper_id)
    return Response(status_code=204)


# ---- notes -------------------------------------------------------------------------------------


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(default="", max_length=200_000)
    kind: Literal["note", "finding", "review"] = "note"
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    paper_id: uuid.UUID | None = None
    page: int | None = Field(default=None, ge=1)


class NoteUpdate(BaseModel):
    version: int = Field(ge=1, description="The version you edited (optimistic concurrency)")
    title: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = Field(default=None, max_length=200_000)
    kind: Literal["note", "finding", "review"] | None = None


class NoteOut(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    kind: str
    version: int
    author_id: uuid.UUID
    updated_by: uuid.UUID | None
    project_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    paper_id: uuid.UUID | None
    page: int | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, n: ResearchNote) -> "NoteOut":
        return cls(
            id=n.id,
            title=n.title,
            body=n.body,
            kind=n.kind,
            version=n.version,
            author_id=n.author_id,
            updated_by=n.updated_by,
            project_id=n.project_id,
            workspace_id=n.workspace_id,
            paper_id=n.paper_id,
            page=n.page,
            created_at=n.created_at,
            updated_at=n.updated_at,
        )


@router.post("/notes", response_model=NoteOut, status_code=201, tags=["notes"])
def create_note(body: NoteIn, container: ContainerDep, user: UserDep) -> NoteOut:
    return NoteOut.of(container.projects.create_note(user.id, body.model_dump()))


@router.get("/notes", response_model=list[NoteOut], tags=["notes"])
def list_notes(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    paper_id: uuid.UUID | None = None,
    kind: Literal["note", "finding", "review"] | None = None,
) -> list[NoteOut]:
    return [
        NoteOut.of(n)
        for n in container.projects.list_notes(user.id, project_id, workspace_id, paper_id, kind)
    ]


@router.patch("/notes/{note_id}", response_model=NoteOut, tags=["notes"])
def update_note(
    note_id: uuid.UUID, body: NoteUpdate, container: ContainerDep, user: UserDep
) -> NoteOut:
    data = body.model_dump(exclude_unset=True, exclude={"version"})
    return NoteOut.of(container.projects.update_note(user.id, note_id, body.version, data))


@router.delete("/notes/{note_id}", status_code=204, tags=["notes"])
def delete_note(note_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.projects.delete_note(user.id, note_id)
    return Response(status_code=204)


# ---- tasks -------------------------------------------------------------------------------------

TaskKindIn = Literal["task", "milestone", "experiment", "goal"]
TaskStatusIn = Literal["todo", "in_progress", "blocked", "done"]
PriorityIn = Literal["low", "medium", "high", "urgent"]


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=10_000)
    kind: TaskKindIn = "task"
    priority: PriorityIn = "medium"
    status: TaskStatusIn = "todo"
    due_date: date | None = None
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    assignee_id: uuid.UUID | None = None
    paper_id: uuid.UUID | None = None


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=10_000)
    kind: TaskKindIn | None = None
    priority: PriorityIn | None = None
    status: TaskStatusIn | None = None
    due_date: date | None = None
    assignee_id: uuid.UUID | None = None
    paper_id: uuid.UUID | None = None


class TaskOut(BaseModel):
    id: uuid.UUID
    title: str
    description: str | None
    kind: str
    priority: str
    status: str
    due_date: date | None
    project_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    assignee_id: uuid.UUID | None
    paper_id: uuid.UUID | None
    created_by: uuid.UUID
    completed_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, t: ResearchTask) -> "TaskOut":
        return cls(
            id=t.id,
            title=t.title,
            description=t.description,
            kind=t.kind,
            priority=t.priority,
            status=t.status,
            due_date=t.due_date,
            project_id=t.project_id,
            workspace_id=t.workspace_id,
            assignee_id=t.assignee_id,
            paper_id=t.paper_id,
            created_by=t.created_by,
            completed_at=t.completed_at,
            created_at=t.created_at,
        )


@router.post("/tasks", response_model=TaskOut, status_code=201, tags=["tasks"])
def create_task(body: TaskIn, container: ContainerDep, user: UserDep) -> TaskOut:
    if body.paper_id is not None:
        container.access.require_papers(user.id, [body.paper_id])
    return TaskOut.of(container.projects.create_task(user.id, body.model_dump()))


@router.get("/tasks", response_model=list[TaskOut], tags=["tasks"])
def list_tasks(
    container: ContainerDep,
    user: UserDep,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    status_filter: Annotated[TaskStatusIn | None, Query(alias="status")] = None,
    assignee_id: uuid.UUID | None = None,
    kind: TaskKindIn | None = None,
    priority: PriorityIn | None = None,
    mine: bool = False,
) -> list[TaskOut]:
    return [
        TaskOut.of(t)
        for t in container.projects.list_tasks(
            user.id,
            project_id,
            workspace_id,
            status_filter,
            user.id if mine else assignee_id,
            kind,
            priority,
        )
    ]


@router.patch("/tasks/{task_id}", response_model=TaskOut, tags=["tasks"])
def update_task(
    task_id: uuid.UUID, body: TaskUpdate, container: ContainerDep, user: UserDep
) -> TaskOut:
    return TaskOut.of(
        container.projects.update_task(user.id, task_id, body.model_dump(exclude_unset=True))
    )


@router.delete("/tasks/{task_id}", status_code=204, tags=["tasks"])
def delete_task(task_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.projects.delete_task(user.id, task_id)
    return Response(status_code=204)


# ---- annotations -------------------------------------------------------------------------------


class Rect(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class AnnotationIn(BaseModel):
    paper_id: uuid.UUID
    kind: Literal["highlight", "note", "bookmark", "comment"]
    page: int = Field(ge=1, le=10_000)
    color: str | None = Field(default=None, max_length=16)
    selected_text: str | None = Field(default=None, max_length=10_000)
    rects: list[Rect] = Field(default_factory=list, max_length=200)
    body: str | None = Field(default=None, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    project_id: uuid.UUID | None = None
    workspace_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None


class AnnotationUpdate(BaseModel):
    body: str | None = Field(default=None, max_length=20_000)
    color: str | None = Field(default=None, max_length=16)
    tags: list[str] | None = Field(default=None, max_length=20)
    resolved: bool | None = None


class AnnotationOut(BaseModel):
    id: uuid.UUID
    paper_id: uuid.UUID
    paper_title: str
    user_id: uuid.UUID
    author_name: str
    project_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    parent_id: uuid.UUID | None
    kind: str
    page: int
    color: str | None
    selected_text: str | None
    rects: list[dict[str, float]]
    body: str | None
    tags: list[str]
    mentions: list[str]
    resolved: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, a: Annotation, author: str, title: str) -> "AnnotationOut":
        return cls(
            id=a.id,
            paper_id=a.paper_id,
            paper_title=title,
            user_id=a.user_id,
            author_name=author,
            project_id=a.project_id,
            workspace_id=a.workspace_id,
            parent_id=a.parent_id,
            kind=a.kind,
            page=a.page,
            color=a.color,
            selected_text=a.selected_text,
            rects=a.rects or [],
            body=a.body,
            tags=a.tags or [],
            mentions=a.mentions or [],
            resolved=a.resolved,
            created_at=a.created_at,
            updated_at=a.updated_at,
        )


@router.post("/annotations", response_model=AnnotationOut, status_code=201, tags=["annotations"])
def create_annotation(body: AnnotationIn, container: ContainerDep, user: UserDep) -> AnnotationOut:
    data = body.model_dump()
    annotation = container.projects.create_annotation(user.id, data)
    title = container.corpus.get_paper(annotation.paper_id).paper.title
    return AnnotationOut.of(annotation, user.display_name, title)


@router.get("/annotations", response_model=list[AnnotationOut], tags=["annotations"])
def list_annotations(
    container: ContainerDep,
    user: UserDep,
    paper_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    kind: Literal["highlight", "note", "bookmark", "comment"] | None = None,
    tag: Annotated[str | None, Query(max_length=100)] = None,
    include_resolved: bool = True,
) -> list[AnnotationOut]:
    return [
        AnnotationOut.of(a, name, title)
        for a, name, title in container.projects.list_annotations(
            user.id, paper_id, project_id, workspace_id, kind, tag, include_resolved
        )
    ]


@router.patch("/annotations/{annotation_id}", response_model=AnnotationOut, tags=["annotations"])
def update_annotation(
    annotation_id: uuid.UUID, body: AnnotationUpdate, container: ContainerDep, user: UserDep
) -> AnnotationOut:
    annotation = container.projects.update_annotation(
        user.id, annotation_id, body.model_dump(exclude_unset=True)
    )
    rows = container.projects.list_annotations(user.id, paper_id=annotation.paper_id)
    for a, name, title in rows:
        if a.id == annotation.id:
            return AnnotationOut.of(a, name, title)
    raise NotFoundError("annotation not found")


@router.delete("/annotations/{annotation_id}", status_code=204, tags=["annotations"])
def delete_annotation(annotation_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.projects.delete_annotation(user.id, annotation_id)
    return Response(status_code=204)


# ---- background jobs ---------------------------------------------------------------------------


class BackgroundJobOut(BaseModel):
    id: uuid.UUID
    kind: str
    status: str
    progress: float
    message: str | None
    error: str | None
    attempts: int
    result: dict[str, Any]
    params: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def of(cls, job: BackgroundJob) -> "BackgroundJobOut":
        return cls(
            id=job.id,
            kind=job.kind,
            status=job.status,
            progress=job.progress,
            message=job.message,
            error=job.error,
            attempts=job.attempts,
            result=job.result_ref or {},
            params=job.params or {},
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )


@router.get("/background-jobs", response_model=list[BackgroundJobOut], tags=["jobs"])
def list_background_jobs(
    container: ContainerDep,
    user: UserDep,
    kind: Annotated[str | None, Query(max_length=48)] = None,
) -> list[BackgroundJobOut]:
    return [BackgroundJobOut.of(j) for j in container.background.list_jobs(user.id, kind=kind)]


@router.get("/background-jobs/{job_id}", response_model=BackgroundJobOut, tags=["jobs"])
def get_background_job(
    job_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> BackgroundJobOut:
    return BackgroundJobOut.of(container.background.get(job_id, user.id))


@router.post(
    "/background-jobs/{job_id}/retry",
    response_model=BackgroundJobOut,
    status_code=202,
    tags=["jobs"],
)
def retry_background_job(
    job_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> BackgroundJobOut:
    return BackgroundJobOut.of(container.background.retry(job_id, user.id))


# ---- workspaces --------------------------------------------------------------------------------

Role = Literal["owner", "admin", "editor", "viewer"]


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=300)


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    topic: str | None = Field(default=None, max_length=300)


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    topic: str | None
    owner_id: uuid.UUID
    role: str
    member_count: int = 0
    created_at: datetime
    updated_at: datetime


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    joined_at: datetime


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["admin", "editor", "viewer"] = "editor"


class InvitationOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    status: str
    token: str | None = None
    """Returned once, at creation; share it (or the link) with the invitee."""
    link: str | None = None
    emailed: bool = False

    @classmethod
    def of(cls, inv: WorkspaceInvitation) -> "InvitationOut":
        now = datetime.now(inv.expires_at.tzinfo)
        state = (
            "accepted"
            if inv.accepted_at
            else "revoked"
            if inv.revoked_at
            else "expired"
            if inv.expires_at <= now
            else "pending"
        )
        return cls(
            id=inv.id,
            email=inv.email,
            role=inv.role,
            created_at=inv.created_at,
            expires_at=inv.expires_at,
            accepted_at=inv.accepted_at,
            revoked_at=inv.revoked_at,
            status=state,
        )


class RoleIn(BaseModel):
    role: Role


class AcceptIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ActivityOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str
    actor_id: uuid.UUID | None
    actor_name: str | None
    verb: str
    object_type: str
    object_id: str | None
    summary: str
    created_at: datetime


def _workspace_out(w: Any, role: str, members: int = 0) -> WorkspaceOut:
    return WorkspaceOut(
        id=w.id,
        name=w.name,
        description=w.description,
        topic=w.topic,
        owner_id=w.owner_id,
        role=role,
        member_count=members,
        created_at=w.created_at,
        updated_at=w.updated_at,
    )


@router.post("/workspaces", response_model=WorkspaceOut, status_code=201, tags=["workspaces"])
def create_workspace(body: WorkspaceIn, container: ContainerDep, user: UserDep) -> WorkspaceOut:
    workspace = container.workspaces.create(user.id, body.name, body.description, body.topic)
    container.auth.audit("workspace.create", user.id, "workspace", workspace.id)
    return _workspace_out(workspace, "owner", 1)


@router.get("/workspaces", response_model=list[WorkspaceOut], tags=["workspaces"])
def list_workspaces(container: ContainerDep, user: UserDep) -> list[WorkspaceOut]:
    return [_workspace_out(w, r, n) for w, r, n in container.workspaces.list_for(user.id)]


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut, tags=["workspaces"])
def get_workspace(workspace_id: uuid.UUID, container: ContainerDep, user: UserDep) -> WorkspaceOut:
    workspace, role = container.workspaces.get(user.id, workspace_id)
    members = len(container.workspaces.members(user.id, workspace_id))
    return _workspace_out(workspace, role, members)


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut, tags=["workspaces"])
def update_workspace(
    workspace_id: uuid.UUID, body: WorkspaceUpdate, container: ContainerDep, user: UserDep
) -> WorkspaceOut:
    workspace = container.workspaces.update(user.id, workspace_id, **body.model_dump())
    _, role = container.workspaces.get(user.id, workspace_id)
    return _workspace_out(workspace, role)


@router.delete("/workspaces/{workspace_id}", status_code=204, tags=["workspaces"])
def delete_workspace(workspace_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    container.workspaces.delete(user.id, workspace_id)
    container.auth.audit("workspace.delete", user.id, "workspace", workspace_id)
    return Response(status_code=204)


@router.get("/workspaces/{workspace_id}/dashboard", tags=["workspaces"])
def workspace_dashboard(
    workspace_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return container.workspaces.dashboard(user.id, workspace_id)


@router.get(
    "/workspaces/{workspace_id}/members", response_model=list[MemberOut], tags=["workspace-members"]
)
def workspace_members(
    workspace_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> list[MemberOut]:
    return [
        MemberOut(
            user_id=m.user_id,
            email=m.email,
            display_name=m.display_name,
            role=m.role,
            joined_at=m.joined_at,
        )
        for m in container.workspaces.members(user.id, workspace_id)
    ]


@router.patch(
    "/workspaces/{workspace_id}/members/{member_id}", status_code=204, tags=["workspace-members"]
)
def change_member_role(
    workspace_id: uuid.UUID,
    member_id: uuid.UUID,
    body: RoleIn,
    container: ContainerDep,
    user: UserDep,
) -> Response:
    container.workspaces.change_role(user.id, workspace_id, member_id, body.role)
    container.auth.audit("workspace.role_change", user.id, "member", member_id, role=body.role)
    return Response(status_code=204)


@router.delete(
    "/workspaces/{workspace_id}/members/{member_id}", status_code=204, tags=["workspace-members"]
)
def remove_member(
    workspace_id: uuid.UUID, member_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    container.workspaces.remove_member(user.id, workspace_id, member_id)
    container.auth.audit("workspace.member_remove", user.id, "member", member_id)
    return Response(status_code=204)


@router.post(
    "/workspaces/{workspace_id}/invitations",
    response_model=InvitationOut,
    status_code=201,
    tags=["workspace-members"],
)
def invite_member(
    workspace_id: uuid.UUID, body: InviteIn, container: ContainerDep, user: UserDep
) -> InvitationOut:
    invitation, token = container.workspaces.invite(user.id, workspace_id, body.email, body.role)
    container.auth.audit("workspace.invite", user.id, "workspace", workspace_id, role=body.role)
    link = f"{container.settings.public_base_url.rstrip('/')}/app/invite?token={token}"
    out = InvitationOut.of(invitation)
    out.token = token
    out.link = link
    mailer = container.extras.get("mailer")
    if mailer is not None and mailer.configured:
        workspace, _ = container.workspaces.get(user.id, workspace_id)
        out.emailed = mailer.send(
            invitation.email,
            f"{user.display_name} invited you to “{workspace.name}” on SLIP",
            f"You have been invited to join the research workspace “{workspace.name}” as "
            f"{invitation.role}.\n\nOpen this link while signed in with {invitation.email}:\n"
            f"{link}\n\nThe invitation expires on {invitation.expires_at:%Y-%m-%d}.",
        )
    return out


@router.get(
    "/workspaces/{workspace_id}/invitations",
    response_model=list[InvitationOut],
    tags=["workspace-members"],
)
def list_invitations(
    workspace_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> list[InvitationOut]:
    return [InvitationOut.of(i) for i in container.workspaces.invitations(user.id, workspace_id)]


@router.delete(
    "/workspaces/{workspace_id}/invitations/{invitation_id}",
    status_code=204,
    tags=["workspace-members"],
)
def revoke_invitation(
    workspace_id: uuid.UUID, invitation_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    container.workspaces.revoke(user.id, workspace_id, invitation_id)
    return Response(status_code=204)


@router.post("/invitations/preview", tags=["workspace-members"])
def preview_invitation(body: AcceptIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    invitation, workspace = container.workspaces.preview_invitation(body.token)
    return {
        "workspace_name": workspace.name,
        "role": invitation.role,
        "email_matches": invitation.email.lower() == user.email.lower(),
        "status": InvitationOut.of(invitation).status,
    }


@router.post("/invitations/accept", response_model=WorkspaceOut, tags=["workspace-members"])
def accept_invitation(body: AcceptIn, container: ContainerDep, user: UserDep) -> WorkspaceOut:
    container.limiter.check(f"invite:{user.id}", 20, 60)
    workspace = container.workspaces.accept(user.id, user.email, body.token)
    container.auth.audit("workspace.join", user.id, "workspace", workspace.id)
    _, role = container.workspaces.get(user.id, workspace.id)
    return _workspace_out(workspace, role)


@router.get("/workspaces/{workspace_id}/papers", response_model=list[PaperOut], tags=["workspaces"])
def workspace_papers(
    workspace_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> list[PaperOut]:
    return [
        PaperOut.of(container.corpus.get_paper(pid))
        for pid in container.workspaces.papers(user.id, workspace_id)
    ]


@router.post("/workspaces/{workspace_id}/papers", tags=["workspaces"])
def share_papers(
    workspace_id: uuid.UUID, body: PaperIdsIn, container: ContainerDep, user: UserDep
) -> dict[str, int]:
    added = sum(
        1 for pid in body.paper_ids if container.workspaces.add_paper(user.id, workspace_id, pid)
    )
    return {"added": added}


@router.delete("/workspaces/{workspace_id}/papers/{paper_id}", status_code=204, tags=["workspaces"])
def unshare_paper(
    workspace_id: uuid.UUID, paper_id: uuid.UUID, container: ContainerDep, user: UserDep
) -> Response:
    container.workspaces.remove_paper(user.id, workspace_id, paper_id)
    return Response(status_code=204)


@router.get("/workspace-activity", response_model=list[ActivityOut], tags=["workspace-activity"])
def activity(
    container: ContainerDep,
    user: UserDep,
    workspace_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: datetime | None = None,
) -> list[ActivityOut]:
    return [
        ActivityOut(
            id=a.id,
            workspace_id=a.workspace_id,
            workspace_name=ws,
            actor_id=a.actor_id,
            actor_name=name,
            verb=a.verb,
            object_type=a.object_type,
            object_id=a.object_id,
            summary=a.summary,
            created_at=a.created_at,
        )
        for a, name, ws in container.workspaces.activity(user.id, workspace_id, limit, before)
    ]
