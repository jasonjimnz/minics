"""pgvector backend (PostgreSQL + ``vector`` extension, optional ``psycopg``).

The table stores one row per vector with the collection scope, the original
vector id, the document text and scalar metadata as JSONB.  Cosine distance is
computed by the database operator ``<=>``; ``score = max(0, 1 - distance)``
matches the Chroma/SQLite contract.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from minics.rag.stores.base import DEFAULT_COLLECTION, VectorBackend, VectorStoreError
from minics.rag.stores.helpers import json_dumps, json_loads, sanitize_metadata

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_TABLE = "minics_vectors"


def _safe_ident(value: str) -> str:
    if not _IDENT.match(value or ""):
        raise VectorStoreError(f"Invalid SQL identifier: {value!r}")
    return value


def table_ddl(table: str = DEFAULT_TABLE, dimension: int = 1536) -> str:
    """DDL for the vector table (idempotent, extension included)."""
    name = _safe_ident(table)
    return (
        "CREATE EXTENSION IF NOT EXISTS vector;\n"
        f"CREATE TABLE IF NOT EXISTS {name} (\n"
        "    collection TEXT NOT NULL,\n"
        "    id         TEXT NOT NULL,\n"
        f"    embedding  vector({int(dimension)}) NOT NULL,\n"
        "    document   TEXT NOT NULL DEFAULT '',\n"
        "    metadata   JSONB NOT NULL DEFAULT '{}'::jsonb,\n"
        "    PRIMARY KEY (collection, id)\n"
        ")"
    )


def sql_where(where: dict[str, Any] | None) -> tuple[str, list[Any]]:
    """Translate a Chroma-style ``where`` mapping into a SQL clause + params."""
    if not where:
        return "", []
    clauses: list[str] = []
    params: list[Any] = []
    for key, condition in where.items():
        column = _safe_ident(key)
        if isinstance(condition, dict):
            if "$in" in condition:
                values = list(condition["$in"])
                placeholders = ", ".join("%s" for _ in values) or "NULL"
                clauses.append(f"metadata->>'{column}' IN ({placeholders})")
                params.extend(values)
            elif "$nin" in condition:
                values = list(condition["$nin"])
                placeholders = ", ".join("%s" for _ in values) or "NULL"
                clauses.append(f"metadata->>'{column}' NOT IN ({placeholders})")
                params.extend(values)
            elif "$ne" in condition:
                clauses.append(f"COALESCE(metadata->>'{column}', '') <> %s")
                params.append(str(condition["$ne"]))
            elif "$eq" in condition:
                clauses.append(f"metadata->>'{column}' = %s")
                params.append(str(condition["$eq"]))
        else:
            clauses.append(f"metadata->>'{column}' = %s")
            params.append(str(condition))
    return " AND ".join(clauses), params


def _vector_literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.10g}" for v in embedding) + "]"


class PgVectorStore(VectorBackend):
    """pgvector backend (PostgreSQL, optional ``psycopg``)."""

    backend_name = "pgvector"

    def __init__(
        self,
        *,
        dsn: str = "",
        collection: str = DEFAULT_COLLECTION,
        dimension: int | None = None,
        table: str = DEFAULT_TABLE,
        connection: Any | None = None,
    ) -> None:
        super().__init__(collection=collection, dimension=dimension)
        self.dsn = dsn
        self.table = _safe_ident(table)
        self._conn = connection
        self._ready = connection is not None

    # -- lifecycle -------------------------------------------------------
    @property
    def connection(self) -> Any:
        if self._conn is None:
            try:
                import psycopg
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise VectorStoreError(
                    "psycopg is not installed. Install it with "
                    "`pip install 'minichat-studio[pgvector]'` or run "
                    "`pip install 'psycopg[binary]'`."
                ) from exc
            if not self.dsn:
                raise VectorStoreError("pgvector_dsn is not configured.")
            self._conn = psycopg.connect(self.dsn, autocommit=True)
        if not self._ready:
            with self._conn.cursor() as cursor:
                cursor.execute(table_ddl(self.table, int(self.dimension or 1536)))
            self._ready = True
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            self._ready = False

    def _execute(self, sql: str, params: Sequence[Any] | None = None) -> list[tuple]:
        conn = self.connection
        with conn.cursor() as cursor:
            cursor.execute(sql, tuple(params or ()))
            if cursor.description is None:
                conn.commit()
                return []
            rows = cursor.fetchall()
        conn.commit()
        return list(rows or [])

    # -- introspection ---------------------------------------------------
    def count(self) -> int:
        rows = self._execute(
            f"SELECT COUNT(*) FROM {self.table} WHERE collection = %s",
            (self.collection_name,),
        )
        return int(rows[0][0]) if rows else 0

    def exists(self, ids: Sequence[str]) -> list[str]:
        if not ids:
            return []
        rows = self._execute(
            f"SELECT id FROM {self.table} WHERE collection = %s AND id = ANY(%s)",
            (self.collection_name, list(ids)),
        )
        found = {row[0] for row in rows}
        return [identifier for identifier in ids if identifier in found]

    def get(self, ids: Sequence[str]) -> dict[str, Any]:
        if not ids:
            return {"ids": [], "documents": [], "metadatas": []}
        rows = self._execute(
            f"SELECT id, document, metadata FROM {self.table} "
            "WHERE collection = %s AND id = ANY(%s)",
            (self.collection_name, list(ids)),
        )
        by_id = {
            row[0]: (
                row[1],
                json_loads(row[2] if isinstance(row[2], str) else json_dumps(row[2]), {}),
            )
            for row in rows
        }
        ordered = [identifier for identifier in ids if identifier in by_id]
        return {
            "ids": ordered,
            "documents": [by_id[i][0] for i in ordered],
            "metadatas": [by_id[i][1] for i in ordered],
        }

    def all_ids(self) -> list[str]:
        rows = self._execute(
            f"SELECT id FROM {self.table} WHERE collection = %s ORDER BY id",
            (self.collection_name,),
        )
        return [str(row[0]) for row in rows]

    def embeddings(self, ids: Sequence[str]) -> list[list[float]]:
        if not ids:
            return []
        rows = self._execute(
            f"SELECT id, embedding::text FROM {self.table} "
            "WHERE collection = %s AND id = ANY(%s)",
            (self.collection_name, list(ids)),
        )
        by_id: dict[str, list[float]] = {}
        for row in rows:
            raw = str(row[1] or "").strip().strip("[]")
            by_id[str(row[0])] = [float(part) for part in raw.split(",") if part.strip()]
        return [by_id[str(identifier)] for identifier in ids if str(identifier) in by_id]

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
                _vector_literal(vector),
                str(documents[index]) if index < len(documents) else "",
                json_dumps(sanitize_metadata(metadatas[index] if index < len(metadatas) else {})),
            )
            for index, (identifier, vector) in enumerate(zip(ids, embeddings, strict=True))
        ]
        conn = self.connection
        with conn.cursor() as cursor:
            cursor.executemany(
                f"INSERT INTO {self.table} (collection, id, embedding, document, metadata) "
                "VALUES (%s, %s, %s::vector, %s, %s::jsonb) "
                "ON CONFLICT (collection, id) DO UPDATE SET "
                "embedding = EXCLUDED.embedding, document = EXCLUDED.document, "
                "metadata = EXCLUDED.metadata",
                rows,
            )
        conn.commit()
        return len(ids)

    def delete(
        self, ids: Sequence[str] | None = None, where: dict[str, Any] | None = None
    ) -> None:
        if ids:
            self._execute(
                f"DELETE FROM {self.table} WHERE collection = %s AND id = ANY(%s)",
                (self.collection_name, list(ids)),
            )
        if where:
            clause, params = sql_where(where)
            self._execute(
                f"DELETE FROM {self.table} WHERE collection = %s AND {clause}",
                (self.collection_name, *params),
            )

    def reset(self) -> None:
        self._execute(
            f"DELETE FROM {self.table} WHERE collection = %s", (self.collection_name,)
        )

    # -- reads -----------------------------------------------------------
    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        clause, params = sql_where(where)
        sql = (
            f"SELECT id, document, metadata, "
            f"1 - (embedding <=> %s::vector) AS score FROM {self.table} "
            "WHERE collection = %s"
        )
        args: list[Any] = [_vector_literal(embedding), self.collection_name]
        if clause:
            sql += f" AND {clause}"
            args.extend(params)
        sql += " ORDER BY embedding <=> %s::vector LIMIT %s"
        args.extend([_vector_literal(embedding), max(1, int(n_results))])
        rows = self._execute(sql, args)
        hits: list[dict[str, Any]] = []
        for row in rows:
            metadata = row[2]
            if isinstance(metadata, str):
                metadata = json_loads(metadata, {})
            score = float(row[3] or 0.0)
            hits.append(
                {
                    "id": row[0],
                    "document": row[1] or "",
                    "metadata": dict(metadata or {}),
                    "distance": 1.0 - score,
                    "score": max(0.0, score),
                }
            )
        return hits
