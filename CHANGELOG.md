# Changelog

All notable changes to `minichat-studio` (MiniCS) are documented here.
The project follows [Semantic Versioning](https://semver.org/): the public
API only grows within a minor series (additions are backward-compatible).

## Release entry pattern (semver + migration guides)

Every release entry uses these sections; the **Migration guide** is mandatory
whenever a release changes or deprecates anything (additive-only releases state
that no code changes are required):

```markdown
## [x.y.0] — YYYY-MM-DD
### Added
### Changed
### Deprecated            (symbol → since → removed in ≥2 minors later → alternative)
### Migration guide (prev → x.y.0)
```

Policy and tooling: see `docs/public-api.md` (declared public API, deprecation
window ≥2 minors enforced by `minics.deprecation`, compatibility check
`tools/check_compat.py` + `tests/test_compat_0_7_0.py` run in CI).

## [0.7.0] — 2026-12-17

Ciclo de mejoras F0–F5: eval medido, stores intercambiables, chunking
jerárquico/contextual, indexación incremental y proxy de grounding
OpenAI-compatible. Todas las funciones son aditivas (API pública
backward-compatible con 0.6.0).

### Added — F0 `minics.eval`
- Nuevo módulo público `minics.eval`: `EvalSuite(golden, retriever).run() ->
  EvalReport`, `GoldenQuery`/`GoldenSpan` (span por `unit`+`doc_id`, `unit_id`
  o offsets), métricas span Recall@k / Precision@k, % citas válidas, honesty
  (preguntas fuera de corpus), TTFB/total y tokens de contexto.
- `EvalReport.to_json()/from_dict()`, `stable_metrics()`/`stable_json()`
  (sin timings, deterministas), `snapshot_baseline(runs=2)` (delta=0),
  `save_baseline`/`load_baseline` y `check_regression(report, baseline,
  tolerance=0.0)`.

### Added — F1 multi-store
- `VectorStore` con backends `chroma` (default), `sqlite` (sin dependencias,
  coseno exacto), `qdrant` y `pgvector` (clientes opcionales); API común
  `upsert/query/delete/delete_document/reset/exists/get/count/all_ids/embeddings`.
- Config `vector_store` (`backend`, `collection`, `qdrant_url`,
  `qdrant_api_key` enmascarada, `pgvector_dsn`, `pgvector_table`);
  `AppContext.vectorstore_for(collection)`.
- `docs/migration-stores.md`: migración local→prod (re-index + verificación con
  baseline eval, mapeo de modelo de datos, rollback).

### Added — F2 chunking jerárquico + parent retrieval
- `split_hierarchical()`: documento → sección (h1..h4) → precepto/chunk;
  preceptos (`Artículo 68`, `Art. 68`, `§ 3`) como unidades de primera clase
  (`Chunk.unit`, `Chunk.level="precept"`) con offsets exactos en el markdown;
  `Hierarchy.units`/`parents`.
- Small-to-big: el indexer embebe hojas y persiste padres de sección
  (`doc-{id}-parent-{key}`); `RetrievedChunk` expone `unit`, `parent_id`,
  `parent_text`, `parent_heading`, `route`, `expanded_text`; `context_text()`
  usa el padre + ruta. Config `retrieval.parent_retrieval` (default `true`) y
  `embedding.hierarchical_chunking` (default `true`; `false` = chunking plano).
- `split_markdown()` (plano) conserva su firma y añade offsets.

### Added — F3 contextual chunking
- `minics.rag.contextual.contextualize_units(doc, llm)` (frase de identidad por
  unidad, fallback determinista sin LLM); `minics.llm.env_client`
  (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT`,
  `LLM_ACCOUNT_ID` → `X-Account-Id`, `LLM_EXTRA_HEADERS` JSON;
  `build_env_llm_client`, `complete_with_env_llm`).
- `DocumentIndexer.contextualize_document(ref, llm, batch_size)` batcheado e
  incremental por hash de fuente: misma colección, mismos ids, solo se
  re-embebe lo cambiado.

### Added — F4 indexación incremental
- `DocumentIndexer.incremental_index(contextual=False, llm=None,
  batch_size=None)`: hash de contenido por documento; documentos sin cambios
  saltados; solo nuevas/cambiadas se embeben (y contextualizan con
  `contextual=True`); borra vectores obsoletos; reutiliza la contextualización
  existente; vectores idénticos al rebuild batch.
- `VectorStore.all_ids()` / `embeddings(ids)`; `documents.delete()` limpia
  vectores, chunks y grafo; `minics reindex --incremental`.

### Added — F5 proxy de grounding (G1–G4)
- Bloque opcional `rag` en `POST /v1/chat/completions`
  (`collection`, `top_k=12`, `rerank`, `max_context=24000`,
  `grounding="strict"|"hybrid"`, `document_ids`).
- Respuesta OpenAI + `grounding`: `applied`, `mode`, `sources[]`
  (`id`, `title`, `unit`, `score`, `snippet`, `channels`, `grounded`),
  `context_tokens`, `reason`/`candidates` cuando no hay citas; en `hybrid` el
  contexto no citado se marca `grounded: false`.
- Prompt con bloques numerados `[n]` de texto íntegro de la unidad expandida +
  metadatos (documento, unidad, ruta, vigencia, score, canales); parseo de
  citas `[n]` → `grounding.sources[]` (sin citas → `applied: false`).
- LLM cloud OpenAI-compatible por env (`LLM_*`, cabeceras extra); auth Bearer
  propia del proxy (`PROXY_API_KEY`, `/health` abierta); streaming SSE con
  `grounding` en el primer chunk (`role: assistant`, delta vacío); fallbacks:
  LLM caído → 502, retrieval caído → prompt sin contexto + `applied: false`,
  `reason: "retrieval_failed"`.
- Docs `docs/proxy.md` §8 y ejemplo `examples/proxy_grounding.py` (curl + SDK).
- `HybridRetriever.retrieve(..., use_rerank=None, collection=None)` (aditivo).

### Docs
- `docs/rag.md`: chunking jerárquico, parent retrieval, contextual chunking,
  indexación incremental y backends; `JOURNAL.md` con evidencia medida por fase.

## [0.6.0] — 2026-12-16

Retrieval fusion contract + rerank diagnostics (backward-compatible additions).

### Added
- `HybridRetriever.retrieve(..., rerank_pool: int | None = None)`: override the
  configured reranker candidate pool (`retrieval.rerank.pool`) for a single query.
- Retrieval diagnostics now include ordered per-channel id lists:
  - `diagnostics["channels"] = {channel: [chunk_id, ...]}` (ranked, best-first)
  - `diagnostics["vector_ids"]` / `diagnostics["graph_ids"]`
  alongside the existing hit counts (`vector_hits`, `graph_hits`, `fused`).
- `diagnostics["rerank_reason"]`: why reranking was not applied
  (`"disabled"`, `"no_candidates"`, `"empty_response"`, `"invalid_pool"`, or the
  endpoint error message). Rerank failure keeps the fused ordering and
  `diagnostics["rerank"] == False`.

### Changed
- `fuse_hit_lists` is documented as the stable public fusion contract
  (weighted RRF, `k`, per-channel `weights`, id `key`); behaviour is unchanged.
  It is importable from `minics.rag` and `minics.rag.fusion`.
- Internal `HybridRetriever._rerank` now returns `(hits, applied, reason)`.

### Tests
- Degradation test asserting fused ordering is preserved and the reason is
  reported when the rerank endpoint is unreachable.
- Per-query `rerank_pool` override and per-channel ranked diagnostics tests.

## [0.5.1]
- Proxy API documentation for the docs site; release 0.5.1.

## [0.5.0]
- Pi-safe skills, optional rerank pipeline, OpenAI RAG proxy server.

## [0.4.0]
- `minics scan` bulk importer + bundled agent skillset installer.
