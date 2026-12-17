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

## [0.8.0] — 2026-12-17

Ciclo 0.8.0 (puntos 7, 8 y 9 de `MEJORAS_MINICS.md`): observabilidad OTel
embebida, semver público + test de compatibilidad contra 0.7.0 y cache semántica.
**Release aditiva**: nada de la API pública 0.7.0 (ni 0.6.0) cambia de firma ni
de comportamiento por defecto.

### Added — F0 observabilidad OTel embebida (§7)
- Nuevo módulo público `minics.otel` (stdlib-only; **off por defecto**: sin
  `OTEL_EXPORTER_OTLP_ENDPOINT` no se importa `opentelemetry` — 0 módulos OTel
  en `sys.modules` — y `span()` es un no-op de ~0.5 µs/span):
  - `attach_tracing()` / `detach_tracing()` / `tracing_enabled()` / `is_active()`
    / `force_flush()` / `span()` / `set_attributes()` / `current_span()` /
    `current_trace_id()` / `mark_error()`;
  - env: `OTEL_EXPORTER_OTLP_ENDPOINT` (+ `_TRACES_`), `OTEL_SERVICE_NAME`,
    `OTEL_EXPORTER_OTLP_PROTOCOL` (`grpc` default | `http/protobuf`),
    `OTEL_EXPORTER_OTLP_HEADERS`, `PHOENIX_OTEL_AUTH` (fallback del header
    `authorization`), `PHOENIX_PROJECT_NAME`/`PHOENIX_PROJECT` (atributo de
    recurso `openinference.project.name` para enrutar proyectos en Phoenix),
    `OTEL_EXPORTER_OTLP_TIMEOUT`, `OTEL_SDK_DISABLED`, `OTEL_TRACES_EXPORTER`;
  - exporters opcionales (gRPC o HTTP) con `BatchSpanProcessor`; si falta el
    paquete OTel, `attach_tracing()` avisa y devuelve `None`.
- Spans mapeados de los diagnostics existentes (0.6.0/0.7.0, sin duplicar
  contadores): `minics.retrieval.retrieve` → `minics.retrieval.channel.vector`,
  `minics.retrieval.channel.graph` (n_candidates, limit, allowed_documents,
  latency_ms, degraded, reason), `minics.retrieval.fusion` (channels, rrf_k,
  weights.*, input.*, output_candidates, latency_ms) y
  `minics.retrieval.rerank` (applied, reason de degradación, pool, top_k,
  input/output candidates, latency_ms); root con k, candidates, rrf_k, pesos,
  n_candidates por canal, n_fused, rerank applied/reason, latency_ms.
- Proxy: `minics.proxy.chat_completion` → `minics.proxy.retrieval` (envuelve el
  retrieval) + `minics.proxy.generation` (model, stream, status, error,
  latency_ms; streaming con ttfb_ms/chunks y span padre explícito); `attach`
  automático en `create_proxy_app()` cuando hay env; `minics.trace_id` añadido a
  la metadata solo si tracing está activo; errores marcan el span como ERROR y
  mantienen los 502/fallbacks existentes.
- `tools/verify_otel_phoenix.py` (gate verificable por la API de trazas de
  Phoenix `:6006`, `--json`) + test opcional en `tests/test_observability.py`
  (skip explícito sin Phoenix/auth). Docs: `docs/observability.md`.

### Added — F1 semver público + deprecaciones (§8)
- API pública declarada en docstrings + `__all__` de `minics.rag`, `minics.eval`
  y `minics.proxy`; `minics.proxy.__init__` re-exporta `create_proxy_app`,
  `run_proxy`, `ChatCompletionRequest`, `ChatMessage`, `MinicsOptions`,
  `RagOptions`, `ModelObject`, `ModelListResponse` (aditivo).
- `minics.deprecation`: `deprecated()` (funciones y clases), `warn_deprecated()`,
  `deprecation_message()`, `validate_deprecation_window()` — ventana mínima de
  **2 minors** antes de quitar (`since=0.8.0` → `removed_in >= 0.10.0`,
  `ValueError` si no), `DeprecationWarning` con alternativa y versión de
  remoción.
- Compatibilidad con el minor anterior: `tools/check_compat.py` (extrae `src/`
  del tag `v0.7.0`, introspecciona 16 módulos y compara módulos/símbolos/firmas/
  defaults/métodos/campos pydantic/constantes; `--write` congela,
  `--json` evidencia, `--frozen-only` sin git), snapshot congelado
  `tests/compat/surface_0_7_0.json`, y `tests/test_compat_0_7_0.py` (contratos de
  comportamiento 0.7.0: `fuse_hit_lists`, chunking, `VectorStore`,
  `HybridRetriever`, `contextualize_units`, `EvalSuite`, proxy legacy).
- CI: `.github/workflows/tests.yml` (pytest + `tools/check_compat.py`, Python
  3.12, `fetch-depth: 0`).
- Docs: `docs/public-api.md`; patrón de secciones de migración en este CHANGELOG.

### Added — F2 cache semántica (§9)
- Nuevo módulo público `minics.cache`: `SemanticCache` (stdlib) — clave
  SHA-256 de `(query normalizada, collection, top_k, grounding, index_version,
  extra)`, TTL configurable, LRU (`max_entries`), validación de versión de
  índice en cada `get`, `invalidate_version()`, `stats()`.
- Versión de índice: `AppContext.index_version()` (persistida en
  `app_state["index_version"]`) y `bump_index_version()`; se incrementa en cada
  mutación del índice (index/remove/contextualize/incremental de documentos y
  grafo, delete de documento).
- Config `cache: {enabled=false, ttl_seconds=300, max_entries=256}` (off por
  defecto; forma de respuesta 0.7.0 intacta sin cache). Env del proxy:
  `MINICS_CACHE_ENABLED`, `MINICS_CACHE_TTL`, `MINICS_CACHE_MAX_ENTRIES`.
- Proxy `rag`: hit → respuesta cacheada con metadata de grounding original +
  `grounding.cached: true`, `minics.cached: true`, `minics.latency_ms` medido,
  `minics.cache = {hit, key, ttl_remaining_seconds}`; streaming cacheado
  reenvía el `grounding` en el primer chunk (`role: assistant`, delta vacío) y
  el contenido en un chunk delta; miss de streaming guarda la entrada al
  terminar; `/health` expone `cache`; spans con `cache.enabled`/`cache.hit`.
- Docs: `docs/proxy.md` §9, `docs/configuration.md` (`cache`, `vector_store`,
  variables de entorno).

### Changed
- Nada cambia en el comportamiento por defecto de 0.7.0: tracing off, cache off,
  mismas firmas y defaults. Únicas diferencias observables al activar las
  nuevas opciones: campos `minics.trace_id`, `grounding.cached` /
  `minics.cached` / `minics.cache` y `cache` en `/health`.

### Deprecated
- Ninguno en 0.8.0 (se estrena el mecanismo; cualquier deprecación futura
  avisará ≥2 minors antes de la retirada).

### Migration guide (0.7.0 → 0.8.0)
- **No se requiere ningún cambio de código**: todas las adiciones son
  opcionales y las firmas/valores por defecto de 0.7.0 se mantienen
  (`tools/check_compat.py`: 16 módulos comparados, 0 breaking; suite de
  comportamiento 0.7.0 verde; compatibilidad 0.6.0 preservada).
- Para activar tracing: exportar `OTEL_EXPORTER_OTLP_ENDPOINT` (y
  `OTEL_SERVICE_NAME` / `PHOENIX_OTEL_AUTH` en el lab) y llamar
  `minics.otel.attach_tracing()` (el proxy lo hace solo).
- Para activar la cache: `cache.enabled=true` en config o
  `MINICS_CACHE_ENABLED=1`; `MINICS_CACHE_TTL` / `MINICS_CACHE_MAX_ENTRIES`
  ajustan TTL y tamaño.
- Import recomendado del proxy: `from minics.proxy import create_proxy_app,
  run_proxy` (los imports históricos `minics.proxy.app` siguen funcionando).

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
