"""Grounded question answering (FR-09, FR-10, FR-11, FR-18).

Flow: validate -> retrieve -> drop passages below the relevance threshold (abstain early if none
remain) -> bounded, delimited context -> local model with a JSON schema -> schema validation ->
citation check -> persist. Every outcome except invalid input is persisted, including errors, so
history reflects what users saw.
"""

import logging
import time
import uuid
from dataclasses import dataclass, replace
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.errors import AppError, InvalidInputError, MalformedModelOutputError, NotFoundError
from app.db.models import Answer, AnswerCitation, AnswerEvidence, AnswerStatus, Query
from app.generation.citations import CheckedAnswer, check_citations
from app.generation.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    EvidencePassage,
    ModelAnswer,
    answer_json_schema,
    build_prompt,
)
from app.generation.provider import GenerationProvider, GenerationRequest, GenerationResult
from app.retrieval.search import ChunkHit
from app.services.search import SearchResult, SearchService

logger = logging.getLogger(__name__)

NO_RELEVANT_PASSAGES = "No passage in the corpus was relevant enough to answer this question."
MODEL_ABSTAINED = (
    "The retrieved passages do not contain enough information to answer this question."
)
NO_VALID_CITATIONS = (
    "The model's answer cited no passage it was given, so it was withheld as unsupported."
)

RETRY_TEMPERATURE = 0.4
"""Decoding temperature for the one self-contradiction retry in ``_generate``.

Measured on qwen2.5:3b (see docs/evaluation/known-failure-modes.md FM-08): a question with
excellent supporting evidence could deterministically produce ``{"claims": [], "status":
"answered"}`` at temperature 0 regardless of retries with the same settings, while 0.4 and above
reliably produced a correctly cited answer from the same prompt."""


def _parse_answer(generation: GenerationResult) -> ModelAnswer:
    try:
        return ModelAnswer.model_validate_json(generation.text)
    except ValidationError as exc:
        detail = " (output was cut off at the token limit)" if generation.truncated else ""
        raise MalformedModelOutputError(
            f"The model's output did not match the required answer format{detail}"
        ) from exc


@dataclass(frozen=True)
class QALimits:
    default_top_k: int
    max_top_k: int
    max_question_chars: int
    min_score: float
    max_context_chars: int


@dataclass(frozen=True)
class _Evidence:
    passage: EvidencePassage
    hit: ChunkHit
    rank: int


@dataclass
class _Outcome:
    status: AnswerStatus
    reason: str | None
    checked: CheckedAnswer | None = None
    generation: GenerationResult | None = None


def _select_evidence(hits: list[ChunkHit], min_score: float, max_chars: int) -> list[_Evidence]:
    """Keep passages above the threshold, in rank order, within the context character budget."""
    selected: list[_Evidence] = []
    used = 0
    for rank, hit in enumerate(hits, start=1):
        if hit.score < min_score:
            continue
        if used + len(hit.chunk.text) > max_chars and selected:
            break
        used += len(hit.chunk.text)
        label = f"P{len(selected) + 1}"
        selected.append(
            _Evidence(
                passage=EvidencePassage(
                    label=label,
                    text=hit.chunk.text,
                    paper_title=hit.paper.title,
                    page_start=hit.chunk.page_start,
                    page_end=hit.chunk.page_end,
                ),
                hit=hit,
                rank=rank,
            )
        )
    return selected


class QAService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        search: SearchService,
        provider: GenerationProvider,
        limits: QALimits,
    ) -> None:
        self._sessions = session_factory
        self._search = search
        self._provider = provider
        self._limits = limits

    def describe(self) -> dict[str, Any]:
        """Configuration that determines answers (recorded in evaluation runs)."""
        return {
            "default_top_k": self._limits.default_top_k,
            "min_score": self._limits.min_score,
            "max_context_chars": self._limits.max_context_chars,
            "generation_model": self._provider.model_name,
            "generation_options": dict(self._provider.options),
            "prompt_version": PROMPT_VERSION,
            "embedding_model": self._search.embedding_model,
            "retrieval": self._search.describe(),
        }

    # ---- asking
    # ---------------------------------------------------------------------------------------

    def ask(
        self,
        question: str,
        top_k: int | None = None,
        paper_ids: list[uuid.UUID] | None = None,
        *,
        user_id: uuid.UUID | None = None,
        allowed_paper_ids: list[uuid.UUID] | None = None,
        project_id: uuid.UUID | None = None,
    ) -> Answer:
        """``allowed_paper_ids``: the asker's access boundary (see ``SearchService.search``)."""
        owner = (user_id, project_id)
        cleaned = " ".join(question.split())
        if not cleaned:
            raise InvalidInputError("question must contain text")
        if len(cleaned) > self._limits.max_question_chars:
            raise InvalidInputError(
                f"question must be at most {self._limits.max_question_chars} characters"
            )
        k = top_k or self._limits.default_top_k
        if not 1 <= k <= self._limits.max_top_k:
            raise InvalidInputError(f"top_k must be between 1 and {self._limits.max_top_k}")

        started = time.perf_counter()
        retrieval = self._search.search(
            cleaned, k, paper_ids, expand_titles=True, allowed_paper_ids=allowed_paper_ids
        )
        evidence = _select_evidence(
            retrieval.hits, self._limits.min_score, self._limits.max_context_chars
        )
        config = self._config(k, paper_ids, retrieval.embedding_model)
        config["expanded_titles"] = list(retrieval.expanded_titles)
        config["named_papers"] = list(retrieval.named_titles)

        if not evidence:
            outcome = _Outcome(AnswerStatus.INSUFFICIENT_EVIDENCE, NO_RELEVANT_PASSAGES)
            return self._persist(
                cleaned, k, paper_ids, outcome, [], config, retrieval, started, owner=owner
            )

        try:
            outcome = self._generate(cleaned, evidence)
        except AppError as exc:
            failed = _Outcome(AnswerStatus.ERROR, exc.message)
            self._persist(
                cleaned, k, paper_ids, failed, evidence, config, retrieval, started, owner=owner
            )
            raise
        return self._persist(
            cleaned, k, paper_ids, outcome, evidence, config, retrieval, started, owner=owner
        )

    def _generate(self, question: str, evidence: list[_Evidence]) -> _Outcome:
        passages = [e.passage for e in evidence]
        prompt = build_prompt(question, passages)
        schema = answer_json_schema()
        generation = self._provider.generate(
            GenerationRequest(system=SYSTEM_PROMPT, prompt=prompt, json_schema=schema)
        )
        parsed = _parse_answer(generation)

        if parsed.status == "answered" and not parsed.claims:
            # Self-contradictory: the system prompt requires "insufficient_evidence" when no
            # passage states the answer, so "answered" with zero claims should never happen.
            logger.warning(
                "model_self_contradiction_retry", extra={"question_chars": len(question)}
            )
            overrides: dict[str, Any] = {"temperature": RETRY_TEMPERATURE}
            retry_seed = self._provider.options.get("seed")
            if isinstance(retry_seed, int):
                overrides["seed"] = retry_seed + 1
            retry_request = GenerationRequest(
                system=SYSTEM_PROMPT, prompt=prompt, json_schema=schema, option_overrides=overrides
            )
            retry = self._provider.generate(retry_request)
            parsed = _parse_answer(retry)
            generation = replace(retry, duration_ms=generation.duration_ms + retry.duration_ms)

        checked = check_citations(parsed, {p.label for p in passages})
        if checked.invalid_citation_count or checked.dropped_claims:
            logger.warning(
                "model_answer_defects",
                extra={
                    "invalid_citations": checked.invalid_citation_count,
                    "dropped_claims": checked.dropped_claims,
                },
            )
        if checked.model_status == "insufficient_evidence":
            return _Outcome(AnswerStatus.INSUFFICIENT_EVIDENCE, MODEL_ABSTAINED, None, generation)
        if not checked.has_supported_claim:
            return _Outcome(
                AnswerStatus.INSUFFICIENT_EVIDENCE, NO_VALID_CITATIONS, None, generation
            )
        return _Outcome(AnswerStatus.ANSWERED, None, checked, generation)

    def _config(
        self, top_k: int, paper_ids: list[uuid.UUID] | None, embedding_model: str
    ) -> dict[str, Any]:
        return {
            "top_k": top_k,
            "paper_ids": [str(p) for p in paper_ids or []],
            "min_score": self._limits.min_score,
            "max_context_chars": self._limits.max_context_chars,
            "embedding_model": embedding_model,
            "generation_model": self._provider.model_name,
            "generation_options": dict(self._provider.options),
            "prompt_version": PROMPT_VERSION,
            "retrieval": self._search.describe(),
        }

    # ---- persistence
    # ----------------------------------------------------------------------------------

    def _persist(
        self,
        question: str,
        top_k: int,
        paper_ids: list[uuid.UUID] | None,
        outcome: _Outcome,
        evidence: list[_Evidence],
        config: dict[str, Any],
        retrieval: SearchResult,
        started: float,
        owner: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None),
    ) -> Answer:
        generation = outcome.generation
        checked = outcome.checked
        user, project = owner
        query = Query(
            question=question,
            top_k=top_k,
            paper_ids=[str(p) for p in paper_ids or []],
            user_id=user,
            project_id=project,
        )
        answer = Answer(
            id=uuid.uuid4(),
            query=query,
            status=outcome.status.value,
            reason=outcome.reason,
            claims=[
                {"index": i, "text": claim.text, "support": claim.support}
                for i, claim in enumerate(checked.claims if checked else [])
            ],
            generation_model=generation.model if generation else None,
            prompt_version=PROMPT_VERSION,
            embedding_model=str(config["embedding_model"]),
            config=config,
            retrieval_ms=retrieval.took_ms,
            generation_ms=generation.duration_ms if generation else None,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            prompt_tokens=generation.prompt_tokens if generation else None,
            completion_tokens=generation.completion_tokens if generation else None,
        )
        by_label: dict[str, AnswerEvidence] = {}
        evidence_rows: list[AnswerEvidence] = []
        citation_rows: list[AnswerCitation] = []
        for item in evidence:
            hit = item.hit
            row = AnswerEvidence(
                id=uuid.uuid4(),
                label=item.passage.label,
                rank=item.rank,
                score=round(hit.score, 6),
                chunk_id=hit.chunk.id,
                paper_id=hit.paper.id,
                paper_title=hit.paper.title,
                arxiv_id=hit.paper.arxiv_id,
                arxiv_version=hit.paper.arxiv_version,
                page_start=hit.chunk.page_start,
                page_end=hit.chunk.page_end,
                text=hit.chunk.text,
            )
            by_label[row.label] = row
            evidence_rows.append(row)
        for claim_index, claim in enumerate(checked.claims if checked else []):
            for position, citation in enumerate(claim.citations):
                target = by_label.get(citation.label) if citation.valid else None
                citation_rows.append(
                    AnswerCitation(
                        claim_index=claim_index,
                        position=position,
                        label=citation.label[:32],
                        valid=target is not None,
                        evidence=target,
                    )
                )
        # Assigning (rather than lazily appending) leaves both collections loaded after the
        # session closes, so callers can serialize the answer without a database round trip.
        answer.evidence = evidence_rows
        answer.citations = citation_rows
        with self._sessions() as session:
            session.add(answer)
            session.commit()
        logger.info(
            "qa_answer",
            extra={
                "answer_id": str(answer.id),
                "status": answer.status,
                "evidence": len(evidence),
                "claims": len(answer.claims),
                "latency_ms": answer.latency_ms,
            },
        )
        return answer

    # ---- reading
    # --------------------------------------------------------------------------------------

    def get(self, answer_id: uuid.UUID, user_id: uuid.UUID | None = None) -> Answer:
        statement = select(Answer).where(Answer.id == answer_id)
        if user_id is not None:
            statement = statement.join(Query, Query.id == Answer.query_id).where(
                Query.user_id == user_id
            )
        with self._sessions() as session:
            answer = session.scalars(
                statement.options(
                    selectinload(Answer.query),
                    selectinload(Answer.evidence),
                    selectinload(Answer.citations),
                )
            ).one_or_none()
        if answer is None:
            raise NotFoundError(f"answer {answer_id} not found")
        return answer

    def history(
        self,
        limit: int,
        offset: int,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
    ) -> tuple[list[Answer], int]:
        conditions = []
        if user_id is not None:
            conditions.append(Query.user_id == user_id)
        if project_id is not None:
            conditions.append(Query.project_id == project_id)
        with self._sessions() as session:
            total = (
                session.scalar(
                    select(func.count())
                    .select_from(Answer)
                    .join(Query, Query.id == Answer.query_id)
                    .where(*conditions)
                )
                or 0
            )
            answers = session.scalars(
                select(Answer)
                .join(Query, Query.id == Answer.query_id)
                .where(*conditions)
                .options(selectinload(Answer.query))
                .order_by(Answer.created_at.desc(), Answer.id)
                .limit(limit)
                .offset(offset)
            ).all()
        return list(answers), int(total)
