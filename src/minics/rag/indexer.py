"""Document indexing: markdown → chunks → embeddings → Chroma + SQLite.

The SQLite ``document_chunks`` table keeps the canonical chunk text (needed for
RRF ordering, for the graph extractor and for showing sources), while Chroma
holds the vectors.  Both are written together so they can never drift far apart:
re-indexing always clears the previous chunks for a document first.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from minics.core.utils import utcnow_iso
from minics.domain.entities import DocumentChunk, DocumentStatus
from minics.llm.client import embed_texts
from minics.rag.chunking import Chunk, Hierarchy, split_hierarchical, split_markdown
from minics.rag.contextual import contextualize_units
from minics.services.base import NotFoundError, Service
from minics.services.repositories import DocumentChunkRepository, DocumentRepository

Progress = Callable[[float, str], None]


def _noop(progress: Progress | None, value: float, message: str) -> None:
    if progress is not None:
        progress(value, message)


def vector_id_for(document_id: int, index: int) -> str:
    return f"doc-{document_id}-chunk-{index}"


def parent_vector_id_for(document_id: int, parent_key: str) -> str:
    return f"doc-{document_id}-parent-{parent_key}"


#: Parent (section) rows are stored in ``document_chunks`` with an index offset
#: so they never collide with leaf indices within the same document.
PARENT_INDEX_OFFSET = 100_000


class DocumentIndexer(Service):
    """Turns documents into retrievable chunks."""

    name = "indexer"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.documents = DocumentRepository(ctx.db)
        self.chunks = DocumentChunkRepository(ctx.db)
        self.store = ctx.vectorstore

    # -- indexing --------------------------------------------------------
    def index_document(
        self,
        ref: int | str,
        *,
        progress: Progress | None = None,
        job_ctx=None,
    ) -> dict:
        document = self._document(ref)
        markdown = self._markdown(document)
        if not markdown.strip():
            self.documents.set_status(
                int(document.id), DocumentStatus.ERROR.value, error="Document has no text"
            )
            raise ValueError(f"Document '{document.title}' has no text to index.")

        settings = self.ctx.config.embedding
        _noop(progress, 0.05, "Splitting markdown")
        parents: list[Chunk] = []
        if getattr(settings, "hierarchical_chunking", True):
            hierarchy: Hierarchy = split_hierarchical(
                markdown,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
            )
            chunks: list[Chunk] = hierarchy.units
            parents = hierarchy.parents
        else:
            chunks = split_markdown(
                markdown,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
            )
        if not chunks:
            self.documents.set_status(
                int(document.id), DocumentStatus.ERROR.value, error="No chunks produced"
            )
            raise ValueError(f"Document '{document.title}' produced no chunks.")

        _noop(progress, 0.1, f"Embedding {len(chunks)} chunks")
        vectors = self._embed(chunks, progress=progress, job_ctx=job_ctx)

        _noop(progress, 0.85, "Writing index")
        ids = [vector_id_for(int(document.id), chunk.index) for chunk in chunks]
        metadatas = [
            self._leaf_metadata(document, chunk, parents)
            for chunk in chunks
        ]

        self.store.delete_document(int(document.id))
        self.store.upsert(
            ids=ids,
            embeddings=vectors,
            documents=[chunk.text for chunk in chunks],
            metadatas=metadatas,
        )

        leaf_pairs = [(chunk, ids[chunk.index]) for chunk in chunks]
        parent_pairs = [
            (parent, parent_vector_id_for(int(document.id), parent.key))
            for parent in parents
        ]
        self._persist_chunks(document, leaf_pairs, parent_pairs)
        self.documents.set_status(
            int(document.id), DocumentStatus.READY.value, error="", chunk_count=len(chunks)
        )
        self.ctx.bus.publish(
            type="document.indexed",
            level="success",
            source=self.name,
            message=f"Indexed '{document.title}' ({len(chunks)} chunks)",
            data={
                "document": document.public_id,
                "chunks": len(chunks),
                "parents": len(parents),
            },
        )
        _noop(progress, 1.0, "Indexed")
        return {"document_id": int(document.id), "chunks": len(chunks), "parents": len(parents)}

    # -- contextual chunking (F3) ----------------------------------------
    def contextualize_document(
        self,
        ref: int | str,
        *,
        llm=None,
        batch_size: int | None = None,
        force: bool = False,
        progress: Progress | None = None,
    ) -> dict:
        """Prepend identity phrases and re-embed only the changed units.

        Batched and incremental: unchanged units keep their stored vectors and
        contextual text; only new/changed units are sent to the embedding model
        in batches, upserted into the **same collection** with the same
        model/dimension.  No full re-index and no delete of the document.
        """
        document = self._document(ref)
        document_id = int(document.id)
        rows = self.chunks.list_for_document(document_id)
        leaves = [row for row in rows if not (row.metadata or {}).get("is_parent")]
        parents = {
            row.vector_id: row for row in rows if (row.metadata or {}).get("is_parent")
        }
        if not leaves:
            return {
                "document_id": document_id,
                "units": 0,
                "embedded": 0,
                "reused": 0,
                "batches": 0,
                "contextualized": 0,
            }

        def source_hash(metadata: dict, text: str, unit: str, route: str) -> str:
            payload = f"{document.title}|{route}|{unit}|{text}"
            return hashlib.sha1(payload.encode("utf-8")).hexdigest()

        def unit_payload(row) -> dict:
            metadata = dict(row.metadata or {})
            parent = parents.get(str(metadata.get("parent_vector_id") or ""))
            route = str(parent.heading) if parent is not None and parent.heading else row.heading
            return {
                "chunk_id": row.vector_id,
                "text": row.text,
                "unit": str(metadata.get("unit") or ""),
                "heading": route,
                "route": route,
                "source_hash": source_hash(
                    metadata, row.text, str(metadata.get("unit") or ""), route
                ),
            }

        payloads = [unit_payload(row) for row in leaves]
        pending: list[dict] = []
        reused = 0
        for row, payload in zip(leaves, payloads, strict=True):
            metadata = dict(row.metadata or {})
            already = (
                not force
                and metadata.get("contextual_source_hash") == payload["source_hash"]
                and metadata.get("contextual_text")
            )
            if already:
                reused += 1
                payload["identity"] = str(metadata.get("contextual_prefix") or "")
                payload["contextual_text"] = str(metadata.get("contextual_text") or "")
                payload["fresh"] = False
            else:
                pending.append(payload)

        if pending:
            contextualized = contextualize_units(
                {"title": document.title, "markdown": self._markdown(document)}, pending, llm
            )
            by_id = {item.chunk_id: item for item in contextualized}
            for payload in pending:
                item = by_id[payload["chunk_id"]]
                payload["identity"] = item.identity
                payload["contextual_text"] = item.contextual_text
                payload["fresh"] = True

        changed: list[tuple[Any, dict]] = []
        for row, payload in zip(leaves, payloads, strict=True):
            metadata = dict(row.metadata or {})
            new_contextual = payload["contextual_text"]
            if (
                not force
                and metadata.get("contextual_source_hash") == payload["source_hash"]
                and metadata.get("contextual_text") == new_contextual
            ):
                continue
            metadata["contextual_prefix"] = payload["identity"]
            metadata["contextual_text"] = new_contextual
            metadata["contextual_source_hash"] = payload["source_hash"]
            row.metadata = metadata
            self.chunks.update(row)
            changed.append((row, metadata))

        settings = self.ctx.config.embedding
        size = max(1, int(batch_size or settings.batch_size))
        batches = 0
        for start in range(0, len(changed), size):
            batch = changed[start : start + size]
            texts = [metadata["contextual_text"] for _row, metadata in batch]
            vectors = self._embed_texts_direct(texts)
            ids = [row.vector_id for row, _metadata in batch]
            self.store.upsert(
                ids=ids,
                embeddings=vectors,
                documents=texts,
                metadatas=[metadata for _row, metadata in batch],
            )
            batches += 1
            _noop(progress, min(1.0, (start + len(batch)) / max(1, len(changed))), "Re-embedded")

        self.ctx.bus.publish(
            type="document.contextualized",
            level="success",
            source=self.name,
            message=(
                f"Contextualized '{document.title}' "
                f"({len(changed)} re-embedded, {reused} reused)"
            ),
            data={"document": document.public_id, "embedded": len(changed)},
        )
        return {
            "document_id": document_id,
            "units": len(leaves),
            "embedded": len(changed),
            "reused": len(leaves) - len(changed),
            "batches": batches,
            "contextualized": len(pending),
        }

    def _embed_texts_direct(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch through the configured embedding endpoint."""
        if not texts:
            return []
        vectors = embed_texts(texts, self.ctx.config)
        settings = self.ctx.config.embedding
        if vectors and settings.dimension and len(vectors[0]) != settings.dimension:
            self.ctx.bus.publish(
                type="embedding.dimension_mismatch",
                level="warning",
                source=self.name,
                message=(
                    f"Embedding size is {len(vectors[0])} but settings say "
                    f"{settings.dimension}."
                ),
            )
        return vectors

    def remove_document(self, ref: int | str) -> None:
        document = self._document(ref)
        self.store.delete_document(int(document.id))
        self.chunks.clear_for_document(int(document.id))
        self.documents.set_status(int(document.id), DocumentStatus.READY.value, chunk_count=0)

    def reindex_all(self, *, progress: Progress | None = None) -> dict:
        documents = self.documents.list()
        indexed = 0
        for position, document in enumerate(documents, start=1):
            _noop(progress, (position - 1) / max(1, len(documents)), f"Indexing {document.title}")
            try:
                self.index_document(int(document.id))
                indexed += 1
            except Exception as exc:  # noqa: BLE001 - report and continue
                self.ctx.bus.publish(
                    type="document.index_failed",
                    level="warning",
                    source=self.name,
                    message=f"Could not index '{document.title}': {exc}",
                )
        _noop(progress, 1.0, "Done")
        return {"documents": len(documents), "indexed": indexed}

    # -- internals -------------------------------------------------------
    def _embed(
        self,
        chunks: list[Chunk],
        *,
        progress: Progress | None,
        job_ctx=None,
    ) -> list[list[float]]:
        settings = self.ctx.config.embedding
        batch_size = max(1, settings.batch_size)
        vectors: list[list[float]] = []
        total = len(chunks)
        for start in range(0, total, batch_size):
            if job_ctx is not None:
                job_ctx.check_cancelled()
            batch = chunks[start : start + batch_size]
            vectors.extend(embed_texts([chunk.text for chunk in batch], self.ctx.config))
            done = min(total, start + len(batch))
            # Embedding occupies 10% → 85% of the progress bar.
            fraction = 0.1 + 0.75 * (done / total)
            _noop(progress, fraction, f"Embedded {done}/{total} chunks")

        if vectors and settings.dimension:
            actual = len(vectors[0])
            if actual != settings.dimension:
                self.ctx.bus.publish(
                    type="embedding.dimension_mismatch",
                    level="warning",
                    source=self.name,
                    message=(
                        f"Embedding size is {actual} but settings say {settings.dimension}. "
                        "Update the embedding dimension in Settings."
                    ),
                    data={"expected": settings.dimension, "actual": actual},
                )
        return vectors

    def _leaf_metadata(self, document, chunk: Chunk, parents: list[Chunk]) -> dict:
        parent_keys = {parent.key: parent for parent in parents}
        metadata = {
            "document_id": int(document.id),
            "document_public_id": document.public_id,
            "title": document.title,
            "chunk_index": chunk.index,
            "heading": chunk.heading,
            "kind": document.kind,
            "tags": ", ".join(document.tags),
            "unit": chunk.unit,
            "level": chunk.level,
            "start_offset": int(chunk.start),
            "end_offset": int(chunk.end),
        }
        if chunk.parent_key and chunk.parent_key in parent_keys:
            metadata["parent_vector_id"] = parent_vector_id_for(
                int(document.id), chunk.parent_key
            )
            metadata["parent_key"] = chunk.parent_key
        return metadata

    def _persist_chunks(
        self,
        document,
        leaves: list[tuple[Chunk, str]],
        parents: list[tuple[Chunk, str]],
    ) -> None:
        self.chunks.clear_for_document(int(document.id))
        now = utcnow_iso()
        entities: list[DocumentChunk] = []
        for chunk, vector_id in leaves:
            entities.append(
                DocumentChunk(
                    document_id=int(document.id),
                    index=chunk.index,
                    text=chunk.text,
                    tokens=chunk.tokens,
                    heading=chunk.heading,
                    vector_id=vector_id,
                    metadata=self._leaf_metadata(document, chunk, [p for p, _ in parents]),
                    created_at=now,
                    updated_at=now,
                )
            )
        for position, (parent, vector_id) in enumerate(parents):
            metadata = dict(parent.metadata)
            metadata.update(
                {
                    "is_parent": True,
                    "level": parent.level,
                    "parent_key": parent.key,
                    "start_offset": int(parent.start),
                    "end_offset": int(parent.end),
                }
            )
            entities.append(
                DocumentChunk(
                    document_id=int(document.id),
                    index=PARENT_INDEX_OFFSET + position,
                    text=parent.text,
                    tokens=parent.tokens,
                    heading=parent.heading,
                    vector_id=vector_id,
                    metadata=metadata,
                    created_at=now,
                    updated_at=now,
                )
            )

        def _write(conn):
            for entity in entities:
                row = self.chunks.to_row(entity)
                columns = list(row)
                placeholders = ", ".join("?" for _ in columns)
                conn.execute(
                    f"INSERT INTO document_chunks ({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    tuple(row[column] for column in columns),
                )

        self.db.transaction(_write)

    def _document(self, ref: int | str):
        document_id = Service.resolve_id(self.documents, ref)
        document = self.documents.get(document_id)
        if document is None:
            raise NotFoundError(f"Document '{ref}' not found")
        return document

    def _markdown(self, document) -> str:
        path = Path(document.markdown_path)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")
