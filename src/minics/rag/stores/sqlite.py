"""SQLite vector backend — dependency-free, deterministic, used by tests and
small local deployments.

Vectors live in a single SQLite file (``<path>/vectors.sqlite3``) and queries
are brute-force cosine similarity over the collection rows.  For the corpus
sizes MiniCS handles locally (hundreds to a few thousand units) this is fast,
exact and, unlike ANN indexes, produces deterministic tie-free ordering.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from minics.rag.stores.base import DEFAULT_COLLECTION, VectorBackend, VectorStoreError
from minics.rag.stores.helpers import (
    build_hit,
    cosine_similarity,
    json_dumps,
    json_loads,
    metadata_matches,
    sanitize_metadata,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors (
    collection TEXT NOT NULL,
    id         TEXT NOT NULL,
    embedding  TEXT NOT NULL,
    document   TEXT NOT NULL DEFAULT '',
    metadata   TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (collection, id)
)
"""


class SQLiteVectorStore(VectorBackend):
    """Brute-force cosine vector store on SQLite."""

    backend_name = "sqlite"

    def __init__(
        self,
        path: str | Path,
        *,
        collection: str = DEFAULT_COLLECTION,
        dimension: int | None = None,
    ) -> None:
        super().__init__(collection=collection, dimension=dimension)
        self.path = Path(path)
        if self.path.suffix in (".sqlite3", ".db", ".sqlite"):
            self.file = self.path
        else:
            self.file = self.path / "vectors.sqlite3"
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    # -- lifecycle -------------------------------------------------------
    @property
    def connection(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(str(self.file), check_same_thread=False)
                self._conn.row_factory = sqlite3.Row
                self._conn.execute(_SCHEMA)
                self._conn.commit()
            return self._conn

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    # -- introspection ---------------------------------------------------
    def count(self) -> int:
        with self._lock:
            row = self.connection.execute(
                "SELECT COUNT(*) AS n FROM vectors WHERE collection = ?",
                (self.collection_name,),
            ).fetchone()
        return int(row["n"] if row else 0)

    def exists(self, ids: Sequence[str]) -> list[str]:
        if not ids:
            return []
        wanted = list(ids)
        placeholders = ", ".join("?" for _ in wanted)
        with self._lock:
            rows = self.connection.execute(
                f"SELECT id FROM vectors WHERE collection = ? AND id IN ({placeholders})",
                (self.collection_name, *wanted),
            ).fetchall()
        found = {row["id"] for row in rows}
        return [identifier for identifier in wanted if identifier in found]

    def get(self, ids: Sequence[str]) -> dict[str, Any]:
        if not ids:
            return {"ids": [], "documents": [], "metadatas": []}
        wanted = list(ids)
        placeholders = ", ".join("?" for _ in wanted)
        with self._lock:
            rows = self.connection.execute(
                f"SELECT id, document, metadata FROM vectors "
                f"WHERE collection = ? AND id IN ({placeholders})",
                (self.collection_name, *wanted),
            ).fetchall()
        by_id = {row["id"]: row for row in rows}
        ordered = [by_id[identifier] for identifier in wanted if identifier in by_id]
        return {
            "ids": [row["id"] for row in ordered],
            "documents": [row["document"] for row in ordered],
            "metadatas": [json_loads(row["metadata"], {}) for row in ordered],
        }

    def all_ids(self) -> list[str]:
        with self._lock:
            rows = self.connection.execute(
                "SELECT id FROM vectors WHERE collection = ? ORDER BY id",
                (self.collection_name,),
            ).fetchall()
        return [row["id"] for row in rows]

    def embeddings(self, ids: Sequence[str]) -> list[list[float]]:
        if not ids:
            return []
        wanted = list(ids)
        placeholders = ", ".join("?" for _ in wanted)
        with self._lock:
            rows = self.connection.execute(
                f"SELECT id, embedding FROM vectors "
                f"WHERE collection = ? AND id IN ({placeholders})",
                (self.collection_name, *wanted),
            ).fetchall()
        by_id = {row["id"]: json_loads(row["embedding"], []) for row in rows}
        return [
            [float(v) for v in by_id[identifier]]
            for identifier in wanted
            if identifier in by_id
        ]

    # -- writes ----------------------------------------------------------
    def upsert(
        self,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str] | None = None,
        metadatas: Sequence[dict[str, Any]] | None = None,
    ) -> int:
        if not ids:
            return 0
        if len(ids) != len(embeddings):
            raise VectorStoreError("ids and embeddings must have the same length.")
        documents = list(documents) if documents is not None else [""] * len(ids)
        metadatas = list(metadatas) if metadatas is not None else [{} for _ in ids]
        rows = [
            (
                self.collection_name,
                str(identifier),
                json_dumps([float(v) for v in vector]),
                str(documents[index]) if index < len(documents) else "",
                json_dumps(sanitize_metadata(metadatas[index] if index < len(metadatas) else {})),
            )
            for index, (identifier, vector) in enumerate(zip(ids, embeddings, strict=True))
        ]
        with self._lock:
            self.connection.executemany(
                "INSERT INTO vectors (collection, id, embedding, document, metadata) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(collection, id) DO UPDATE SET "
                "embedding = excluded.embedding, document = excluded.document, "
                "metadata = excluded.metadata",
                rows,
            )
            self.connection.commit()
        return len(ids)

    def delete(
        self, ids: Sequence[str] | None = None, where: dict[str, Any] | None = None
    ) -> None:
        if not ids and not where:
            return
        with self._lock:
            if ids:
                wanted = list(ids)
                placeholders = ", ".join("?" for _ in wanted)
                self.connection.execute(
                    f"DELETE FROM vectors WHERE collection = ? AND id IN ({placeholders})",
                    (self.collection_name, *wanted),
                )
            if where:
                matching = [
                    identifier
                    for identifier, metadata in self._iter_metadata()
                    if metadata_matches(metadata, where)
                ]
                for identifier in matching:
                    self.connection.execute(
                        "DELETE FROM vectors WHERE collection = ? AND id = ?",
                        (self.collection_name, identifier),
                    )
            self.connection.commit()

    def reset(self) -> None:
        with self._lock:
            self.connection.execute(
                "DELETE FROM vectors WHERE collection = ?", (self.collection_name,)
            )
            self.connection.commit()

    # -- reads -----------------------------------------------------------
    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.connection.execute(
                "SELECT id, embedding, document, metadata FROM vectors WHERE collection = ?",
                (self.collection_name,),
            ).fetchall()
        scored: list[dict[str, Any]] = []
        for row in rows:
            metadata = json_loads(row["metadata"], {})
            if not metadata_matches(metadata, where):
                continue
            vector = json_loads(row["embedding"], [])
            similarity = cosine_similarity(embedding, vector)
            scored.append(build_hit(row["id"], row["document"], metadata, similarity=similarity))
        scored.sort(key=lambda hit: (-hit["score"], hit["id"]))
        return scored[: max(1, int(n_results))]

    # -- internals -------------------------------------------------------
    def _iter_metadata(self):
        rows = self.connection.execute(
            "SELECT id, metadata FROM vectors WHERE collection = ?", (self.collection_name,)
        ).fetchall()
        for row in rows:
            yield row["id"], json_loads(row["metadata"], {})
