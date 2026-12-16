"""Vector store backend contract.

Every backend (ChromaDB, SQLite, Qdrant, pgvector) implements the same small
surface so the rest of MiniCS (indexer, retriever, proxy) is backend-agnostic:

    upsert(ids, embeddings, documents, metadatas) -> int
    query(embedding, n_results, where) -> [hit, ...]
    exists(ids) / get(ids) / count() / delete(ids, where) / delete_document(id) / reset()

A ``hit`` is a mapping::

    {"id": str, "document": str, "metadata": dict,
     "distance": float, "score": float}

``score`` is ``max(0, 1 - distance)`` with ``distance = 1 - cosine_similarity``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

DEFAULT_COLLECTION = "minics"


class VectorStoreError(RuntimeError):
    """Raised for vector store failures."""


class VectorBackend(ABC):
    """Common interface for all vector store backends."""

    backend_name: str = "base"

    def __init__(
        self,
        collection: str = DEFAULT_COLLECTION,
        dimension: int | None = None,
    ) -> None:
        self.collection_name = collection
        self.dimension = dimension

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:  # pragma: no cover - optional resource cleanup
        return None

    # -- introspection ---------------------------------------------------
    @abstractmethod
    def count(self) -> int: ...

    @abstractmethod
    def exists(self, ids: Sequence[str]) -> list[str]: ...

    @abstractmethod
    def get(self, ids: Sequence[str]) -> dict[str, Any]: ...

    @abstractmethod
    def all_ids(self) -> list[str]: ...

    @abstractmethod
    def embeddings(self, ids: Sequence[str]) -> list[list[float]]: ...

    # -- writes ----------------------------------------------------------
    @abstractmethod
    def upsert(
        self,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str] | None = None,
        metadatas: Sequence[dict[str, Any]] | None = None,
    ) -> int: ...

    @abstractmethod
    def delete(
        self, ids: Sequence[str] | None = None, where: dict[str, Any] | None = None
    ) -> None: ...

    def delete_document(self, document_id: int) -> None:
        self.delete(where={"document_id": int(document_id)})

    @abstractmethod
    def reset(self) -> None: ...

    # -- reads -----------------------------------------------------------
    @abstractmethod
    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]: ...
