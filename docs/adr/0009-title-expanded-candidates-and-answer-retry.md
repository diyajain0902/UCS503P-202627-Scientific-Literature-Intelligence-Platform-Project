# ADR-0009: Named-Paper Retrieval, Title-Expanded Candidates and One Retry of Self-Contradictory Answers

- **Status**: Accepted (2026-12-03)
- **Deciders**: Paarth Ganesh, Diya Jain
- **Requirements**: FR-09, FR-11, FR-25; NFR-03, NFR-07

## Context

Users reported that questions about papers in the library were declined ("not in your papers"). Two causes were
reproduced against the real stack (`qwen2.5:3b`, the 20-paper evaluation corpus):

1. **Retrieval for questions that name a paper.** "What is the main contribution of LLaMA?" embeds far from the
   LLaMA abstract (cosine 0.23; 0.63 with the full title). The cross-encoder ranked the abstract first, but the
   0.30 evidence threshold dropped it, and the only passage passing was an unrelated results table.
2. **A self-contradictory model output.** With six passages about subword units, including one that begins "The
   main contribution of this paper is", the model returned `{"claims": [], "status": "answered"}` at temperature 0,
   on every repeat. With five passages, or the same six reordered, it answered with valid citations.

A new held-out set, `eval/qa_v2_heldout.json` (40 answerable questions phrased as users ask them, 10 unanswerable),
measured the size of the problem: the released system answered 27 of 40 answerable questions and cited the
labelled evidence for 5.

## Decision

1. **Named papers.** In Q&A retrieval (`SearchService.search(..., expand_titles=True)`, `hybrid_rerank` only) a paper
   is *named* when the question contains its full title, the part of its title before a colon, or a name-like word
   (a digit or an inner capital) that the paper *owns* in the index: at least 3 of its chunks contain it, it has at
   least twice as many such chunks as any other paper, and its first 3 chunks use it (where a paper introduces its
   own method's name; "WMT", most frequent in T5, is not T5's name). At most three papers.
   **Retrieval for a question that names papers is restricted to them**, like "Ask this paper"; a caller's explicit
   paper filter wins. Failing a name, a paper that supplies the top fused hit and two thirds of the first `top_k`
   hits is used for expansion only (paper-level feedback, inferred, never restricts).
2. **Additive candidates.** For named papers, a second hybrid retrieval with the question plus the titles adds its
   best `2 x top_k` hits to the re-ranker's candidates. The re-ranker orders the union against the original
   question. Each candidate's `score` becomes the higher of its cosine with the question and with the expanded
   question; the expanded titles are recorded in the answer's configuration.
3. **Retry.** An answer with status `answered` and no claims is retried once with temperature 0.4 and seed + 1 (the
   provider gains per-request `option_overrides`). If the retry is also self-contradictory, the existing
   "no valid citation" outcome applies. The recorded generation options stay the configured ones; the retry is
   logged as `model_self_contradiction_retry`.

Plain search (`/api/v1/search`, the CI retrieval gate) is unchanged.

## Evidence

Evidence that reaches the model (top 6, score >= 0.30) containing a labelled quote, measured without the model:

| Title-expanded candidates | qa_v1 | qa_v2_heldout | Search p50 (Mac) |
|---|---|---|---|
| none (released) | 34/40 | 16/40 | 371 ms |
| top_k | 35/40 | 26/40 | 446 ms |
| 2 x top_k | 36/40 | 26/40 | 498 ms |
| 4 x top_k | 35/40 | 28/40 | 625 ms |
| **2 x top_k, named papers only (adopted)** | **35/40** | **29/40** | not measured |

End-to-end Q&A results are in the progress log. **The adopted configuration (restriction to named papers) was not run end to end**; the last end-to-end run (commit `9abf5d7`, records `20261203T062000Z`, `20261203T063319Z`) is the configuration without the restriction.

## Alternatives rejected (measured on qa_v1)

- **Replace the query with the title-expanded one** (answer rate 0.95 -> 0.825; record `20261203T054709Z`): detail
  questions lost their passages.
- **Lower `qa_min_score` from 0.30 to 0.20**: no gain in answer rate, false answers on unanswerable questions 0/10 ->
  2/10 (exploratory run, output in the progress log).
- **Pass four passages instead of six**: identical results (exploratory run).
- **Retry at temperature 0.2**: still self-contradictory on the reproduced case.
- **Additive candidates without restricting to named papers** (records `20261203T062000Z`, `20261203T063319Z`):
  answer rate on qa_v1 0.95, but false answers on unanswerable questions 3/10 (DistilBERT's and BART's training
  energy answered with LLaMA's figures). Restricting retrieval to the named papers addresses this documented
  wrong-paper failure (FM-01).

## Consequences

- Questions that name a paper by a short or model name reach that paper's own wording; no question in either set
  lost its evidence.
- About 0.13 s more retrieval per question that names a paper; a retried answer costs one more generation.
- The number of added candidates was chosen while looking at the held-out set, so that set is no longer strictly
  held out for this one parameter.
- Names a paper never uses ("seq2seq" for Sutskever et al.) or author names ("the Bahdanau paper") are not
  recognised.
- A question that names one paper but needs another for its answer must name both; otherwise it is answered from the
  named paper only (or declined).
