"""Qdrant backend (HTTP, optional dependency ``qdrant-client``).

The adapter only depends on the standard Qdrant client API (``upsert``,
``query_points``/``search``, ``delete``, ``retrieve``, ``count``).  When
``qdrant-client`` is not installed it raises :class:`VectorStoreError` with a
clear message; MiniCS's core never imports it eagerly.

Point ids must be valid Qdrant ids (UUID/int), so the original deterministic
vector id (``doc-1-chunk-0``) is stored in the payload under ``_vector_id`` and
mapped through a stable UUIDv5.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from minics.rag.stores.base import DEFAULT_COLLECTION, VectorBackend, VectorStoreError
from minics.rag.stores.helpers import json_loads, sanitize_metadata

_POINT_NAMESPACE = uuid.UUID("6f0e1a9b-4a8f-4d0a-9f3e-2d6a7b1c5e21")
_INTERNAL_KEYS = ("_vector_id",)


def point_id(vector_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, str(vector_id)))


def where_to_qdrant_filter(where: dict[str, Any] | None) -> dict[str, Any] | None:
    """Translate a Chroma-style ``where`` mapping into a Qdrant REST filter."""
    if not where:
        return None
    must: list[dict[str, Any]] = []
    must_not: list[dict[str, Any]] = []
    for key, condition in where.items():
        if isinstance(condition, dict):
            if "$in" in condition:
                must.append({"key": key, "match": {"any": list(condition["$in"])}})
            elif "$nin" in condition:
                must_not.append({"key": key, "match": {"any": list(condition["$nin"])}})
            elif "$ne" in condition:
                must_not.append({"key": key, "match": {"value": condition["$ne"]}})
            elif "$eq" in condition:
                must.append({"key": key, "match": {"value": condition["$eq"]}})
        else:
            must.append({"key": key, "match": {"value": condition}})
    payload: dict[str, Any] = {}
    if must:
        payload["must"] = must
    if must_not:
        payload["must_not"] = must_not
    return payload or None


class QdrantVectorStore(VectorBackend):
    """Qdrant backend using the official Python client (cosine distance)."""

    backend_name = "qdrant"

    def __init__(
        self,
        *,
        url: str = "http://localhost:6333",
        api_key: str = "",
        collection: str = DEFAULT_COLLECTION,
        dimension: int | None = None,
        client: Any | None = None,
    ) -> None:
        super().__init__(collection=collection, dimension=dimension)
        self.url = url
        self.api_key = api_key
        self._client = client
        self._ready = False

    # -- lifecycle -------------------------------------------------------
    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                from qdrant_client import QdrantClient
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise VectorStoreError(
                    "qdrant-client is not installed. Install it with "
                    "`pip install 'minichat-studio[qdrant]'` or run `pip install qdrant-client`."
                ) from exc
            self._client = QdrantClient(url=self.url, api_key=self.api_key or None)
        if not self._ready:
            self._ensure_collection()
            self._ready = True
        return self._client

    def _ensure_collection(self) -> None:
        client = self._client
        exists = False
        checker = getattr(client, "collection_exists", None)
        if callable(checker):
            try:
                exists = bool(checker(self.collection_name))
            except Exception:  # noqa: BLE001 - older clients
                exists = False
        if exists:
            return
        size = int(self.dimension or 1)
        try:
            from qdrant_client.models import Distance, VectorParams

            vectors_config = VectorParams(size=size, distance=Distance.COSINE)
        except ImportError:  # pragma: no cover - injected fake client
            vectors_config = {"size": size, "distance": "Cosine"}
        client.create_collection(
            collection_name=self.collection_name, vectors_config=vectors_config
        )

    # -- introspection ---------------------------------------------------
    def count(self) -> int:
        result = self.client.count(collection_name=self.collection_name, exact=True)
        if isinstance(result, dict):
            return int(result.get("count", 0))
        return int(getattr(result, "count", 0))

    def exists(self, ids: Sequence[str]) -> list[str]:
        if not ids:
            return []
        wanted = list(ids)
        found = self._retrieve_ids(wanted)
        return [identifier for identifier in wanted if identifier in found]

    def _retrieve_ids(self, ids: Sequence[str]) -> set[str]:
        points = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id(identifier) for identifier in ids],
            with_payload=True,
            with_vectors=False,
        )
        found: set[str] = set()
        for point in points or []:
            payload = _payload_of(point)
            identifier = payload.get("_vector_id")
            if identifier:
                found.add(str(identifier))
        return found

    def get(self, ids: Sequence[str]) -> dict[str, Any]:
        if not ids:
            return {"ids": [], "documents": [], "metadatas": []}
        points = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id(identifier) for identifier in ids],
            with_payload=True,
            with_vectors=False,
        )
        by_id: dict[str, Any] = {}
        for point in points or []:
            payload = _payload_of(point)
            identifier = str(payload.get("_vector_id") or getattr(point, "id", ""))
            metadata = {k: v for k, v in payload.items() if k not in _INTERNAL_KEYS}
            by_id[identifier] = (payload.get("_document", ""), metadata)
        ordered = [identifier for identifier in ids if identifier in by_id]
        return {
            "ids": ordered,
            "documents": [by_id[i][0] for i in ordered],
            "metadatas": [by_id[i][1] for i in ordered],
        }

    def all_ids(self) -> list[str]:
        client = self.client
        out: list[str] = []
        offset: Any = None
        while True:
            if hasattr(client, "scroll"):
                records, next_offset = client.scroll(
                    collection_name=self.collection_name,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
            else:  # pragma: no cover - older clients
                break
            for record in records or []:
                payload = _payload_of(record)
                identifier = payload.get("_vector_id")
                if identifier:
                    out.append(str(identifier))
            if not next_offset:
                break
            offset = next_offset
        return sorted(out)

    def embeddings(self, ids: Sequence[str]) -> list[list[float]]:
        if not ids:
            return []
        points = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id(str(identifier)) for identifier in ids],
            with_payload=True,
            with_vectors=True,
        )
        by_id: dict[str, list[float]] = {}
        for point in points or []:
            payload = _payload_of(point)
            identifier = str(payload.get("_vector_id") or getattr(point, "id", ""))
            vector = (
                point.get("vector")
                if isinstance(point, dict)
                else getattr(point, "vector", None)
            )
            by_id[identifier] = [float(value) for value in (vector or [])]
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
        points = []
        for index, (identifier, vector) in enumerate(zip(ids, embeddings, strict=True)):
            payload = sanitize_metadata(metadatas[index] if index < len(metadatas) else {})
            payload["_vector_id"] = str(identifier)
            payload["_document"] = str(documents[index]) if index < len(documents) else ""
            points.append(
                {
                    "id": point_id(str(identifier)),
                    "vector": [float(v) for v in vector],
                    "payload": payload,
                }
            )
        self.client.upsert(collection_name=self.collection_name, points=points, wait=True)
        return len(ids)

    def delete(
        self, ids: Sequence[str] | None = None, where: dict[str, Any] | None = None
    ) -> None:
        if ids:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=[point_id(str(identifier)) for identifier in ids],
                wait=True,
            )
        if where:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector={"filter": where_to_qdrant_filter(where)},
                wait=True,
            )

    def reset(self) -> None:
        try:
            self.client.delete_collection(self.collection_name)
        except Exception:  # noqa: BLE001 - may not exist
            pass
        self._ready = False
        if self._client is not None:
            self._ensure_collection()
            self._ready = True

    # -- reads -----------------------------------------------------------
    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        query_filter = where_to_qdrant_filter(where)
        client = self.client
        if hasattr(client, "query_points"):
            response = client.query_points(
                collection_name=self.collection_name,
                query=[float(v) for v in embedding],
                limit=max(1, int(n_results)),
                query_filter=query_filter,
                with_payload=True,
            )
            points = getattr(response, "points", response)
        else:  # pragma: no cover - older client
            points = client.search(
                collection_name=self.collection_name,
                query_vector=[float(v) for v in embedding],
                limit=max(1, int(n_results)),
                query_filter=query_filter,
                with_payload=True,
            )
        hits: list[dict[str, Any]] = []
        for point in points or []:
            payload = _payload_of(point)
            identifier = str(payload.get("_vector_id") or getattr(point, "id", ""))
            metadata = {k: v for k, v in payload.items() if k not in _INTERNAL_KEYS}
            document = str(payload.get("_document") or "")
            score = float(getattr(point, "score", 0.0) or 0.0)
            hits.append(
                {
                    "id": identifier,
                    "document": document,
                    "metadata": {k: v for k, v in metadata.items() if k != "_document"},
                    "distance": 1.0 - score,
                    "score": max(0.0, score),
                }
            )
        return hits


def _payload_of(point: Any) -> dict[str, Any]:
    if isinstance(point, dict):
        payload = point.get("payload")
    else:
        payload = getattr(point, "payload", None)
    if isinstance(payload, str):
        payload = json_loads(payload, {})
    return dict(payload or {})
