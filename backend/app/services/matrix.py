"""Literature matrix: papers x fields, filled by the cited field extractor in a background job.

Every AI cell is either a value with at least one citation to a retrieved passage of that paper
(``found``) or ``Not reported``. Users can overwrite any cell (``manual``); regenerating leaves
manual cells alone unless asked. Columns are presets (``builtin``), custom instructions, or
manual-only custom columns (no instruction: never filled by the model).
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, InvalidInputError, NotFoundError
from app.db.models import Paper
from app.db.platform_models import (
    CellStatus,
    LitMatrix,
    LitMatrixCell,
    LitMatrixColumn,
    LitMatrixRow,
    WorkspacePaper,
)
from app.exports.tables import esc, html_to_pdf, to_csv, to_xlsx
from app.services.access import AccessService, Need
from app.services.background import BackgroundJobService, JobContext
from app.services.extraction import (
    MATRIX_FIELDS,
    NOT_REPORTED,
    FieldExtractor,
    FieldSpec,
    custom_field,
)

JOB_KIND = "matrix_fill"
MAX_ROWS = 200
MAX_COLUMNS = 30
_PRESETS = {f.key: f for f in MATRIX_FIELDS}
_TEXT_CAP = 1200


def presets() -> list[dict[str, str]]:
    return [{"key": f.key, "label": f.label, "description": f.description} for f in MATRIX_FIELDS]


class MatrixService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        access: AccessService,
        extractor: FieldExtractor,
        background: BackgroundJobService,
    ) -> None:
        self._sessions = session_factory
        self._access = access
        self._extractor = extractor
        self._background = background
        background.register(JOB_KIND, self._run_fill)

    # ---- access ---------------------------------------------------------------------------------

    def _matrix(
        self, session: Session, user_id: uuid.UUID, matrix_id: uuid.UUID, need: Need
    ) -> LitMatrix:
        matrix = session.get(LitMatrix, matrix_id)
        if matrix is None:
            raise NotFoundError(f"matrix {matrix_id} not found")
        if matrix.project_id is not None and matrix.workspace_id is None:
            self._access.require_project(session, user_id, matrix.project_id, need)
        else:
            self._access.require_resource(
                session, user_id, matrix.owner_id, matrix.workspace_id, need, "matrix", matrix_id
            )
        return matrix

    # ---- create / read --------------------------------------------------------------------------

    def create(
        self,
        user_id: uuid.UUID,
        name: str,
        paper_ids: list[uuid.UUID],
        columns: list[str],
        custom: list[dict[str, str | None]],
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        name = name.strip()
        if not name:
            raise InvalidInputError("Give the matrix a name")
        unknown = [c for c in columns if c not in _PRESETS]
        if unknown:
            raise InvalidInputError(f"Unknown columns: {', '.join(unknown)}")
        if len(columns) + len(custom) == 0:
            raise InvalidInputError("Choose at least one column")
        if len(columns) + len(custom) > MAX_COLUMNS:
            raise InvalidInputError(f"At most {MAX_COLUMNS} columns")
        self._access.require_papers(user_id, paper_ids)
        with self._sessions() as session:
            if project_id is not None:
                workspace_id = self._access.require_project(
                    session, user_id, project_id, "write"
                ).workspace_id
            elif workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "write")
            matrix = LitMatrix(
                owner_id=user_id, workspace_id=workspace_id, project_id=project_id, name=name[:200]
            )
            session.add(matrix)
            session.flush()
            for position, key in enumerate(dict.fromkeys(columns)):
                spec = _PRESETS[key]
                session.add(
                    LitMatrixColumn(
                        matrix_id=matrix.id,
                        key=key,
                        label=spec.label,
                        kind="builtin",
                        position=position,
                    )
                )
            offset = len(columns)
            for index, item in enumerate(custom):
                self._new_custom(session, matrix.id, item, offset + index)
            session.flush()
            self._add_rows(session, user_id, matrix, paper_ids)
            session.commit()
            matrix_id = matrix.id
        return self.get(user_id, matrix_id)

    @staticmethod
    def _new_custom(
        session: Session, matrix_id: uuid.UUID, item: dict[str, str | None], position: int
    ) -> LitMatrixColumn:
        label = " ".join(str(item.get("label") or "").split())[:120]
        if not label:
            raise InvalidInputError("Custom columns need a label")
        instruction = " ".join(str(item.get("instruction") or "").split())[:300] or None
        base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or "column"
        key = f"custom_{base}"
        taken = set(
            session.scalars(
                select(LitMatrixColumn.key).where(LitMatrixColumn.matrix_id == matrix_id)
            )
        )
        n = 2
        while key in taken:
            key = f"custom_{base}_{n}"
            n += 1
        column = LitMatrixColumn(
            matrix_id=matrix_id,
            key=key,
            label=label,
            kind="custom",
            instruction=instruction,
            position=position,
        )
        session.add(column)
        return column

    def _add_rows(
        self, session: Session, user_id: uuid.UUID, matrix: LitMatrix, paper_ids: list[uuid.UUID]
    ) -> int:
        existing = set(
            session.scalars(
                select(LitMatrixRow.paper_id).where(LitMatrixRow.matrix_id == matrix.id)
            )
        )
        count = (
            session.scalar(
                select(func.count())
                .select_from(LitMatrixRow)
                .where(LitMatrixRow.matrix_id == matrix.id)
            )
            or 0
        )
        new = [p for p in dict.fromkeys(paper_ids) if p not in existing]
        if count + len(new) > MAX_ROWS:
            raise InvalidInputError(f"A matrix holds at most {MAX_ROWS} papers")
        columns = list(
            session.scalars(select(LitMatrixColumn).where(LitMatrixColumn.matrix_id == matrix.id))
        )
        for offset, paper_id in enumerate(new):
            if (
                matrix.workspace_id is not None
                and session.get(WorkspacePaper, (matrix.workspace_id, paper_id)) is None
            ):
                session.add(
                    WorkspacePaper(
                        workspace_id=matrix.workspace_id, paper_id=paper_id, added_by=user_id
                    )
                )
            row = LitMatrixRow(matrix_id=matrix.id, paper_id=paper_id, position=count + offset)
            session.add(row)
            session.flush()
            for column in columns:
                session.add(
                    LitMatrixCell(row_id=row.id, column_id=column.id, status=_initial(column))
                )
        return len(new)

    def list_matrices(
        self,
        user_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            stmt = select(LitMatrix)
            if project_id is not None:
                self._access.require_project(session, user_id, project_id, "read")
                stmt = stmt.where(LitMatrix.project_id == project_id)
            elif workspace_id is not None:
                self._access.require_workspace(session, user_id, workspace_id, "read")
                stmt = stmt.where(LitMatrix.workspace_id == workspace_id)
            else:
                stmt = stmt.where(LitMatrix.owner_id == user_id, LitMatrix.workspace_id.is_(None))
            out = []
            for matrix in session.scalars(stmt.order_by(LitMatrix.updated_at.desc())):
                rows = (
                    session.scalar(
                        select(func.count())
                        .select_from(LitMatrixRow)
                        .where(LitMatrixRow.matrix_id == matrix.id)
                    )
                    or 0
                )
                out.append(
                    {
                        "id": str(matrix.id),
                        "name": matrix.name,
                        "rows": rows,
                        "project_id": _s(matrix.project_id),
                        "workspace_id": _s(matrix.workspace_id),
                        "updated_at": matrix.updated_at.isoformat(),
                    }
                )
            return out

    def get(self, user_id: uuid.UUID, matrix_id: uuid.UUID) -> dict[str, Any]:
        with self._sessions() as session:
            matrix = self._matrix(session, user_id, matrix_id, "read")
            return self._out(session, matrix)

    def _out(self, session: Session, matrix: LitMatrix) -> dict[str, Any]:
        columns = list(
            session.scalars(
                select(LitMatrixColumn)
                .where(LitMatrixColumn.matrix_id == matrix.id)
                .order_by(LitMatrixColumn.position)
            )
        )
        rows = session.execute(
            select(LitMatrixRow, Paper)
            .join(Paper, Paper.id == LitMatrixRow.paper_id)
            .where(LitMatrixRow.matrix_id == matrix.id)
            .order_by(LitMatrixRow.position)
        ).all()
        cells = session.scalars(
            select(LitMatrixCell)
            .join(LitMatrixRow, LitMatrixRow.id == LitMatrixCell.row_id)
            .where(LitMatrixRow.matrix_id == matrix.id)
        )
        by_row: dict[uuid.UUID, dict[str, Any]] = {}
        counts = {s.value: 0 for s in CellStatus}
        for cell in cells:
            counts[cell.status] = counts.get(cell.status, 0) + 1
            by_row.setdefault(cell.row_id, {})[str(cell.column_id)] = {
                "id": str(cell.id),
                "value": cell.value,
                "status": cell.status,
                "citations": cell.citations or [],
                "source": cell.source,
                "model": cell.model,
                "error": cell.error,
                "updated_at": cell.updated_at.isoformat(),
            }
        return {
            "id": str(matrix.id),
            "name": matrix.name,
            "project_id": _s(matrix.project_id),
            "workspace_id": _s(matrix.workspace_id),
            "owner_id": str(matrix.owner_id),
            "updated_at": matrix.updated_at.isoformat(),
            "status_counts": counts,
            "columns": [
                {
                    "id": str(c.id),
                    "key": c.key,
                    "label": c.label,
                    "kind": c.kind,
                    "instruction": c.instruction,
                    "ai": c.kind == "builtin" or bool(c.instruction),
                }
                for c in columns
            ],
            "rows": [
                {
                    "id": str(r.id),
                    "paper_id": str(p.id),
                    "title": p.title,
                    "authors": p.authors or [],
                    "year": p.year or (p.published_at.year if p.published_at else None),
                    "venue": p.venue,
                    "has_full_text": p.document is not None,
                    "cells": by_row.get(r.id, {}),
                }
                for r, p in rows
            ],
        }

    # ---- edits ----------------------------------------------------------------------------------

    def rename(self, user_id: uuid.UUID, matrix_id: uuid.UUID, name: str) -> dict[str, Any]:
        with self._sessions() as session:
            matrix = self._matrix(session, user_id, matrix_id, "write")
            if not name.strip():
                raise InvalidInputError("Give the matrix a name")
            matrix.name = name.strip()[:200]
            session.commit()
        return self.get(user_id, matrix_id)

    def delete(self, user_id: uuid.UUID, matrix_id: uuid.UUID) -> None:
        with self._sessions() as session:
            matrix = self._matrix(session, user_id, matrix_id, "write")
            if matrix.workspace_id is not None and matrix.owner_id != user_id:
                self._access.require_workspace(session, user_id, matrix.workspace_id, "manage")
            session.delete(matrix)
            session.commit()

    def add_papers(
        self, user_id: uuid.UUID, matrix_id: uuid.UUID, paper_ids: list[uuid.UUID]
    ) -> dict[str, Any]:
        self._access.require_papers(user_id, paper_ids)
        with self._sessions() as session:
            matrix = self._matrix(session, user_id, matrix_id, "write")
            self._add_rows(session, user_id, matrix, paper_ids)
            matrix.updated_at = datetime.now(UTC)
            session.commit()
        return self.get(user_id, matrix_id)

    def remove_row(self, user_id: uuid.UUID, matrix_id: uuid.UUID, row_id: uuid.UUID) -> None:
        with self._sessions() as session:
            self._matrix(session, user_id, matrix_id, "write")
            result = session.execute(
                delete(LitMatrixRow).where(
                    LitMatrixRow.id == row_id, LitMatrixRow.matrix_id == matrix_id
                )
            )
            if not getattr(result, "rowcount", 0):
                raise NotFoundError(f"row {row_id} not found")
            session.commit()

    def add_column(
        self,
        user_id: uuid.UUID,
        matrix_id: uuid.UUID,
        preset: str | None,
        label: str | None,
        instruction: str | None,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            matrix = self._matrix(session, user_id, matrix_id, "write")
            existing = list(
                session.scalars(
                    select(LitMatrixColumn).where(LitMatrixColumn.matrix_id == matrix.id)
                )
            )
            if len(existing) >= MAX_COLUMNS:
                raise InvalidInputError(f"At most {MAX_COLUMNS} columns")
            position = max((c.position for c in existing), default=-1) + 1
            if preset:
                if preset not in _PRESETS:
                    raise InvalidInputError(f"Unknown column {preset}")
                if any(c.key == preset for c in existing):
                    raise InvalidInputError("That column is already in the matrix")
                column = LitMatrixColumn(
                    matrix_id=matrix.id,
                    key=preset,
                    label=_PRESETS[preset].label,
                    kind="builtin",
                    position=position,
                )
                session.add(column)
            else:
                column = self._new_custom(
                    session, matrix.id, {"label": label, "instruction": instruction}, position
                )
            session.flush()
            for row_id in session.scalars(
                select(LitMatrixRow.id).where(LitMatrixRow.matrix_id == matrix.id)
            ):
                session.add(
                    LitMatrixCell(row_id=row_id, column_id=column.id, status=_initial(column))
                )
            session.commit()
        return self.get(user_id, matrix_id)

    def remove_column(self, user_id: uuid.UUID, matrix_id: uuid.UUID, column_id: uuid.UUID) -> None:
        with self._sessions() as session:
            self._matrix(session, user_id, matrix_id, "write")
            result = session.execute(
                delete(LitMatrixColumn).where(
                    LitMatrixColumn.id == column_id, LitMatrixColumn.matrix_id == matrix_id
                )
            )
            if not getattr(result, "rowcount", 0):
                raise NotFoundError(f"column {column_id} not found")
            session.commit()

    def set_cell(
        self, user_id: uuid.UUID, matrix_id: uuid.UUID, cell_id: uuid.UUID, value: str | None
    ) -> dict[str, Any]:
        """A human edit. Clearing the value returns the cell to the model (pending)."""
        with self._sessions() as session:
            self._matrix(session, user_id, matrix_id, "write")
            cell = session.scalar(
                select(LitMatrixCell)
                .join(LitMatrixRow, LitMatrixRow.id == LitMatrixCell.row_id)
                .where(LitMatrixCell.id == cell_id, LitMatrixRow.matrix_id == matrix_id)
            )
            if cell is None:
                raise NotFoundError(f"cell {cell_id} not found")
            text = (value or "").strip()
            column = session.get(LitMatrixColumn, cell.column_id)
            if text:
                cell.value, cell.status, cell.source = text[:10000], CellStatus.MANUAL.value, "user"
                cell.citations, cell.model, cell.error = [], None, None
            else:
                cell.value, cell.citations, cell.source, cell.error = None, [], "ai", None
                cell.status = _initial(column) if column else CellStatus.PENDING.value
            cell.updated_by = user_id
            session.commit()
            return {"id": str(cell.id), "value": cell.value, "status": cell.status}

    # ---- filling --------------------------------------------------------------------------------

    def fill(
        self,
        user_id: uuid.UUID,
        matrix_id: uuid.UUID,
        regenerate: bool = False,
        row_ids: list[uuid.UUID] | None = None,
        column_ids: list[uuid.UUID] | None = None,
        include_manual: bool = False,
    ) -> dict[str, Any]:
        """Queue a background fill. ``regenerate`` re-runs the model on already-filled cells
        (bypassing the cache); manual cells are kept unless ``include_manual``."""
        with self._sessions() as session:
            self._matrix(session, user_id, matrix_id, "write")
            stmt = (
                select(LitMatrixCell, LitMatrixColumn)
                .join(LitMatrixColumn, LitMatrixColumn.id == LitMatrixCell.column_id)
                .join(LitMatrixRow, LitMatrixRow.id == LitMatrixCell.row_id)
                .where(LitMatrixRow.matrix_id == matrix_id)
            )
            if row_ids:
                stmt = stmt.where(LitMatrixRow.id.in_(row_ids))
            if column_ids:
                stmt = stmt.where(LitMatrixColumn.id.in_(column_ids))
            queued = 0
            for cell, column in session.execute(stmt).all():
                if not (column.kind == "builtin" or column.instruction):
                    continue
                if cell.status == CellStatus.MANUAL.value and not include_manual:
                    continue
                if regenerate or cell.status in (CellStatus.PENDING.value, CellStatus.ERROR.value):
                    cell.status, cell.error = CellStatus.PENDING.value, None
                    queued += 1
            session.commit()
        if queued == 0:
            return {"queued_cells": 0, "job": None}
        job = self._background.submit(
            user_id,
            JOB_KIND,
            {"matrix_id": str(matrix_id), "regenerate": regenerate},
            {"type": "matrix", "id": str(matrix_id)},
        )
        return {"queued_cells": queued, "job": {"id": str(job.id), "status": job.status}}

    def _run_fill(self, ctx: JobContext) -> None:
        matrix_id = uuid.UUID(str(ctx.params["matrix_id"]))
        regenerate = bool(ctx.params.get("regenerate"))
        with self._sessions() as session:
            pending = session.execute(
                select(LitMatrixRow.id, LitMatrixRow.paper_id, LitMatrixColumn)
                .join(LitMatrixCell, LitMatrixCell.row_id == LitMatrixRow.id)
                .join(LitMatrixColumn, LitMatrixColumn.id == LitMatrixCell.column_id)
                .where(
                    LitMatrixRow.matrix_id == matrix_id,
                    LitMatrixCell.status == CellStatus.PENDING.value,
                )
                .order_by(LitMatrixRow.position, LitMatrixColumn.position)
            ).all()
            work: dict[tuple[uuid.UUID, uuid.UUID], list[tuple[uuid.UUID, FieldSpec]]] = {}
            for row_id, paper_id, column in pending:
                spec = _spec(column)
                if spec is not None:
                    work.setdefault((row_id, paper_id), []).append((column.id, spec))
        total = len(work)
        for done, ((row_id, paper_id), items) in enumerate(work.items()):
            ctx.progress(done / max(total, 1), f"Paper {done + 1} of {total}")
            specs = [spec for _, spec in items]
            try:
                if regenerate:
                    self._extractor.invalidate(paper_id, specs)
                values = self._extractor.extract(paper_id, specs)
                error = None
            except AppError as exc:
                values, error = {}, exc.message
            with self._sessions() as session:
                for column_id, spec in items:
                    cell = session.scalar(
                        select(LitMatrixCell).where(
                            LitMatrixCell.row_id == row_id, LitMatrixCell.column_id == column_id
                        )
                    )
                    if cell is None or cell.status != CellStatus.PENDING.value:
                        continue  # removed or edited by a person meanwhile
                    found = values.get(spec.key)
                    if found is None:
                        cell.status, cell.error = CellStatus.ERROR.value, error or "No result"
                        continue
                    cell.value = found.value
                    cell.status = (
                        CellStatus.FOUND.value
                        if found.status == "found"
                        else CellStatus.NOT_REPORTED.value
                    )
                    cell.citations = [_trim(c) for c in found.citations]
                    cell.model, cell.source, cell.error = found.model, "ai", None
                session.commit()
        ctx.progress(1.0, f"Filled {total} paper(s)")
        ctx.result("matrix", matrix_id)

    # ---- export ---------------------------------------------------------------------------------

    def export(self, user_id: uuid.UUID, matrix_id: uuid.UUID, fmt: str) -> tuple[bytes, str, str]:
        data = self.get(user_id, matrix_id)
        headers = ["Paper", "Authors", "Year", "Venue"] + [c["label"] for c in data["columns"]]
        rows = []
        for row in data["rows"]:
            values = []
            for column in data["columns"]:
                cell = row["cells"].get(column["id"]) or {}
                values.append(_cell_text(cell))
            rows.append(
                [
                    row["title"],
                    "; ".join(row["authors"][:10]),
                    row["year"] or "",
                    row["venue"] or "",
                    *values,
                ]
            )
        slug = re.sub(r"[^A-Za-z0-9]+", "-", data["name"]).strip("-")[:60] or "matrix"
        notes = [
            f"Literature matrix “{data['name']}” exported "
            f"{datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} from SLIP.",
            "AI-extracted cells cite page numbers of the retrieved passages [p. n]; "
            "“Not reported” means no supporting passage was found in the paper's text "
            "(or no full text is available). Cells marked (edited) were written by a person.",
        ]
        if fmt == "csv":
            return to_csv(headers, rows), "text/csv; charset=utf-8", f"{slug}.csv"
        if fmt == "xlsx":
            widths = [40, 28, 8, 24] + [36] * len(data["columns"])
            return (
                to_xlsx(data["name"], headers, rows, notes, widths),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"{slug}.xlsx",
            )
        if fmt == "pdf":
            head = "".join(f"<th>{esc(h)}</th>" for h in headers)
            body = "".join(
                "<tr>" + "".join(f"<td>{esc(v)}</td>" for v in r) + "</tr>" for r in rows
            )
            html = (
                f"<h1>{esc(data['name'])}</h1>"
                + "".join(f"<p class='muted'>{esc(n)}</p>" for n in notes)
                + f"<table><tr>{head}</tr>{body}</table>"
            )
            return html_to_pdf(html, landscape=True), "application/pdf", f"{slug}.pdf"
        raise InvalidInputError("format must be csv, xlsx or pdf")


def _initial(column: LitMatrixColumn) -> str:
    """Manual-only columns start empty-and-manual; AI columns start pending."""
    if column.kind == "builtin" or column.instruction:
        return CellStatus.PENDING.value
    return CellStatus.MANUAL.value


def _spec(column: LitMatrixColumn) -> FieldSpec | None:
    if column.kind == "builtin":
        return _PRESETS.get(column.key)
    if column.instruction:
        return custom_field(column.key, column.label, column.instruction)
    return None


def _trim(citation: dict[str, object]) -> dict[str, object]:
    out = dict(citation)
    text = str(out.get("text") or "")
    if len(text) > _TEXT_CAP:
        out["text"] = text[:_TEXT_CAP] + "…"
    return out


def _cell_text(cell: dict[str, Any]) -> str:
    status = cell.get("status")
    if status in (None, CellStatus.PENDING.value):
        return ""
    if status == CellStatus.ERROR.value:
        return "(extraction failed)"
    if status == CellStatus.NOT_REPORTED.value:
        return NOT_REPORTED
    value = str(cell.get("value") or "")
    if status == CellStatus.MANUAL.value:
        return f"{value} (edited)" if value else ""
    pages = sorted(
        {
            str(c.get("page_start"))
            for c in cell.get("citations") or []
            if c.get("page_start") is not None
        }
    )
    return f"{value} [p. {', '.join(pages)}]" if pages else value


def _s(value: uuid.UUID | None) -> str | None:
    return str(value) if value else None
