"""Reference manager: personal or workspace/project-scoped references, built from library papers or
imported from BibTeX / RIS / CSL-JSON (the formats Zotero, Mendeley, EndNote and JabRef exchange),
formatted in six styles, exported, and checked for duplicates."""

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import InvalidInputError, NotFoundError
from app.db.models import Paper
from app.db.platform_models import BibReference
from app.discovery.models import normalize_arxiv, normalize_doi, normalize_title
from app.references.formats import (
    ENTRY_TYPES,
    FORMATS,
    STYLES,
    Ref,
    detect_format,
    format_reference,
    in_text,
    make_citekey,
    parse,
    parse_name,
    serialise,
    sort_bibliography,
)
from app.services.access import AccessService, Need, accessible_paper_ids_query

MAX_IMPORT_CHARS = 5_000_000
_EDITABLE = (
    "title",
    "authors",
    "entry_type",
    "year",
    "journal",
    "booktitle",
    "volume",
    "issue",
    "pages",
    "publisher",
    "doi",
    "url",
    "arxiv_id",
    "abstract",
    "citekey",
    "tags",
)


def to_ref(row: BibReference) -> Ref:
    return Ref(
        title=row.title,
        authors=list(row.authors or []),
        entry_type=row.entry_type,
        year=row.year,
        journal=row.journal,
        booktitle=row.booktitle,
        volume=row.volume,
        issue=row.issue,
        pages=row.pages,
        publisher=row.publisher,
        doi=row.doi,
        url=row.url,
        arxiv_id=row.arxiv_id,
        abstract=row.abstract,
        citekey=row.citekey,
        tags=list(row.tags or []),
        extra=dict(row.extra or {}),
    )


def ref_from_paper(paper: Paper) -> Ref:
    """Only what the paper record holds; arXiv papers without a venue are preprints."""
    kind = "article"
    if paper.publication_type and "proceedings" in paper.publication_type.lower():
        kind = "inproceedings"
    elif paper.source == "arxiv" and not paper.venue:
        kind = "preprint"
    return Ref(
        title=paper.title,
        authors=[parse_name(a) for a in paper.authors or [] if a],
        entry_type=kind,
        year=paper.year or (paper.published_at.year if paper.published_at else None),
        journal=paper.venue if kind != "inproceedings" else None,
        booktitle=paper.venue if kind == "inproceedings" else None,
        volume=paper.volume,
        issue=paper.issue,
        pages=paper.pages,
        publisher=paper.publisher,
        doi=paper.doi,
        url=paper.url,
        arxiv_id=paper.arxiv_id,
        abstract=paper.abstract,
        tags=list(paper.keywords or [])[:10],
    )


def ref_out(row: BibReference) -> dict[str, Any]:
    data = to_ref(row).as_dict()
    data.update(
        id=str(row.id),
        paper_id=str(row.paper_id) if row.paper_id else None,
        project_id=str(row.project_id) if row.project_id else None,
        workspace_id=str(row.workspace_id) if row.workspace_id else None,
        owner_id=str(row.owner_id),
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
        missing=[
            f
            for f in ("authors", "year", "journal", "doi")
            if not getattr(row, f) and not (f == "journal" and row.booktitle)
        ],
    )
    return data


def _identity(ref: Ref) -> list[str]:
    keys = []
    doi = normalize_doi(ref.doi)
    if doi:
        keys.append(f"doi:{doi}")
    arxiv = normalize_arxiv(ref.arxiv_id)
    if arxiv:
        keys.append(f"arxiv:{arxiv}")
    title = normalize_title(ref.title)
    if len(title) >= 12:
        keys.append(f"title:{title}:{ref.year or ''}")
    return keys


class ReferenceService:
    def __init__(self, session_factory: sessionmaker[Session], access: AccessService) -> None:
        self._sessions = session_factory
        self._access = access

    # ---- scope ----------------------------------------------------------------------------------

    def _scope(
        self,
        session: Session,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
        need: Need,
    ) -> uuid.UUID | None:
        if project_id is not None:
            project = self._access.require_project(session, user_id, project_id, need)
            return project.workspace_id
        if workspace_id is not None:
            self._access.require_workspace(session, user_id, workspace_id, need)
        return workspace_id

    def _query(
        self,
        session: Session,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
    ) -> Any:
        stmt = select(BibReference)
        if project_id is not None:
            self._access.require_project(session, user_id, project_id, "read")
            return stmt.where(BibReference.project_id == project_id)
        if workspace_id is not None:
            self._access.require_workspace(session, user_id, workspace_id, "read")
            return stmt.where(BibReference.workspace_id == workspace_id)
        return stmt.where(
            BibReference.owner_id == user_id,
            BibReference.workspace_id.is_(None),
            BibReference.project_id.is_(None),
        )

    def _get(
        self, session: Session, user_id: uuid.UUID, ref_id: uuid.UUID, need: Need
    ) -> BibReference:
        row = session.get(BibReference, ref_id)
        if row is None:
            raise NotFoundError(f"reference {ref_id} not found")
        if row.project_id is not None and row.workspace_id is None:
            self._access.require_project(session, user_id, row.project_id, need)
        else:
            self._access.require_resource(
                session, user_id, row.owner_id, row.workspace_id, need, "reference", ref_id
            )
        return row

    # ---- CRUD -----------------------------------------------------------------------------------

    def list_refs(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
        q: str | None = None,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            stmt = self._query(session, user_id, project_id, workspace_id)
            if q:
                like = f"%{q.strip()}%"
                stmt = stmt.where(
                    or_(
                        BibReference.title.ilike(like),
                        BibReference.citekey.ilike(like),
                        BibReference.journal.ilike(like),
                    )
                )
            if tag:
                stmt = stmt.where(BibReference.tags.contains([tag]))
            rows = session.scalars(stmt.order_by(BibReference.created_at))
            return [ref_out(r) for r in rows]

    def get(self, user_id: uuid.UUID, ref_id: uuid.UUID) -> dict[str, Any]:
        with self._sessions() as session:
            return ref_out(self._get(session, user_id, ref_id, "read"))

    def _taken_keys(
        self,
        session: Session,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
    ) -> set[str]:
        stmt = self._query(session, user_id, project_id, workspace_id)
        return {r.citekey for r in session.scalars(stmt)}

    def _add(
        self,
        session: Session,
        user_id: uuid.UUID,
        ref: Ref,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
        taken: set[str],
        paper_id: uuid.UUID | None = None,
    ) -> BibReference:
        if ref.entry_type not in ENTRY_TYPES:
            ref.entry_type = "misc"
        citekey = ref.citekey if ref.citekey and ref.citekey not in taken else None
        citekey = citekey or make_citekey(ref, taken)
        taken.add(citekey)
        row = BibReference(
            owner_id=user_id,
            workspace_id=workspace_id,
            project_id=project_id,
            paper_id=paper_id,
            citekey=citekey[:120],
            entry_type=ref.entry_type,
            title=ref.title.strip(),
            authors=ref.authors[:200],
            year=ref.year,
            journal=ref.journal,
            booktitle=ref.booktitle,
            volume=_cut(ref.volume),
            issue=_cut(ref.issue),
            pages=_cut(ref.pages),
            publisher=ref.publisher,
            doi=normalize_doi(ref.doi) or ref.doi,
            url=ref.url,
            arxiv_id=normalize_arxiv(ref.arxiv_id) or ref.arxiv_id,
            abstract=ref.abstract,
            tags=ref.tags[:30],
            extra=ref.extra,
        )
        session.add(row)
        return row

    def create(self, user_id: uuid.UUID, data: dict[str, Any]) -> dict[str, Any]:
        ref = Ref(**{k: v for k, v in data.items() if k in _EDITABLE and v is not None})
        if not ref.title.strip():
            raise InvalidInputError("A reference needs a title")
        with self._sessions() as session:
            ws = self._scope(
                session, user_id, data.get("project_id"), data.get("workspace_id"), "write"
            )
            taken = self._taken_keys(
                session, user_id, data.get("project_id"), data.get("workspace_id")
            )
            row = self._add(session, user_id, ref, data.get("project_id"), ws, taken)
            session.commit()
            return ref_out(row)

    def update(self, user_id: uuid.UUID, ref_id: uuid.UUID, data: dict[str, Any]) -> dict[str, Any]:
        with self._sessions() as session:
            row = self._get(session, user_id, ref_id, "write")
            for key, value in data.items():
                if key not in _EDITABLE:
                    continue
                if key == "title" and not (value or "").strip():
                    raise InvalidInputError("A reference needs a title")
                if key == "entry_type" and value not in ENTRY_TYPES:
                    raise InvalidInputError(f"entry_type must be one of {', '.join(ENTRY_TYPES)}")
                if key == "citekey":
                    if not value or not str(value).strip():
                        raise InvalidInputError("citekey cannot be empty")
                    taken = self._taken_keys(session, user_id, row.project_id, row.workspace_id)
                    if value != row.citekey and value in taken:
                        raise InvalidInputError("That citekey is already used in this collection")
                setattr(row, key, _cut(value) if key in ("volume", "issue", "pages") else value)
            session.commit()
            return ref_out(row)

    def delete(self, user_id: uuid.UUID, ref_id: uuid.UUID) -> None:
        with self._sessions() as session:
            row = self._get(session, user_id, ref_id, "write")
            session.delete(row)
            session.commit()

    # ---- from papers / import -------------------------------------------------------------------

    def from_papers(
        self,
        user_id: uuid.UUID,
        paper_ids: list[uuid.UUID],
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        self._access.require_papers(user_id, paper_ids)
        with self._sessions() as session:
            ws = self._scope(session, user_id, project_id, workspace_id, "write")
            existing = self._existing_identities(session, user_id, project_id, workspace_id)
            taken = self._taken_keys(session, user_id, project_id, workspace_id)
            created, skipped = [], []
            for paper_id in dict.fromkeys(paper_ids):
                paper = session.get(Paper, paper_id)
                if paper is None:
                    continue
                ref = ref_from_paper(paper)
                if any(k in existing for k in _identity(ref)):
                    skipped.append(str(paper_id))
                    continue
                row = self._add(session, user_id, ref, project_id, ws, taken, paper_id)
                existing.update(_identity(ref))
                created.append(row)
            session.commit()
            return {"created": [ref_out(r) for r in created], "skipped_duplicates": skipped}

    def _existing_identities(
        self,
        session: Session,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
    ) -> set[str]:
        out: set[str] = set()
        for row in session.scalars(self._query(session, user_id, project_id, workspace_id)):
            out.update(_identity(to_ref(row)))
        return out

    def import_text(
        self,
        user_id: uuid.UUID,
        text: str,
        fmt: str | None = None,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
        skip_duplicates: bool = True,
    ) -> dict[str, Any]:
        if len(text) > MAX_IMPORT_CHARS:
            raise InvalidInputError("The file is too large to import")
        fmt = fmt or detect_format(text)
        if fmt not in FORMATS:
            raise InvalidInputError("Could not recognise the format; use BibTeX, RIS or CSL-JSON")
        refs, errors = parse(text, fmt)
        if not refs and errors:
            raise InvalidInputError("No references could be read: " + "; ".join(errors[:5]))
        with self._sessions() as session:
            ws = self._scope(session, user_id, project_id, workspace_id, "write")
            existing = self._existing_identities(session, user_id, project_id, workspace_id)
            taken = self._taken_keys(session, user_id, project_id, workspace_id)
            created, skipped = [], []
            for ref in refs[:5000]:
                keys = _identity(ref)
                if skip_duplicates and any(k in existing for k in keys):
                    skipped.append(ref.title)
                    continue
                paper_id = self._match_paper(session, user_id, ref)
                created.append(self._add(session, user_id, ref, project_id, ws, taken, paper_id))
                existing.update(keys)
            session.commit()
            return {
                "format": fmt,
                "created": len(created),
                "skipped_duplicates": skipped,
                "errors": errors,
                "references": [ref_out(r) for r in created[:200]],
            }

    def _match_paper(self, session: Session, user_id: uuid.UUID, ref: Ref) -> uuid.UUID | None:
        """Link an imported reference to a paper the user can already read (same DOI/arXiv)."""
        doi, arxiv = normalize_doi(ref.doi), normalize_arxiv(ref.arxiv_id)
        if not doi and not arxiv:
            return None
        conds = []
        if doi:
            conds.append(func.lower(Paper.doi) == doi)
        if arxiv:
            conds.append(Paper.arxiv_id == arxiv)
        return session.scalar(
            select(Paper.id)
            .where(or_(*conds), Paper.id.in_(accessible_paper_ids_query(user_id)))
            .limit(1)
        )

    # ---- output ---------------------------------------------------------------------------------

    def _selected(
        self,
        session: Session,
        user_id: uuid.UUID,
        ids: list[uuid.UUID] | None,
        project_id: uuid.UUID | None,
        workspace_id: uuid.UUID | None,
    ) -> list[BibReference]:
        if ids:
            rows = [self._get(session, user_id, i, "read") for i in dict.fromkeys(ids)]
            return rows
        stmt = self._query(session, user_id, project_id, workspace_id)
        return list(session.scalars(stmt.order_by(BibReference.created_at)))

    def export(
        self,
        user_id: uuid.UUID,
        fmt: str,
        ids: list[uuid.UUID] | None = None,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> str:
        if fmt not in FORMATS:
            raise InvalidInputError(f"format must be one of {', '.join(FORMATS)}")
        with self._sessions() as session:
            rows = self._selected(session, user_id, ids, project_id, workspace_id)
            return serialise([to_ref(r) for r in rows], fmt)

    def bibliography(
        self,
        user_id: uuid.UUID,
        style: str,
        ids: list[uuid.UUID] | None = None,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Numbered styles keep the given (citation) order; others sort alphabetically."""
        if style not in STYLES:
            raise InvalidInputError(f"style must be one of {', '.join(STYLES)}")
        with self._sessions() as session:
            rows = self._selected(session, user_id, ids, project_id, workspace_id)
            pairs = [(to_ref(r), r) for r in rows]
            ordered_refs = sort_bibliography([p[0] for p in pairs], style)
            index = {id(ref): row for ref, row in pairs}
            entries = []
            for number, ref in enumerate(ordered_refs, 1):
                row = index[id(ref)]
                entries.append(
                    {
                        "id": str(row.id),
                        "number": number,
                        "citekey": row.citekey,
                        "text": format_reference(ref, style, number),
                        "html": format_reference(ref, style, number, html=True),
                        "in_text": in_text(ref, style, number),
                    }
                )
            return {"style": style, "entries": entries}

    def duplicates(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> list[list[dict[str, Any]]]:
        with self._sessions() as session:
            rows = list(session.scalars(self._query(session, user_id, project_id, workspace_id)))
        parent = list(range(len(rows)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        seen: dict[str, int] = {}
        for index, row in enumerate(rows):
            for key in _identity(to_ref(row)):
                if key in seen:
                    parent[find(index)] = find(seen[key])
                else:
                    seen[key] = index
        groups: dict[int, list[BibReference]] = {}
        for index, row in enumerate(rows):
            groups.setdefault(find(index), []).append(row)
        return [[ref_out(r) for r in g] for g in groups.values() if len(g) > 1]

    def merge(
        self, user_id: uuid.UUID, keep_id: uuid.UUID, remove_ids: list[uuid.UUID]
    ) -> dict[str, Any]:
        """Fill the kept reference's empty fields from the others, then delete the others."""
        with self._sessions() as session:
            keep = self._get(session, user_id, keep_id, "write")
            for rid in dict.fromkeys(remove_ids):
                if rid == keep_id:
                    continue
                other = self._get(session, user_id, rid, "write")
                for key in _EDITABLE:
                    if key in ("citekey", "title"):
                        continue
                    if getattr(keep, key) in (None, "", []) and getattr(other, key) not in (
                        None,
                        "",
                        [],
                    ):
                        setattr(keep, key, getattr(other, key))
                keep.tags = sorted(set(keep.tags or []) | set(other.tags or []))
                keep.paper_id = keep.paper_id or other.paper_id
                session.delete(other)
            session.commit()
            return ref_out(keep)


def _cut(value: Any) -> Any:
    return str(value)[:32] if value not in (None, "") else None
