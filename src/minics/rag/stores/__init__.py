"""Vector store backends and the factory used by the rest of MiniCS.

Backends: ``chroma`` (default, local persistent), ``sqlite`` (zero-dependency
deterministic tests/small deployments), ``qdrant`` and ``pgvector`` (production
services; optional client dependencies).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from minics.rag.stores.base import DEFAULT_COLLECTION, VectorBackend, VectorStoreError
from minics.rag.stores.chroma import ChromaVectorStore
from minics.rag.stores.sqlite import SQLiteVectorStore

BACKENDS: tuple[str, ...] = ("chroma", "sqlite", "qdrant", "pgvector")


def available_backends() -> list[str]:
    """Backends usable in this environment (client library present/always-on)."""
    available = ["chroma", "sqlite"]
    try:
        import qdrant_client  # noqa: F401

        available.append("qdrant")
    except ImportError:
        pass
    try:
        import psycopg  # noqa: F401

        available.append("pgvector")
    except ImportError:
        pass
    return available


def create_vector_store(
    backend: str = "chroma",
    path: str | Path | None = None,
    *,
    collection: str = DEFAULT_COLLECTION,
    dimension: int | None = None,
    **options: Any,
) -> VectorBackend:
    """Instantiate a vector backend by name.

    ``path`` is the local directory used by ``chroma`` and ``sqlite``; ``qdrant``
    and ``pgvector`` accept service options (``url``/``api_key``, ``dsn``).
    """
    name = (backend or "chroma").lower()
    if name == "chroma":
        return ChromaVectorStore(path or ".", collection=collection, dimension=dimension)
    if name == "sqlite":
        return SQLiteVectorStore(path or ".", collection=collection, dimension=dimension)
    if name == "qdrant":
        from minics.rag.stores.qdrant import QdrantVectorStore

        return QdrantVectorStore(
            url=str(options.get("qdrant_url") or options.get("url") or "http://localhost:6333"),
            api_key=str(options.get("qdrant_api_key") or options.get("api_key") or ""),
            collection=collection,
            dimension=dimension,
        )
    if name == "pgvector":
        from minics.rag.stores.pgvector import PgVectorStore

        return PgVectorStore(
            dsn=str(options.get("pgvector_dsn") or options.get("dsn") or ""),
            collection=collection,
            dimension=dimension,
            table=str(options.get("pgvector_table") or options.get("table") or "minics_vectors"),
        )
    raise VectorStoreError(
        f"Unknown vector store backend '{backend}'. Available: {', '.join(BACKENDS)}"
    )


def where_in(ids: Sequence[int | str]) -> dict[str, Any]:  # pragma: no cover - convenience
    return {"document_id": {"$in": list(ids)}}


__all__ = [
    "BACKENDS",
    "DEFAULT_COLLECTION",
    "ChromaVectorStore",
    "SQLiteVectorStore",
    "VectorBackend",
    "VectorStoreError",
    "available_backends",
    "create_vector_store",
    "where_in",
]
