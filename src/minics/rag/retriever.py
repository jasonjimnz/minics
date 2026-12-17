"""Hybrid retrieval: dense vectors + graph topology, fused with RRF.

    query ──┬────────────────► Chroma  (semantic)   ──┐
            │                                          ├─► RRF ─► chunks ─► grounding
            └────────────────► Ladybug (topology)     ──┘

Everything degrades gracefully: if the graph is unavailable the vector side
still answers, and vice-versa.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from minics.domain.entities import Citation
from minics.llm.client import LLMError, embed_texts, rerank_docs
from minics.otel import set_attributes, span
from minics.rag.fusion import fuse_hit_lists
from minics.services.base import Service
from minics.services.repositories import DocumentChunkRepository, DocumentRepository


@dataclass
class RetrievedChunk:
    chunk_id: str
    document_id: int
    document_title: str = ""
    index: int = 0
    heading: str = ""
    text: str = ""
    vector_score: float = 0.0
    graph_score: float = 0.0
    fused_score: float = 0.0
    rerank_score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    # -- hierarchical / small-to-big metadata ---------------------------
    unit: str = ""
    level: str = "chunk"
    start_offset: int = 0
    end_offset: int = 0
    parent_id: str = ""
    parent_text: str = ""
    parent_heading: str = ""
    route: str = ""
    vigencia: str = "no especificado"

    @property
    def expanded_text(self) -> str:
        """Small-to-big: the parent section text when available, else the unit."""
        return self.parent_text or self.text

    @property
    def label(self) -> str:
        heading = self.parent_heading or self.route or self.heading
        return heading or self.unit or f"chunk {self.index}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "document_title": self.document_title,
            "index": self.index,
            "heading": self.heading,
            "text": self.text,
            "vector_score": round(self.vector_score, 4),
            "graph_score": round(self.graph_score, 4),
            "fused_score": round(self.fused_score, 6),
            "rerank_score": round(self.rerank_score, 4),
            "ranks": self.ranks,
            "sources": self.sources,
            "entities": self.entities,
            "unit": self.unit,
            "level": self.level,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "parent_id": self.parent_id,
            "parent_text": self.parent_text,
            "parent_heading": self.parent_heading,
            "route": self.route,
            "vigencia": self.vigencia,
        }

    def citation(self) -> Citation:
        return Citation(
            kind="vector" if "vector" in self.sources else "graph",
            ref=self.chunk_id,
            title=self.document_title,
            snippet=self.text[:280],
            score=self.fused_score,
            document_id=self.document_id,
            metadata={
                "heading": self.heading,
                "index": self.index,
                "unit": self.unit,
                "route": self.route,
            },
        )


@dataclass
class RetrievalResult:
    query: str
    chunks: list[RetrievedChunk] = field(default_factory=list)
    used_rag: bool = False
    used_graph: bool = False
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "chunks": [chunk.to_dict() for chunk in self.chunks],
            "used_rag": self.used_rag,
            "used_graph": self.used_graph,
            "diagnostics": self.diagnostics,
            "citations": [c.model_dump() for c in self.citations()],
        }

    def citations(self) -> list[Citation]:
        return [chunk.citation() for chunk in self.chunks]

    def context_text(self, *, max_chars: int = 8000, max_chunks: int | None = None) -> str:
        """Render chunks into a citation-friendly grounding block."""
        limit = max_chunks or len(self.chunks)
        blocks: list[str] = []
        used = 0
        for position, chunk in enumerate(self.chunks[:limit], start=1):
            label = chunk.label
            body = chunk.expanded_text.strip()
            block = f"[{position}] {chunk.document_title} — {label}\n{body}"
            if used + len(block) > max_chars:
                break
            blocks.append(block)
            used += len(block)
        return "\n\n".join(blocks)


def _hit_ids(hits: Sequence[dict[str, Any]]) -> list[str]:
    """Extract ordered hit identifiers (same rule as :func:`fuse_hit_lists`)."""
    out: list[str] = []
    for hit in hits:
        identifier = str(hit.get("chunk_id") or hit.get("id") or "")
        if identifier:
            out.append(identifier)
    return out


class HybridRetriever(Service):
    """Dense + graph retrieval fused with RRF."""

    name = "retrieval"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.chunks = DocumentChunkRepository(ctx.db)
        self.documents = DocumentRepository(ctx.db)

    # -- public API ------------------------------------------------------
    def retrieve(
        self,
        query: str,
        *,
        top_k: int | None = None,
        use_rag: bool | None = None,
        use_graph: bool | None = None,
        document_ids: Sequence[int] | None = None,
        candidates: int | None = None,
        rerank_pool: int | None = None,
        use_rerank: bool | None = None,
        collection: str | None = None,
    ) -> RetrievalResult:
        settings = self.config.retrieval
        use_rag = settings.use_rag if use_rag is None else use_rag
        use_graph = settings.use_graph if use_graph is None else use_graph
        top_k = top_k or settings.top_k
        candidates = candidates or settings.candidates
        allowed = set(document_ids or []) or None
        started = time.perf_counter()

        result = RetrievalResult(query=query, used_rag=use_rag, used_graph=use_graph)
        rankings: dict[str, list[dict[str, Any]]] = {}
        resolved_collection = collection or self.config.vector_store.collection

        with span(
            "minics.retrieval.retrieve",
            {
                "retrieval.k": int(top_k),
                "retrieval.candidates": int(candidates),
                "retrieval.rrf_k": int(settings.rrf_k),
                "retrieval.weights.vector": float(settings.vector_weight),
                "retrieval.weights.graph": float(settings.graph_weight),
                "retrieval.use_rag": bool(use_rag),
                "retrieval.use_graph": bool(use_graph),
                "retrieval.collection": resolved_collection,
                "retrieval.query_length": len(query or ""),
                "retrieval.rerank.requested": (
                    bool(use_rerank)
                    if use_rerank is not None
                    else bool(settings.rerank.enabled)
                ),
            },
        ) as root_span:
            store = (
                self.ctx.vectorstore_for(collection) if collection else self.ctx.vectorstore
            )
            if use_rag:
                with span(
                    "minics.retrieval.channel.vector",
                    {
                        "channel": "vector",
                        "limit": int(candidates),
                        "allowed_documents": len(allowed) if allowed else 0,
                    },
                ) as channel_span:
                    channel_started = time.perf_counter()
                    vector_error: list[str] = []
                    vector_hits = self._vector_search(
                        query, candidates, allowed, store=store, error_out=vector_error
                    )
                    set_attributes(
                        channel_span,
                        {
                            "n_candidates": len(vector_hits),
                            "latency_ms": round(
                                (time.perf_counter() - channel_started) * 1000, 3
                            ),
                            "degraded": bool(vector_error),
                            "reason": vector_error[0] if vector_error else None,
                        },
                    )
                if vector_hits:
                    rankings["vector"] = vector_hits
                result.diagnostics["vector_hits"] = len(vector_hits)
                result.diagnostics["vector_ids"] = _hit_ids(vector_hits)

            if use_graph:
                with span(
                    "minics.retrieval.channel.graph",
                    {
                        "channel": "graph",
                        "limit": int(candidates),
                        "allowed_documents": len(allowed) if allowed else 0,
                    },
                ) as channel_span:
                    channel_started = time.perf_counter()
                    graph_error: list[str] = []
                    graph_hits = self._graph_search(
                        query, candidates, allowed, error_out=graph_error
                    )
                    set_attributes(
                        channel_span,
                        {
                            "n_candidates": len(graph_hits),
                            "latency_ms": round(
                                (time.perf_counter() - channel_started) * 1000, 3
                            ),
                            "degraded": bool(graph_error),
                            "reason": graph_error[0] if graph_error else None,
                        },
                    )
                if graph_hits:
                    rankings["graph"] = graph_hits
                result.diagnostics["graph_hits"] = len(graph_hits)
                result.diagnostics["graph_ids"] = _hit_ids(graph_hits)

            # Ranked id lists per channel (ordered best-first) for per-channel
            # recall measurement in evaluation harnesses.
            result.diagnostics["channels"] = {
                name: _hit_ids(hits) for name, hits in rankings.items()
            }

            if rankings:
                with span(
                    "minics.retrieval.fusion",
                    {
                        "channels": ",".join(rankings.keys()),
                        "rrf_k": int(settings.rrf_k),
                        "weights.vector": float(settings.vector_weight),
                        "weights.graph": float(settings.graph_weight),
                        "input.vector": len(rankings.get("vector", [])),
                        "input.graph": len(rankings.get("graph", [])),
                    },
                ) as fusion_span:
                    fusion_started = time.perf_counter()
                    fused = fuse_hit_lists(
                        rankings,
                        k=settings.rrf_k,
                        weights={
                            "vector": settings.vector_weight,
                            "graph": settings.graph_weight,
                        },
                    )
                    set_attributes(
                        fusion_span,
                        {
                            "output_candidates": len(fused),
                            "latency_ms": round(
                                (time.perf_counter() - fusion_started) * 1000, 3
                            ),
                        },
                    )

                # Optional cross-encoder reranking: reorder the fused candidate
                # pool by reranker relevance and keep the best ``top_k``.
                # Degrades to the fused ordering when the endpoint is missing or
                # fails — the span carries the degradation reason.
                rerank_applied = False
                rerank_reason: str | None = None
                pool_configured = int(settings.rerank.pool)
                effective_pool = int(rerank_pool) if rerank_pool is not None else pool_configured
                want_rerank = (
                    self.config.rerank_ready
                    if use_rerank is None
                    else (bool(use_rerank) and self.config.rerank_ready)
                )
                with span(
                    "minics.retrieval.rerank",
                    {
                        "rerank.pool": effective_pool,
                        "rerank.pool_configured": pool_configured,
                        "rerank.top_k": int(top_k),
                        "rerank.input_candidates": len(fused),
                        "rerank.requested": (
                            bool(use_rerank)
                            if use_rerank is not None
                            else bool(settings.rerank.enabled)
                        ),
                    },
                ) as rerank_span:
                    rerank_started = time.perf_counter()
                    if want_rerank:
                        fused, rerank_applied, reason = self._rerank(
                            query, fused, top_k, pool=rerank_pool
                        )
                        if not rerank_applied and reason:
                            result.diagnostics["rerank_reason"] = reason
                        rerank_reason = reason if not rerank_applied else None
                    else:
                        rerank_reason = (
                            "disabled_by_request" if use_rerank is False else "disabled"
                        )
                        result.diagnostics["rerank_reason"] = rerank_reason
                    result.diagnostics["rerank"] = rerank_applied
                    set_attributes(
                        rerank_span,
                        {
                            "rerank.applied": bool(rerank_applied),
                            "rerank.reason": rerank_reason or "",
                            "rerank.output_candidates": len(fused),
                            "rerank.latency_ms": round(
                                (time.perf_counter() - rerank_started) * 1000, 3
                            ),
                        },
                    )

                fused = fused[:top_k]
                result.chunks = self._enrich(fused)
                result.diagnostics["fused"] = len(result.chunks)

            set_attributes(
                root_span,
                {
                    "retrieval.channels": ",".join(rankings.keys()),
                    "retrieval.n_candidates.vector": result.diagnostics.get("vector_hits", 0),
                    "retrieval.n_candidates.graph": result.diagnostics.get("graph_hits", 0),
                    "retrieval.n_fused": result.diagnostics.get("fused", 0),
                    "retrieval.rerank.applied": bool(result.diagnostics.get("rerank", False)),
                    "retrieval.rerank.reason": result.diagnostics.get("rerank_reason") or "",
                    "retrieval.latency_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
        return result

    def index_summary(self) -> dict[str, int]:
        return {
            "chunks": int(self.db.scalar("SELECT COUNT(*) FROM document_chunks", default=0)),
            "documents": self.documents.count(),
        }

    # -- retrievers ------------------------------------------------------
    def _vector_search(
        self,
        query: str,
        limit: int,
        allowed: set[int] | None,
        *,
        store=None,
        error_out: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        try:
            vector = embed_texts([query], self.config)[0]
        except LLMError as exc:
            self.emit("retrieval.vector_failed", str(exc), level="warning")
            if error_out is not None:
                error_out.append(str(exc))
            return []
        where = None
        if allowed:
            where = {"document_id": {"$in": sorted(allowed)}}
        try:
            target = store if store is not None else self.ctx.vectorstore
            hits = target.query(vector, n_results=limit, where=where)
        except Exception as exc:  # noqa: BLE001 - degrade to graph-only
            self.emit("retrieval.vector_failed", str(exc), level="warning")
            if error_out is not None:
                error_out.append(str(exc))
            return []
        for hit in hits:
            metadata = hit.get("metadata") or {}
            hit["document_id"] = int(metadata.get("document_id") or 0)
            hit["heading"] = metadata.get("heading") or ""
            hit["vector_score"] = hit.pop("score", 0.0)
        return hits

    def _graph_search(
        self,
        query: str,
        limit: int,
        allowed: set[int] | None,
        *,
        error_out: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        try:
            if not self.ctx.graph.is_available():
                if error_out is not None:
                    error_out.append("graph_unavailable")
                return []
            hits = self.ctx.graph_indexer.search(query, limit=limit)
        except Exception as exc:  # noqa: BLE001 - degrade to vector-only
            self.emit("retrieval.graph_failed", str(exc), level="warning")
            if error_out is not None:
                error_out.append(str(exc))
            return []
        for hit in hits:
            hit["graph_score"] = hit.pop("score", 0.0)
        if allowed:
            hits = [h for h in hits if int(h.get("document_id") or 0) in allowed]
        return hits

    # -- reranking -------------------------------------------------------
    def _rerank(
        self,
        query: str,
        fused: list[dict[str, Any]],
        top_k: int,
        *,
        pool: int | None = None,
    ) -> tuple[list[dict[str, Any]], bool, str | None]:
        """Reorder ``fused`` hits with the configured reranker.

        Returns ``(hits, applied, reason)``.  ``pool`` overrides the configured
        ``retrieval.rerank.pool`` for this query only.  Any endpoint failure
        falls back to the fused ordering and reports why in ``reason``.
        """
        settings = self.config.retrieval.rerank
        pool_size = int(pool) if pool is not None else settings.pool
        if pool_size < 1:
            return fused, False, "invalid_pool"
        pool_hits = fused[:pool_size]
        texts: list[str] = []
        for hit in pool_hits:
            heading = str(hit.get("heading") or "")
            body = str(hit.get("document") or hit.get("text") or "")
            texts.append(f"{heading}\n{body}".strip()[:4000])
        if not texts:
            return fused, False, "no_candidates"
        try:
            ranked = rerank_docs(query, texts, self.config, top_n=top_k)
        except LLMError as exc:
            self.emit("retrieval.rerank_failed", str(exc), level="warning")
            return fused, False, str(exc)
        if not ranked:
            return fused, False, "empty_response"
        reordered: list[dict[str, Any]] = []
        for position, item in enumerate(ranked, start=1):
            hit = dict(pool_hits[int(item["index"])])
            hit["rerank_score"] = float(item["score"])
            hit.setdefault("ranks", {})["rerank"] = position
            hit.setdefault("sources", []).append("rerank")
            reordered.append(hit)
        # Keep any fused hits beyond the reranked pool untouched, after the
        # reranked head, so no candidate is silently dropped.
        tail = [h for h in fused[len(pool_hits) :] if h not in reordered]
        return reordered + tail, True, None

    # -- enrichment ------------------------------------------------------
    def _enrich(self, fused: list[dict[str, Any]]) -> list[RetrievedChunk]:
        if not fused:
            return []
        ids = [str(hit.get("chunk_id") or hit.get("id")) for hit in fused]
        rows = {chunk.vector_id: chunk for chunk in self.chunks.by_vector_ids(ids)}
        document_ids = {int(hit.get("document_id") or 0) for hit in fused}
        titles = {
            int(doc.id): doc.title
            for doc in (self.documents.get(doc_id) for doc_id in document_ids if doc_id)
            if doc is not None
        }
        parent_ids = sorted(
            {
                str((row.metadata or {}).get("parent_vector_id"))
                for row in rows.values()
                if (row.metadata or {}).get("parent_vector_id")
            }
        )
        parents: dict[str, Any] = {}
        use_parents = bool(getattr(self.config.retrieval, "parent_retrieval", True))
        if parent_ids and use_parents:
            parents = {
                parent.vector_id: parent for parent in self.chunks.by_vector_ids(parent_ids)
            }
        chunks: list[RetrievedChunk] = []
        for hit in fused:
            chunk_id = str(hit.get("chunk_id") or hit.get("id"))
            row = rows.get(chunk_id)
            metadata = dict(row.metadata or {}) if row else {}
            document_id = int(hit.get("document_id") or (row.document_id if row else 0))
            parent_id = str(metadata.get("parent_vector_id") or "")
            parent = parents.get(parent_id) if parent_id else None
            heading = str(row.heading if row else hit.get("heading") or "")
            route = str(parent.heading) if parent is not None and parent.heading else heading
            chunks.append(
                RetrievedChunk(
                    chunk_id=chunk_id,
                    document_id=document_id,
                    document_title=titles.get(document_id, ""),
                    index=int(row.index if row else hit.get("index") or 0),
                    heading=heading,
                    text=row.text if row else str(hit.get("document") or ""),
                    vector_score=float(hit.get("vector_score") or 0.0),
                    graph_score=float(hit.get("graph_score") or 0.0),
                    fused_score=float(hit.get("fused_score") or 0.0),
                    rerank_score=float(hit.get("rerank_score") or 0.0),
                    ranks=dict(hit.get("ranks") or {}),
                    sources=list(hit.get("sources") or []),
                    entities=[e for e in (hit.get("entities") or []) if e],
                    unit=str(metadata.get("unit") or ""),
                    level=str(metadata.get("level") or "chunk"),
                    start_offset=int(metadata.get("start_offset") or 0),
                    end_offset=int(metadata.get("end_offset") or 0),
                    parent_id=parent_id,
                    parent_text=str(parent.text) if parent is not None else "",
                    parent_heading=str(parent.heading) if parent is not None else "",
                    route=route,
                    vigencia=str(
                        metadata.get("vigencia")
                        or metadata.get("estado")
                        or "no especificado"
                    ),
                )
            )
        return chunks


def build_grounding_block(
    result: RetrievalResult, *, max_chars: int = 8000
) -> tuple[str, list[Citation]]:
    """Return the grounding text plus the citations it refers to."""
    context = result.context_text(max_chars=max_chars)
    return context, result.citations()
