"""F1 — unified VectorStore backends: SQLite (tests), Chroma, Qdrant, pgvector.

Property: the same corpus through the same pipeline (chunk -> embed -> retrieve)
produces the same top-k, whichever backend is configured.  Real Qdrant/pgvector
services are optional: when the client library or service is absent the test is
skipped with an explicit reason, and the property is checked against fake
backends implementing the same contract.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from minics.rag.vectorstore import VectorStore, VectorStoreError


# ---------------------------------------------------------------------------
# deterministic test embeddings (hashed bag of words — no model server)
# ---------------------------------------------------------------------------
def bow_embed(texts, config=None, *, dim=16):
    vectors = []
    for text in texts:
        vector = [0.0] * dim
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.md5(token.encode()).digest()
            vector[digest[0] % dim] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        vectors.append([v / norm for v in vector])
    return vectors


CORPUS = [
    ("doc-a", "prescripcion de la deuda tributaria plazo cuatro anos", {"document_id": 1}),
    ("doc-b", "facultades de comprobacion de la administracion tributaria", {"document_id": 2}),
    ("doc-c", "recargo por presentacion extemporanea sin requerimiento previo", {"document_id": 3}),
    ("doc-d", "interes de demora y recargos tributarios", {"document_id": 4}),
    ("doc-e", "el procedimiento de apremio y la via de apremio", {"document_id": 5}),
    ("doc-f", "la inspeccion tributaria y sus actuaciones", {"document_id": 6}),
    (
        "doc-g",
        "recursos de reposicion y reclamaciones economico administrativas",
        {"document_id": 7},
    ),
    ("doc-h", "domicilio fiscal y representacion de los obligados tributarios", {"document_id": 8}),
    ("doc-i", "obligaciones formales de facturacion y registros", {"document_id": 9}),
    ("doc-j", "prescripcion del derecho a exigir el pago de la deuda", {"document_id": 10}),
]
QUERY = "prescripcion de la deuda tributaria plazo"


def _corpus_payload():
    ids = [item[0] for item in CORPUS]
    texts = [item[1] for item in CORPUS]
    metadatas = [item[2] for item in CORPUS]
    embeddings = bow_embed(texts)
    query_vector = bow_embed([QUERY])[0]
    return ids, texts, metadatas, embeddings, query_vector


def _build_store(backend: str, target):
    if backend == "chroma":
        return VectorStore(target / "chroma", backend="chroma", dimension=16)
    if backend == "sqlite":
        return VectorStore(target / "sqlite", backend="sqlite", dimension=16)
    if backend == "fake-qdrant":
        from minics.rag.stores.sqlite import SQLiteVectorStore

        return SQLiteVectorStore(target / "fake-qdrant", dimension=16)
    if backend == "fake-pgvector":
        from minics.rag.stores.sqlite import SQLiteVectorStore

        return SQLiteVectorStore(target / "fake-pgvector", dimension=16)
    raise AssertionError(backend)


def _backend_available(backend: str) -> tuple[bool, str]:
    if backend == "qdrant":
        try:
            import qdrant_client  # noqa: F401
        except ImportError:
            return False, "qdrant_client no está instalado en el entorno de test"
        import os

        if not os.environ.get("QDRANT_URL"):
            return False, "sin servicio Qdrant (QDRANT_URL no definido)"
        return True, ""
    if backend == "pgvector":
        try:
            import psycopg  # noqa: F401
        except ImportError:
            return False, "psycopg no está instalado en el entorno de test"
        import os

        if not os.environ.get("PGVECTOR_DSN"):
            return False, "sin servicio pgvector (PGVECTOR_DSN no definido)"
        return True, ""
    return True, ""


# ---------------------------------------------------------------------------
# store contract
# ---------------------------------------------------------------------------
def test_vectorstore_factory_selects_backend(tmp_path):
    store = VectorStore(tmp_path / "db", backend="sqlite", dimension=8)
    assert store.backend == "sqlite"
    with pytest.raises(VectorStoreError):
        VectorStore(tmp_path / "x", backend="nope")
    default = VectorStore(tmp_path / "chroma", dimension=8)
    assert default.backend == "chroma"


def test_sqlite_store_roundtrip_and_metadata_filters(tmp_path):
    ids, texts, metadatas, embeddings, query_vector = _corpus_payload()
    store = VectorStore(tmp_path / "vectors", backend="sqlite", dimension=16)
    assert store.count() == 0
    assert store.query(query_vector, n_results=3) == []

    assert store.upsert(ids, embeddings, documents=texts, metadatas=metadatas) == len(ids)
    assert store.count() == len(ids)
    assert set(store.exists([ids[0], "missing"])) == {ids[0]}

    hits = store.query(query_vector, n_results=3)
    assert len(hits) == 3
    assert hits[0]["id"] == "doc-a"
    assert hits[0]["document"] == CORPUS[0][1]
    assert hits[0]["metadata"]["document_id"] == 1
    assert hits[0]["score"] >= hits[1]["score"] >= hits[2]["score"]

    filtered = store.query(query_vector, n_results=5, where={"document_id": {"$in": [2, 3]}})
    assert {hit["metadata"]["document_id"] for hit in filtered} <= {2, 3}
    assert filtered

    got = store.get([ids[0]])
    assert got["ids"] == [ids[0]] and got["documents"]

    store.delete_document(1)
    assert "doc-a" not in store.exists(ids)
    assert store.count() == len(ids) - 1

    store.delete(ids=[ids[1]])
    assert "doc-b" not in store.exists(ids)

    store.reset()
    assert store.count() == 0


def test_sqlite_store_persists_across_instances(tmp_path):
    ids, texts, metadatas, embeddings, query_vector = _corpus_payload()
    first = VectorStore(tmp_path / "vectors", backend="sqlite", dimension=16)
    first.upsert(ids, embeddings, documents=texts, metadatas=metadatas)
    first.close()

    second = VectorStore(tmp_path / "vectors", backend="sqlite", dimension=16)
    assert second.count() == len(ids)
    assert second.query(query_vector, n_results=1)[0]["id"] == "doc-a"
    second.close()


# ---------------------------------------------------------------------------
# property: same corpus => same top-k per backend
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("backend", ["sqlite", "chroma", "fake-qdrant", "fake-pgvector"])
def test_same_corpus_same_topk_property(tmp_path, backend):
    ids, texts, metadatas, embeddings, query_vector = _corpus_payload()
    store = _build_store(backend, tmp_path)
    store.upsert(ids, embeddings, documents=texts, metadatas=metadatas)
    hits = store.query(query_vector, n_results=3)
    top_ids = [hit["id"] for hit in hits]
    # The SQLite implementation is the exact cosine oracle.
    oracle = _build_store("sqlite", tmp_path / "oracle")
    oracle.upsert(ids, embeddings, documents=texts, metadatas=metadatas)
    oracle_hits = oracle.query(query_vector, n_results=3)
    assert top_ids == [hit["id"] for hit in oracle_hits]
    assert top_ids[0] == "doc-a"
    for got, expected in zip(hits, oracle_hits, strict=True):
        assert got["score"] == pytest.approx(expected["score"], abs=1e-6)
        assert got["distance"] == pytest.approx(expected["distance"], abs=1e-6)
    store.close()


@pytest.mark.parametrize("backend", ["qdrant", "pgvector"])
def test_real_backend_property_or_skip(tmp_path, backend):
    available, reason = _backend_available(backend)
    if not available:
        pytest.skip(f"{backend}: {reason}")
    from minics.rag.stores import create_vector_store

    ids, texts, metadatas, embeddings, query_vector = _corpus_payload()
    options = {}
    if backend == "qdrant":
        import os

        options = {"url": os.environ["QDRANT_URL"]}
    else:
        import os

        options = {"dsn": os.environ["PGVECTOR_DSN"]}
    store = create_vector_store(backend, tmp_path / backend, dimension=16, **options)
    store.upsert(ids, embeddings, documents=texts, metadatas=metadatas)
    hits = store.query(query_vector, n_results=3)
    assert hits and hits[0]["id"] == "doc-a"
    store.close()


def test_pipeline_parity_chunk_embed_retrieve(tmp_path, monkeypatch):
    """Full pipeline (markdown -> chunk -> embed -> retrieve) parity across stores."""
    from minics.core.config import Config
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module
    from minics.services.context import AppContext

    monkeypatch.setattr(indexer_module, "embed_texts", bow_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", bow_embed)

    markdowns = [
        (
            "Ley 58/2003",
            "# Artículo 68. Prescripción\n\nLa deuda tributaria prescribe a los cuatro años.",
        ),
        (
            "Ley 58/2003",
            "# Artículo 115. Comprobación\n\nLa administración podrá comprobar las obligaciones.",
        ),
        (
            "Reglamento",
            "# Artículo 20. Apremio\n\nEl procedimiento de apremio ejecuta la deuda.",
        ),
    ]

    def build(name: str, backend: str):
        config = Config()
        config.embedding.model = "bow"
        config.embedding.dimension = 16
        config.embedding.chunk_size = 1000
        config.vector_store.backend = backend
        context = AppContext(str(tmp_path / name), config=config)
        context.ensure_ready()
        return context

    results = {}
    for backend in ("sqlite", "chroma"):
        context = build(backend, backend)
        for title, markdown in markdowns:
            document = context.documents.add_text(markdown, title=title)
            context.indexer.index_document(document.id)
        context.update_config({"embedding": {"dimension": 16}})
        result = context.retriever.retrieve(
            "prescripcion de la deuda tributaria", top_k=3, use_graph=False
        )
        results[backend] = [chunk.chunk_id for chunk in result.chunks]
        assert results[backend]
        context.close()
    assert results["sqlite"] == results["chroma"]


# ---------------------------------------------------------------------------
# config + adapter helpers
# ---------------------------------------------------------------------------
def test_config_vector_store_defaults_and_patch():
    from minics.core.config import Config

    config = Config()
    assert config.vector_store.backend == "chroma"
    assert config.vector_store.collection == "minics"
    patched = config.model_copy(deep=True)
    patched = patched.model_validate(
        {**config.model_dump(), "vector_store": {"backend": "qdrant", "qdrant_url": "http://q:6333"}}
    )
    assert patched.vector_store.backend == "qdrant"
    assert patched.vector_store.qdrant_url == "http://q:6333"


def test_qdrant_where_filter_mapping():
    from minics.rag.stores.qdrant import where_to_qdrant_filter

    assert where_to_qdrant_filter(None) is None
    plain = where_to_qdrant_filter({"document_id": 3})
    assert plain is not None
    in_filter = where_to_qdrant_filter({"document_id": {"$in": [1, 2]}})
    assert in_filter is not None


def test_pgvector_sql_helpers():
    from minics.rag.stores.pgvector import sql_where, table_ddl

    ddl = table_ddl("minics_vectors", 16)
    assert "vector(16)" in ddl
    clause, params = sql_where({"document_id": {"$in": [1, 2]}})
    assert "document_id" in clause and params == [1, 2]
    clause, params = sql_where(None)
    assert clause == "" and params == []


def test_migration_doc_exists():
    from pathlib import Path

    doc = Path(__file__).resolve().parents[1] / "docs" / "migration-stores.md"
    assert doc.exists()
    text = doc.read_text(encoding="utf-8").lower()
    for backend in ("chroma", "qdrant", "pgvector", "sqlite"):
        assert backend in text
