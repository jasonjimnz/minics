# Vector store backends & migration (local → production)

MiniCS exposes one vector API (`VectorStore` / `minics.rag.stores`) with
pluggable backends. The retrieval pipeline (chunk → embed → retrieve → RRF →
rerank) is backend-agnostic: the **same corpus + same embedding model** must
produce the **same top-k** on every backend (property tested in
`tests/test_stores.py`).

| Backend | Config value | Storage | Needs | Use |
| --- | --- | --- | --- | --- |
| **ChromaDB** (default) | `chroma` | `~/.minics/vectordb` (persistent, cosine HNSW) | bundled `chromadb` | Local desktop / single user |
| **SQLite** | `sqlite` | `~/.minics/vectordb/vectors.sqlite3` (exact brute-force cosine) | none (stdlib) | Tests, tiny corpora, deterministic fixtures |
| **Qdrant** | `qdrant` | Qdrant HTTP service | `qdrant-client` (`pip install qdrant-client`), `qdrant_url` | Shared / production service |
| **pgvector** | `pgvector` | PostgreSQL table + `vector` extension | `psycopg` (`pip install 'psycopg[binary]'`), `pgvector_dsn` | Lab already on Postgres |

All backends use the same hit contract: `{"id", "document", "metadata",
"distance", "score"}` with `distance = 1 - cosine_similarity` and
`score = max(0, 1 - distance)`. Metadata is reduced to scalars (lists become
comma-joined strings) and the `where` filter accepts either equality
(`{"document_id": 3}`) or set membership (`{"document_id": {"$in": [1, 2]}}`).

## Selecting a backend

`~/.minics/config.json` (or `minics setup` / the Settings API):

```json
{
  "vector_store": {
    "backend": "qdrant",
    "collection": "minics",
    "qdrant_url": "http://qdrant.lab:6333",
    "qdrant_api_key": "",
    "pgvector_dsn": "",
    "pgvector_table": "minics_vectors"
  }
}
```

For pgvector a typical DSN is
`postgresql://minics:secret@postgres.lab:5432/minics`. The `vector` extension
must be available on the server; MiniCS runs `CREATE EXTENSION IF NOT EXISTS
vector` and creates the table (`vector(<embedding.dimension>)`) on first use.

Programmatically:

```python
from minics.rag import VectorStore
from minics.rag.stores import create_vector_store

local = VectorStore("~/.minics/vectordb")                       # Chroma (default)
tests = VectorStore(tmp_path / "db", backend="sqlite", dimension=8)
qdrant = create_vector_store("qdrant", url="http://qdrant.lab:6333", dimension=1536)
pg = create_vector_store("pgvector", dsn="postgresql://…/minics", dimension=1536)
```

`VectorStore(path, backend=..., collection=..., dimension=...)` keeps the
historical signature (Chroma default), so existing code and stores keep working.

## Migrating an existing local store (Chroma) to Qdrant / pgvector

The index is derived data: chunking, embeddings and metadata are all produced
by MiniCS. The reliable migration is a **re-index**, not a binary copy —
re-chunking guarantees units match the current `chunk_size`/chunking settings.

1. **Stop writers** (`minics serve` / `minics proxy`) so no indexing job is
   mid-flight.
2. **Point the config at the target backend** (see JSON above) and keep the
   same embedding settings (`embedding.model`, `embedding.dimension`) — vector
   dimensions must match the target collection.
3. **Re-index everything**:

   ```bash
   minics reindex            # vector store + graph, same documents
   ```

   The indexer writes to whichever backend `vector_store.backend` selects.
4. **Verify parity** on a few golden queries before switching traffic:

   ```bash
   minics search "prescripción de la deuda tributaria" --top-k 5
   ```

   or programmatically with the evaluation harness:

   ```python
   from minics.eval import EvalSuite, GoldenQuery, GoldenSpan, check_regression
   ```

   Compare `recall_at_k` / top-k ids against the baseline snapshot taken on
   Chroma (`EvalSuite(...).snapshot_baseline("baseline.json")`).
5. **Rollback** is the reverse: set `vector_store.backend = "chroma"` (the local
   Chroma directory is untouched by the migration).

### Data model mapping

| Concept | Chroma | SQLite | Qdrant | pgvector |
| --- | --- | --- | --- | --- |
| Collection | collection name | `collection` column | collection name | `collection` column |
| Id | `id` | `id` (PK with collection) | UUIDv5 of the id; original id in payload `_vector_id` | `id` (PK with collection) |
| Vector | `embeddings` | JSON in `embedding` column | point vector | `vector(dim)` column |
| Document text | `documents` | `document` column | payload `_document` | `document` column |
| Metadata | `metadatas` (scalars) | JSON `metadata` column | point payload | `metadata` JSONB |
| Distance | cosine | cosine (Python) | `Distance.COSINE` | `<=>` cosine operator |

### Notes

- Qdrant point ids must be UUIDs or integers; MiniCS derives a stable UUIDv5
  from the deterministic vector id (`doc-<id>-chunk-<n>`) and keeps the original
  id in the payload, so hit ids are identical across backends.
- SQLite is exact brute-force cosine: ideal for tests and small corpora, not
  intended for large production collections.
- `pgvector` and `qdrant` are optional dependencies; the core package does not
  import them unless the backend is selected, and without them the backend
  raises `VectorStoreError` with an actionable install message.
- The parity tests in `tests/test_stores.py` run SQLite + Chroma locally and
  parametrise Qdrant/pgvector: real service tests run only when `QDRANT_URL` /
  `PGVECTOR_DSN` are set and the client library is installed; otherwise they are
  explicitly skipped with the reason.
