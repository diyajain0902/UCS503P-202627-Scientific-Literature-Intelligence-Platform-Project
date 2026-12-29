"""Knowledge graph of a personal library or a workspace, stored in PostgreSQL (kg_nodes/kg_edges)
and served in Cytoscape.js element format.

Edge provenance is explicit:

* ``metadata`` (verified): authorship, venue and keywords from the paper's bibliographic record.
* ``extraction`` (not verified): dataset / method / metric mentions taken from cached, cited
  field extractions; the citation pages are kept in ``provenance``.
* ``computed`` (not verified): title/abstract embedding similarity between two papers.
* ``user`` (verified by a person): edges added by hand.

Rebuilding replaces every non-user edge of the scope; user edges and their nodes are kept.
"""

import logging
import re
import uuid
from collections import deque
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import InvalidInputError, NotFoundError
from app.db.models import Document, Paper
from app.db.platform_models import FieldExtraction, KGEdge, KGNode, WorkspacePaper
from app.services.access import AccessService, Need
from app.services.background import BackgroundJobService, JobContext
from app.services.research import entities

logger = logging.getLogger(__name__)

NODE_TYPES = ("paper", "author", "venue", "concept", "dataset", "method", "metric")
EDGE_TYPES = (
    "authored_by",
    "published_in",
    "about",
    "uses_dataset",
    "uses_method",
    "evaluated_with",
    "similar_to",
    "cites",
    "extends",
    "contradicts",
    "related_to",
)
USER_EDGE_TYPES = (
    "cites",
    "extends",
    "contradicts",
    "related_to",
    "uses_dataset",
    "uses_method",
    "evaluated_with",
    "about",
)
_EXTRACTION_FIELDS = {
    "dataset": ("dataset", "uses_dataset"),
    "algorithms": ("method", "uses_method"),
    "architecture": ("method", "uses_method"),
    "metrics": ("metric", "evaluated_with"),
}
SIMILARITY_THRESHOLD = 0.6
MAX_PAPERS = 500
MAX_ELEMENTS = 3000


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class GraphService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        access: AccessService,
        embedder: Any,
        background: BackgroundJobService,
    ) -> None:
        self._sessions = session_factory
        self._access = access
        self._embedder = embedder
        self._background = background
        background.register("graph_build", self._run_build)

    # ---- scope ----------------------------------------------------------------------------------

    def _scope(
        self,
        session: Session,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID | None,
        need: Need = "read",
    ) -> str:
        if workspace_id is None:
            return f"user:{user_id}"
        self._access.require_workspace(session, user_id, workspace_id, need)
        return f"workspace:{workspace_id}"

    def _scope_papers(
        self, session: Session, user_id: uuid.UUID, workspace_id: uuid.UUID | None
    ) -> list[uuid.UUID]:
        if workspace_id is None:
            return self._access.paper_ids(user_id)[:MAX_PAPERS]
        return list(
            session.scalars(
                select(WorkspacePaper.paper_id)
                .where(WorkspacePaper.workspace_id == workspace_id)
                .limit(MAX_PAPERS)
            )
        )

    # ---- building -------------------------------------------------------------------------------

    def build(
        self, user_id: uuid.UUID, workspace_id: uuid.UUID | None = None, similarity: bool = True
    ) -> dict[str, Any]:
        with self._sessions() as session:
            scope = self._scope(session, user_id, workspace_id, "write" if workspace_id else "read")
        job = self._background.submit(
            user_id,
            "graph_build",
            {"workspace_id": str(workspace_id) if workspace_id else None, "similarity": similarity},
            {"type": "knowledge_graph", "id": scope},
        )
        return {"job_id": str(job.id), "status": job.status, "scope": scope}

    def _run_build(self, ctx: JobContext) -> None:
        workspace_id = ctx.params.get("workspace_id")
        ws = uuid.UUID(str(workspace_id)) if workspace_id else None
        user_id = ctx.user_id
        with self._sessions() as session:
            scope = self._scope(session, user_id, ws)
            paper_ids = self._scope_papers(session, user_id, ws)
            papers = list(session.scalars(select(Paper).where(Paper.id.in_(paper_ids))))
            ctx.progress(0.1, f"{len(papers)} papers")
            session.execute(delete(KGEdge).where(KGEdge.scope == scope, KGEdge.origin != "user"))
            nodes: dict[tuple[str, str], uuid.UUID] = {}
            edges: list[dict[str, Any]] = []

            def node(
                node_type: str,
                key: str,
                label: str,
                paper: uuid.UUID | None = None,
                props: dict[str, Any] | None = None,
            ) -> uuid.UUID:
                ident = (node_type, key[:400])
                if ident not in nodes:
                    base = insert(KGNode).values(
                        id=uuid.uuid4(),
                        scope=scope,
                        node_type=node_type,
                        key=key[:400],
                        label=label[:500],
                        paper_id=paper,
                        properties=props or {},
                    )
                    stmt = base.on_conflict_do_update(
                        constraint="uq_kg_nodes_scope_type_key",
                        set_={"label": base.excluded.label, "properties": base.excluded.properties},
                    ).returning(KGNode.id)
                    nodes[ident] = session.execute(stmt).scalar_one()
                return nodes[ident]

            def edge(
                source: uuid.UUID,
                target: uuid.UUID,
                edge_type: str,
                verified: bool,
                origin: str,
                weight: float = 1.0,
                **provenance: Any,
            ) -> None:
                edges.append(
                    {
                        "id": uuid.uuid4(),
                        "scope": scope,
                        "source_id": source,
                        "target_id": target,
                        "edge_type": edge_type,
                        "verified": verified,
                        "origin": origin,
                        "weight": weight,
                        "provenance": provenance,
                    }
                )

            paper_nodes: dict[uuid.UUID, uuid.UUID] = {}
            for paper in papers:
                pid = node(
                    "paper",
                    str(paper.id),
                    paper.title,
                    paper.id,
                    {
                        "year": paper.year,
                        "doi": paper.doi,
                        "arxiv_id": paper.arxiv_id,
                        "venue": paper.venue,
                        "citation_count": paper.citation_count,
                    },
                )
                paper_nodes[paper.id] = pid
                for name in paper.authors[:30]:
                    if _norm(name):
                        aid = node("author", _norm(name), name)
                        edge(pid, aid, "authored_by", True, "metadata", basis="paper metadata")
                if paper.venue and _norm(paper.venue):
                    vid = node("venue", _norm(paper.venue), paper.venue)
                    edge(pid, vid, "published_in", True, "metadata", basis="paper metadata")
                for term in list(dict.fromkeys((paper.keywords or [])[:15])):
                    if _norm(term):
                        cid = node("concept", _norm(term), term)
                        edge(pid, cid, "about", True, "metadata", basis="paper keywords")
            ctx.progress(0.4, "Linking extracted entities")
            extracted = session.execute(
                select(
                    Document.paper_id,
                    FieldExtraction.field_key,
                    FieldExtraction.value,
                    FieldExtraction.citations,
                )
                .join(Document, Document.id == FieldExtraction.document_id)
                .where(
                    Document.paper_id.in_(list(paper_nodes)),
                    FieldExtraction.status == "found",
                    FieldExtraction.field_key.in_(list(_EXTRACTION_FIELDS)),
                )
            )
            seen: set[tuple[uuid.UUID, str, str]] = set()
            for paper_id, key, value, citations in extracted:
                node_type, edge_type = _EXTRACTION_FIELDS[key]
                pages = sorted(
                    {
                        int(str(c["page_start"]))
                        for c in citations or []
                        if isinstance(c, dict) and c.get("page_start")
                    }
                )
                for name in entities(value)[:8]:
                    if (paper_id, node_type, name.lower()) in seen:
                        continue
                    seen.add((paper_id, node_type, name.lower()))
                    target = node(node_type, name.lower(), name)
                    edge(
                        paper_nodes[paper_id],
                        target,
                        edge_type,
                        False,
                        "extraction",
                        field=key,
                        statement=value[:300],
                        pages=pages,
                    )
            if ctx.params.get("similarity") and len(papers) > 1:
                ctx.progress(0.7, "Computing similarity")
                self._similarity(papers, paper_nodes, edge)
            # Drop computed duplicates of user-created relations; insert the rest.
            for chunk in range(0, len(edges), 500):
                stmt = insert(KGEdge).values(edges[chunk : chunk + 500])
                session.execute(
                    stmt.on_conflict_do_nothing(constraint="uq_kg_edges_scope_pair_type")
                )
            self._prune(session, scope)
            session.commit()
        ctx.result("knowledge_graph", scope)
        ctx.progress(1.0, f"{len(nodes)} nodes, {len(edges)} edges")

    def _similarity(
        self, papers: list[Paper], paper_nodes: dict[uuid.UUID, uuid.UUID], edge: Any
    ) -> None:
        """Link each paper to its (up to) 3 most similar papers above the threshold."""
        texts = [f"{p.title}. {(p.abstract or '')[:1500]}" for p in papers]
        try:
            vectors = self._embedder.embed(texts)
        except Exception:  # similarity is optional; the rest of the graph is still useful
            logger.warning("graph_similarity_failed", exc_info=True)
            return
        n = len(papers)
        norms = [sum(x * x for x in v) ** 0.5 or 1.0 for v in vectors]
        sim = [
            [
                sum(a * b for a, b in zip(vectors[i], vectors[j], strict=False))
                / (norms[i] * norms[j])
                for j in range(n)
            ]
            for i in range(n)
        ]
        top: list[set[int]] = []
        for i in range(n):
            row = sim[i]
            others = sorted((j for j in range(n) if j != i), key=row.__getitem__, reverse=True)
            top.append(set(others[:3]))
        for i in range(n):
            for j in range(i + 1, n):
                if sim[i][j] >= SIMILARITY_THRESHOLD and (j in top[i] or i in top[j]):
                    edge(
                        paper_nodes[papers[i].id],
                        paper_nodes[papers[j].id],
                        "similar_to",
                        False,
                        "computed",
                        round(sim[i][j], 3),
                        method="title+abstract embedding cosine similarity",
                    )

    @staticmethod
    def _prune(session: Session, scope: str) -> None:
        """Remove nodes no longer attached to anything (papers stay while they are in scope)."""
        session.flush()
        linked = (
            select(KGEdge.source_id)
            .where(KGEdge.scope == scope)
            .union(select(KGEdge.target_id).where(KGEdge.scope == scope))
        )
        session.execute(
            delete(KGNode).where(
                KGNode.scope == scope, KGNode.node_type != "paper", KGNode.id.not_in(linked)
            )
        )

    # ---- reading --------------------------------------------------------------------------------

    def graph(
        self,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID | None = None,
        node_types: list[str] | None = None,
        edge_types: list[str] | None = None,
        verified_only: bool = False,
        paper_ids: list[uuid.UUID] | None = None,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            scope = self._scope(session, user_id, workspace_id)
            allowed = set(self._scope_papers(session, user_id, workspace_id))
            stmt = select(KGEdge).where(KGEdge.scope == scope)
            if verified_only:
                stmt = stmt.where(KGEdge.verified.is_(True))
            if edge_types:
                stmt = stmt.where(KGEdge.edge_type.in_(edge_types))
            edges = list(session.scalars(stmt.limit(MAX_ELEMENTS)))
            node_ids = {e.source_id for e in edges} | {e.target_id for e in edges}
            node_rows = list(
                session.scalars(
                    select(KGNode).where(
                        KGNode.scope == scope,
                        or_(KGNode.id.in_(node_ids), KGNode.node_type == "paper"),
                    )
                )
            )
        nodes = {n.id: n for n in node_rows if n.node_type != "paper" or n.paper_id in allowed}
        if paper_ids:
            focus = {n.id for n in nodes.values() if n.paper_id in set(paper_ids)}
            keep = (
                focus
                | {e.target_id for e in edges if e.source_id in focus}
                | {e.source_id for e in edges if e.target_id in focus}
            )
            nodes = {k: v for k, v in nodes.items() if k in keep}
        if node_types:
            nodes = {k: v for k, v in nodes.items() if v.node_type in node_types}
        edges = [e for e in edges if e.source_id in nodes and e.target_id in nodes]
        degree: dict[uuid.UUID, int] = {}
        for e in edges:
            degree[e.source_id] = degree.get(e.source_id, 0) + 1
            degree[e.target_id] = degree.get(e.target_id, 0) + 1
        return {
            "scope": scope,
            "elements": {
                "nodes": [{"data": _node_data(n, degree.get(n.id, 0))} for n in nodes.values()],
                "edges": [{"data": _edge_data(e)} for e in edges],
            },
            "counts": {
                "nodes": len(nodes),
                "edges": len(edges),
                "verified_edges": sum(e.verified for e in edges),
            },
            "legend": {
                "verified": "From bibliographic metadata or added by a person",
                "extraction": "AI-extracted from the paper text (check the cited pages)",
                "computed": "Similarity of titles and abstracts (not a citation)",
            },
        }

    def node(self, user_id: uuid.UUID, node_id: uuid.UUID) -> dict[str, Any]:
        with self._sessions() as session:
            row = self._node(session, user_id, node_id)
            edges = list(
                session.scalars(
                    select(KGEdge)
                    .where(or_(KGEdge.source_id == node_id, KGEdge.target_id == node_id))
                    .limit(500)
                )
            )
            others = {e.target_id if e.source_id == node_id else e.source_id for e in edges}
            neighbours = {
                n.id: n for n in session.scalars(select(KGNode).where(KGNode.id.in_(others)))
            }
            return {
                "node": _node_data(row, len(edges)),
                "relations": [
                    {
                        **_edge_data(e),
                        "direction": "out" if e.source_id == node_id else "in",
                        "other": _node_data(
                            neighbours[e.target_id if e.source_id == node_id else e.source_id], 0
                        ),
                    }
                    for e in edges
                    if (e.target_id if e.source_id == node_id else e.source_id) in neighbours
                ],
            }

    def _node(
        self, session: Session, user_id: uuid.UUID, node_id: uuid.UUID, need: Need = "read"
    ) -> KGNode:
        row = session.get(KGNode, node_id)
        if row is None:
            raise NotFoundError(f"node {node_id} not found")
        kind, _, ident = row.scope.partition(":")
        if kind == "user":
            if ident != str(user_id):
                raise NotFoundError(f"node {node_id} not found")
        else:
            self._access.require_workspace(session, user_id, uuid.UUID(ident), need)
        return row

    def search(
        self, user_id: uuid.UUID, q: str, workspace_id: uuid.UUID | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if len(q.strip()) < 2:
            raise InvalidInputError("Type at least 2 characters")
        with self._sessions() as session:
            scope = self._scope(session, user_id, workspace_id)
            escaped = (
                q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            rows = session.scalars(
                select(KGNode)
                .where(KGNode.scope == scope, KGNode.label.ilike(f"%{escaped}%", escape="\\"))
                .limit(max(1, min(limit, 50)))
            )
            return [_node_data(r, 0) for r in rows]

    def path(
        self, user_id: uuid.UUID, source: uuid.UUID, target: uuid.UUID, max_depth: int = 6
    ) -> dict[str, Any]:
        """Shortest connection between two nodes (undirected BFS over the scope's edges)."""
        with self._sessions() as session:
            start = self._node(session, user_id, source)
            end = self._node(session, user_id, target)
            if start.scope != end.scope:
                raise InvalidInputError("Nodes belong to different graphs")
            edges = list(session.scalars(select(KGEdge).where(KGEdge.scope == start.scope)))
            adjacency: dict[uuid.UUID, list[KGEdge]] = {}
            for e in edges:
                adjacency.setdefault(e.source_id, []).append(e)
                adjacency.setdefault(e.target_id, []).append(e)
            previous: dict[uuid.UUID, tuple[uuid.UUID, KGEdge] | None] = {source: None}
            queue = deque([(source, 0)])
            while queue:
                current, depth = queue.popleft()
                if current == target or depth >= max_depth:
                    continue
                for e in adjacency.get(current, []):
                    nxt = e.target_id if e.source_id == current else e.source_id
                    if nxt not in previous:
                        previous[nxt] = (current, e)
                        queue.append((nxt, depth + 1))
            if target not in previous:
                return {"found": False, "nodes": [], "edges": []}
            chain_edges, chain_nodes, cursor = [], [target], target
            while (step := previous[cursor]) is not None:
                cursor, e = step
                chain_edges.append(e)
                chain_nodes.append(cursor)
            rows = {
                n.id: n for n in session.scalars(select(KGNode).where(KGNode.id.in_(chain_nodes)))
            }
            return {
                "found": True,
                "nodes": [_node_data(rows[n], 0) for n in reversed(chain_nodes)],
                "edges": [_edge_data(e) for e in reversed(chain_edges)],
            }

    # ---- user edits -----------------------------------------------------------------------------

    def add_edge(
        self,
        user_id: uuid.UUID,
        source: uuid.UUID,
        target: uuid.UUID,
        edge_type: str,
        note: str | None = None,
    ) -> dict[str, Any]:
        if edge_type not in USER_EDGE_TYPES:
            raise InvalidInputError(f"edge_type must be one of {', '.join(USER_EDGE_TYPES)}")
        if source == target:
            raise InvalidInputError("An edge needs two different nodes")
        with self._sessions() as session:
            a = self._node(session, user_id, source, "write")
            b = self._node(session, user_id, target, "write")
            if a.scope != b.scope:
                raise InvalidInputError("Nodes belong to different graphs")
            existing = session.scalar(
                select(KGEdge).where(
                    KGEdge.scope == a.scope,
                    KGEdge.source_id == source,
                    KGEdge.target_id == target,
                    KGEdge.edge_type == edge_type,
                )
            )
            if existing is not None and existing.origin == "user":
                raise InvalidInputError("This relation already exists")
            if existing is not None:  # confirming an AI/computed edge turns it into a user edge
                existing.origin, existing.verified = "user", True
                existing.provenance = {
                    **existing.provenance,
                    "confirmed_by": str(user_id),
                    "note": note,
                }
                row = existing
            else:
                row = KGEdge(
                    scope=a.scope,
                    source_id=source,
                    target_id=target,
                    edge_type=edge_type,
                    verified=True,
                    origin="user",
                    weight=1.0,
                    provenance={"added_by": str(user_id), "note": note},
                )
                session.add(row)
            session.commit()
            return _edge_data(row)

    def delete_edge(self, user_id: uuid.UUID, edge_id: uuid.UUID) -> None:
        with self._sessions() as session:
            row = session.get(KGEdge, edge_id)
            if row is None:
                raise NotFoundError(f"edge {edge_id} not found")
            self._node(session, user_id, row.source_id, "write")
            if row.origin != "user":
                raise InvalidInputError(
                    "Only edges added by people can be removed; rebuild the "
                    "graph to refresh generated edges"
                )
            session.delete(row)
            session.commit()


def _node_data(node: KGNode, degree: int) -> dict[str, Any]:
    return {
        "id": str(node.id),
        "label": node.label,
        "type": node.node_type,
        "paper_id": str(node.paper_id) if node.paper_id else None,
        "degree": degree,
        **{k: v for k, v in (node.properties or {}).items() if k not in {"id", "label", "type"}},
    }


def _edge_data(edge: KGEdge) -> dict[str, Any]:
    return {
        "id": str(edge.id),
        "source": str(edge.source_id),
        "target": str(edge.target_id),
        "type": edge.edge_type,
        "verified": edge.verified,
        "origin": edge.origin,
        "weight": edge.weight,
        "provenance": edge.provenance,
    }
