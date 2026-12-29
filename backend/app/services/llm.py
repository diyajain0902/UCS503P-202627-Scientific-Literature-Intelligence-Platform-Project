"""One entry point for structured generation: per-task options, retries on malformed output,
and a usage log (task, model, latency, tokens; never prompt text).

Any provider implementing ``GenerationProvider`` can be plugged in (ADR-0001 keeps it local).
"""

import logging
import time
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, MalformedModelOutputError
from app.db.platform_models import LLMCall
from app.generation.provider import GenerationProvider, GenerationRequest, GenerationResult

logger = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

RETRY_TEMPERATURE = 0.3


class LLMService:
    def __init__(
        self,
        provider: GenerationProvider,
        session_factory: sessionmaker[Session] | None = None,
        max_retries: int = 1,
        task_options: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._provider = provider
        self._sessions = session_factory
        self._max_retries = max_retries
        self._task_options = task_options or {}

    @property
    def model_name(self) -> str:
        return self._provider.model_name

    @property
    def options(self) -> dict[str, Any]:
        return dict(self._provider.options)

    def structured(
        self,
        task: str,
        system: str,
        prompt: str,
        output: type[M],
        schema: dict[str, Any] | None = None,
    ) -> tuple[M, GenerationResult]:
        """Generate JSON matching ``output``; retry with a little temperature if it does not."""
        overrides = dict(self._task_options.get(task, {}))
        attempts = self._max_retries + 1
        last: AppError | None = None
        for attempt in range(attempts):
            if attempt:
                overrides = {**overrides, "temperature": RETRY_TEMPERATURE}
                seed = self._provider.options.get("seed")
                if isinstance(seed, int):
                    overrides["seed"] = seed + attempt
            request = GenerationRequest(
                system, prompt, schema or output.model_json_schema(), overrides or None
            )
            started = time.perf_counter()
            try:
                result = self._provider.generate(request)
            except AppError as exc:
                self._record(task, False, exc.code, started, None)
                raise
            try:
                parsed = output.model_validate_json(result.text)
            except ValidationError:
                detail = " (cut off at the token limit)" if result.truncated else ""
                last = MalformedModelOutputError(
                    f"The model's output did not match the required format{detail}"
                )
                self._record(task, False, last.code, started, result)
                continue
            self._record(task, True, None, started, result)
            return parsed, result
        if last is None:
            raise RuntimeError("last is missing")
        raise last

    def _record(
        self,
        task: str,
        ok: bool,
        error_code: str | None,
        started: float,
        result: GenerationResult | None,
    ) -> None:
        duration = round((time.perf_counter() - started) * 1000, 1)
        logger.info(
            "llm_call",
            extra={"task": task, "ok": ok, "duration_ms": duration, "error_code": error_code},
        )
        if self._sessions is None:
            return
        try:
            with self._sessions() as session:
                session.add(
                    LLMCall(
                        task=task,
                        model=result.model if result else self._provider.model_name,
                        ok=ok,
                        error_code=error_code,
                        duration_ms=duration,
                        prompt_tokens=result.prompt_tokens if result else None,
                        completion_tokens=result.completion_tokens if result else None,
                    )
                )
                session.commit()
        except Exception:  # usage logging must never break a user request
            logger.exception("llm_usage_record_failed")
