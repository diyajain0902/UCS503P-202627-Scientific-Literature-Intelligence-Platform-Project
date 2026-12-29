"""Generic background jobs for long-running AI work (matrix filling, gap analysis, claim
verification, literature reviews, ...). Extends the in-process approach of ADR-0005 to any job kind:
jobs are persisted with status, progress and error; handlers are registered by kind; failed jobs
can be retried with the same parameters; jobs interrupted by a restart are marked failed.
"""

import logging
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, ConflictError, NotFoundError
from app.db.platform_models import BackgroundJob, BackgroundJobStatus

logger = logging.getLogger(__name__)

INTERRUPTED = "Interrupted by a server restart; retry the job."


@dataclass
class JobContext:
    job_id: uuid.UUID
    user_id: uuid.UUID
    params: dict[str, object]
    _service: "BackgroundJobService"

    def progress(self, fraction: float, message: str | None = None) -> None:
        self._service.set_progress(self.job_id, fraction, message)

    def result(self, ref_type: str, ref_id: object) -> None:
        self._service.set_result(self.job_id, {"type": ref_type, "id": str(ref_id)})


Handler = Callable[[JobContext], None]


class BackgroundJobService:
    def __init__(self, session_factory: sessionmaker[Session], workers: int = 2) -> None:
        self._sessions = session_factory
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="bg")
        self._handlers: dict[str, Handler] = {}
        self.synchronous = False
        """Tests set this to run jobs inline (deterministic, no polling)."""

    def register(self, kind: str, handler: Handler) -> None:
        self._handlers[kind] = handler

    def submit(
        self,
        user_id: uuid.UUID,
        kind: str,
        params: dict[str, object],
        result_ref: dict[str, object] | None = None,
    ) -> BackgroundJob:
        if kind not in self._handlers:
            raise ValueError(f"no handler registered for {kind}")
        with self._sessions() as session:
            job = BackgroundJob(
                user_id=user_id,
                kind=kind,
                params=params,
                result_ref=result_ref or {},
                status=BackgroundJobStatus.QUEUED.value,
                progress=0.0,
                attempts=0,
            )
            session.add(job)
            session.commit()
            job_id = job.id
        self._dispatch(job_id)
        return self.get(job_id, user_id)

    def _dispatch(self, job_id: uuid.UUID) -> Future[None] | None:
        if self.synchronous:
            self._run(job_id)
            return None
        return self._executor.submit(self._run, job_id)

    def _run(self, job_id: uuid.UUID) -> None:
        with self._sessions() as session:
            job = session.get(BackgroundJob, job_id)
            if job is None:
                return
            job.status = BackgroundJobStatus.RUNNING.value
            job.attempts += 1
            job.started_at = datetime.now(UTC)
            job.error = None
            session.commit()
            ctx = JobContext(job.id, job.user_id, dict(job.params), self)
            handler = self._handlers[job.kind]
            kind = job.kind
        try:
            handler(ctx)
        except AppError as exc:
            logger.info("background_job_failed", extra={"job_id": str(job_id), "code": exc.code})
            self._finish(job_id, BackgroundJobStatus.FAILED, exc.message)
            return
        except Exception:
            logger.exception("background_job_crashed", extra={"job_id": str(job_id), "kind": kind})
            self._finish(job_id, BackgroundJobStatus.FAILED, "Unexpected error; see server logs.")
            return
        self._finish(job_id, BackgroundJobStatus.COMPLETED, None)

    def _finish(self, job_id: uuid.UUID, status: BackgroundJobStatus, error: str | None) -> None:
        with self._sessions() as session:
            job = session.get(BackgroundJob, job_id)
            if job is None:
                return
            job.status = status.value
            job.error = error[:2000] if error else None
            job.finished_at = datetime.now(UTC)
            if status == BackgroundJobStatus.COMPLETED:
                job.progress = 1.0
            session.commit()

    def set_progress(self, job_id: uuid.UUID, fraction: float, message: str | None) -> None:
        with self._sessions() as session:
            job = session.get(BackgroundJob, job_id)
            if job is None:
                return
            job.progress = max(0.0, min(1.0, fraction))
            if message is not None:
                job.message = message[:500]
            session.commit()

    def set_result(self, job_id: uuid.UUID, ref: dict[str, object]) -> None:
        with self._sessions() as session:
            job = session.get(BackgroundJob, job_id)
            if job is not None:
                job.result_ref = ref
                session.commit()

    def get(self, job_id: uuid.UUID, user_id: uuid.UUID) -> BackgroundJob:
        with self._sessions() as session:
            job = session.get(BackgroundJob, job_id)
        if job is None or job.user_id != user_id:
            raise NotFoundError(f"job {job_id} not found")
        return job

    def list_jobs(
        self, user_id: uuid.UUID, limit: int = 30, kind: str | None = None
    ) -> list[BackgroundJob]:
        statement = select(BackgroundJob).where(BackgroundJob.user_id == user_id)
        if kind:
            statement = statement.where(BackgroundJob.kind == kind)
        with self._sessions() as session:
            return list(
                session.scalars(statement.order_by(BackgroundJob.created_at.desc()).limit(limit))
            )

    def retry(self, job_id: uuid.UUID, user_id: uuid.UUID) -> BackgroundJob:
        job = self.get(job_id, user_id)
        if job.status != BackgroundJobStatus.FAILED.value:
            raise ConflictError(f"Only failed jobs can be retried (job is {job.status})")
        with self._sessions() as session:
            row = session.get(BackgroundJob, job_id)
            if row is None:
                raise RuntimeError("row is missing")
            row.status = BackgroundJobStatus.QUEUED.value
            row.progress = 0.0
            row.error = None
            row.finished_at = None
            session.commit()
        self._dispatch(job_id)
        return self.get(job_id, user_id)

    def fail_interrupted(self) -> int:
        with self._sessions() as session:
            result = session.execute(
                update(BackgroundJob)
                .where(
                    BackgroundJob.status.in_(
                        [BackgroundJobStatus.QUEUED.value, BackgroundJobStatus.RUNNING.value]
                    )
                )
                .values(
                    status=BackgroundJobStatus.FAILED.value,
                    error=INTERRUPTED,
                    finished_at=datetime.now(UTC),
                )
            )
            session.commit()
        return int(getattr(result, "rowcount", 0) or 0)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
