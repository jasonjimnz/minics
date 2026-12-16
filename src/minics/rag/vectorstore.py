"""Vector store facade — one API, pluggable backends.

``VectorStore(path, backend="chroma"|"sqlite"|"qdrant"|"pgvector", collection=...,
dimension=...)`` keeps the historical constructor (default ``chroma``) and
delegates to the backend implementation in :mod:`minics.rag.stores`.

    >>> store = VectorStore("~/.minics/vectordb")                 # Chroma (default)
    >>> store = VectorStore(path, backend="sqlite")               # SQLite (tests)
    >>> store = create_vector_store("qdrant", url="http://q:6333")  # Qdrant service

See ``docs/migration-stores.md`` for moving a corpus between backends.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from minics.rag.stores import BACKENDS, create_vector_store
from minics.rag.stores.base import DEFAULT_COLLECTION, VectorBackend, VectorStoreError

__all__ = ["BACKENDS", "DEFAULT_COLLECTION", "VectorStore", "VectorStoreError"]


class VectorStore:
    """Backend-agnostic vector store facade (thread-safe via the backend)."""

    def __init__(
        self,
        path: str | Path | None,
        *,
        collection: str = DEFAULT_COLLECTION,
        dimension: int | None = None,
        backend: str = "chroma",
        **options: Any,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.collection_name = collection
        self.dimension = dimension
        self.backend: str = (backend or "chroma").lower()
        self._backend: VectorBackend = create_vector_store(
            self.backend,
            self.path,
            collection=collection,
            dimension=dimension,
            **options,
        )

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:
        self._backend.close()

    # -- introspection ---------------------------------------------------
    def count(self) -> int:
        return self._backend.count()

    def exists(self, ids: Sequence[str]) -> list[str]:
        return self._backend.exists(ids)

    def get(self, ids: Sequence[str]) -> dict[str, Any]:
        return self._backend.get(ids)

    def all_ids(self) -> list[str]:
        return self._backend.all_ids()

    def embeddings(self, ids: Sequence[str]) -> list[list[float]]:
        return self._backend.embeddings(ids)

    # -- writes ----------------------------------------------------------
    def upsert(
        self,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str] | None = None,
        metadatas: Sequence[dict[str, Any]] | None = None,
    ) -> int:
        return self._backend.upsert(ids, embeddings, documents=documents, metadatas=metadatas)

    def delete(
        self, ids: Sequence[str] | None = None, where: dict[str, Any] | None = None
    ) -> None:
        self._backend.delete(ids=ids, where=where)

    def delete_document(self, document_id: int) -> None:
        self._backend.delete_document(document_id)

    def reset(self) -> None:
        self._backend.reset()

    # -- reads -----------------------------------------------------------
    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        return self._backend.query(embedding, n_results=n_results, where=where)
