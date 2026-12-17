# JOURNAL — Ciclo de mejoras MiniCS (base 0.6.0 → 0.7.0)

Contrato del ciclo: `DESIGN.md` + `BUILD_PLAN.md`. Plan de referencia:
`MEJORAS_MINICS.md` (solo se añade sección de evidencia al cerrar).
Todas las métricas anotadas aquí son **medidas** en este entorno (venv `.venv`,
suite `env -u PYTHONPATH .venv/bin/python -m pytest -q`).

Baseline del ciclo: 63 tests verdes (commit `812d6a9`).

---

## F0 — `minics.eval` (MEJORAS §1)

**Gate:** suite corre contra stores fake de los tests propios; métricas
reproducibles (2 runs delta=0).

**Tests rojos primero:** `tests/test_eval.py` (7 tests) escritos antes del
módulo `src/minics/eval/`.

**Implementación:** `src/minics/eval/{golden,report,suite}.py`:
- `GoldenSpan` (unit+doc_id / unit_id / offsets), `GoldenQuery` (incl.
  `out_of_corpus`), `EvalSuite(golden, retriever, k=5).run() -> EvalReport`.
- Métricas: span Recall@k / Precision@k, % citas válidas, honesty
  (preguntas fuera de corpus), latencia TTFB/total (generador = TTFB real por
  primer hit), tokens de contexto (`estimate_tokens`).
- `EvalReport.to_json()/from_dict()`; `stable_metrics()`/`stable_json()`
  excluyen timings para comparación determinista.
- `snapshot_baseline(path, runs=2)` + `save_baseline`/`load_baseline` +
  `check_regression(report, baseline, tolerance=0.0)` → `GateResult`.

**Evidencia medida:**
- Suite fake (3 queries: 2 con span dorado + 1 fuera de corpus), `k=2`,
  2 runs: **delta = 0.0**; `recall_at_k=1.0`, `precision_at_k=0.5`,
  `valid_citation_rate=1.0`, `honesty_rate=1.0`, `context_tokens_mean=5.33`.
- Gate de regresión: run idéntico pasa; retriever degradado (pierde
  `art. 68`) falla con `regressions=['recall_at_k']`.
- Suite completa: **70 tests verdes** (63 baseline + 7 nuevos).

---

## F1 — Multi-store unificado (MEJORAS §5)

**Gate:** property tests verdes (mismo corpus ⇒ mismo top-k en los backends
disponibles); docs de migración local→prod.

**Tests rojos primero:** `tests/test_stores.py` (14 tests) escrito antes de la
implementación; rojo verificado: 12 fallos + 2 skips explícitos
(`qdrant_client` / `psycopg` no instalados).

**Implementación:**
- `src/minics/rag/stores/`: `base.py` (contrato `VectorBackend`), `helpers.py`
  (cosine, filtros `where` estilo Chroma `$in`/`$ne`/`$nin`, sanitizado de
  metadata), `chroma.py` (código Chroma extraído, default), `sqlite.py`
  (backend sin dependencias, coseno exacto brute-force, persistente),
  `qdrant.py` (+ `where_to_qdrant_filter`), `pgvector.py` (+ `table_ddl`,
  `sql_where`), `__init__.py` (`create_vector_store`, `available_backends`).
- `rag/vectorstore.py`: `VectorStore` pasa a fachada con `backend=` (default
  `chroma`, firma histórica intacta); `VectorStoreError` sigue exportado.
- Config: sección `vector_store` (`backend`, `collection`, `qdrant_url`,
  `qdrant_api_key` enmascarada, `pgvector_dsn`, `pgvector_table`);
  `AppContext.vectorstore` construye el backend configurado.
- Docs: `docs/migration-stores.md` (tabla de backends, config, migración
  local→prod por re-index + verificación con baseline eval, mapeo de modelo de
  datos, rollback).

**Evidencia medida:**
- Property "mismo corpus ⇒ mismo top-k (y scores ±1e-6)" verde en 4 backends
  parametrizados: `sqlite`, `chroma`, `fake-qdrant`, `fake-pgvector` (fakes con
  el mismo contrato); top-k idéntico al oráculo SQLite
  (`doc-a` primero; orden exacto `['doc-a','doc-j','doc-b']`).
- Property del pipeline completo chunk→embed→retrieve (markdown real indexado,
  `top_k=3`, `use_graph=False`): top-k idéntico en `sqlite` vs `chroma`.
- Tests reales Qdrant/pgvector **skip explícito con motivo** medido:
  `qdrant: qdrant_client no está instalado en el entorno de test`,
  `pgvector: psycopg no está instalado en el entorno de test` (se ejecutan si
  hay `QDRANT_URL`/`PGVECTOR_DSN` + librería).
- Suite completa: **82 passed, 2 skipped** en 8.46 s.

---

## F2 — Chunking jerárquico + parent retrieval (MEJORAS §2)

**Gate:** eval (F0) — Recall@5 a nivel de precepto ≥ chunking plano + 20 pts.

**Tests rojos primero:** `tests/test_hierarchical.py` (5 tests) → rojo
(`ImportError: split_hierarchical`, recall hier 0.000 vs flat 0.091 en la
primera medición con spans sin recortar).

**Implementación:**
- `rag/chunking.py`: `Chunk` extendido (retrocompatible: `unit`, `level`,
  `parent_key`, `key`, `start`, `end`); `split_hierarchical()` construye
  documento → sección (h1..h4) → precepto/chunk; preceptos detectados como
  heading (`### Artículo 68…`) o línea plana (`Artículo 2. …`, `Art.`, `§`);
  offsets exactos (`markdown[start:end] == text`); `Hierarchy.units` +
  `Hierarchy.parents` (`parent_for(unit)`); `split_markdown()` (plano) conserva
  firma y añade offsets en metadata; `precept_label()`.
- `rag/indexer.py`: usa `split_hierarchical` cuando
  `embedding.hierarchical_chunking=True` (default; flag permite modo plano);
  hojas embebidas en el vector store; padres de sección persistidos en
  `document_chunks` con `vector_id=doc-{id}-parent-{key}` e `idx` offset
  `100000+` (no colisionan ni cuentan como chunks embebidos); metadata de hoja
  con `unit`, `level`, offsets y `parent_vector_id`.
- `rag/retriever.py`: `RetrievedChunk` con `unit`, `level`, offsets, `parent_id`,
  `parent_text`, `parent_heading`, `route`, `expanded_text`; small-to-big:
  recupera la hoja y expande al padre de sección con su ruta;
  `retrieval.parent_retrieval` (default True) desactiva la expansión;
  `context_text()` usa el texto del padre + ruta.
- Config: `embedding.hierarchical_chunking` y `retrieval.parent_retrieval`.

**Evidencia medida (mini-corpus legal, `bow_embed` determinista dim 64,
`chunk_size=1000`, SQLite store, `top_k=5`, 4 queries doradas):**
- Corpus: 1 documento de 9 745 chars; **52 preceptos** jerárquicos vs
  **12 chunks planos**; spans dorados por offsets (mismo criterio de matching
  para ambos: contención de offsets en el hit, justo para chunking plano).
- **Recall@5 plano = 0.0000 · Recall@5 jerárquico = 1.0000 → +100.0 puntos**
  (gate ≥ +20 pts).
- Parent retrieval verificado: top-1 `unit="art. 68"`, `parent_text` contiene el
  artículo 69 de la misma sección, `route` contiene "Título II";
  `parent_retrieval=False` → `parent_text == ""`.
- Suite completa: **87 passed, 2 skipped** en 6.47 s.

---

## F3 — Contextual chunking (MEJORAS §3)

**Gate:** eval — fallo top-20 (% queries sin span dorado) mejorado vs F2
(meta −40% relativo; medida real abajo).

**Tests rojos primero:** `tests/test_contextual.py` (6 tests) → rojo
(6 fallos: `ModuleNotFoundError env_client`, `contextualize_units` inexistente,
`contextualize_document` inexistente).

**Implementación:**
- `llm/env_client.py`: settings por env `LLM_BASE_URL`, `LLM_API_KEY`,
  `LLM_MODEL`, `LLM_TIMEOUT`, `LLM_EXTRA_HEADERS` (JSON) y `LLM_ACCOUNT_ID`
  (→ cabecera `X-Account-Id`); `build_env_llm_client()` (SDK `openai` con
  `default_headers`), `complete_with_env_llm()`, `has_env_llm()`. Secrets solo
  por env; sin `LLM_BASE_URL` → `LLMError` accionable.
- `rag/contextual.py`: `contextualize_units(doc, llm)` → frase de identidad por
  unidad (prompt con `<documento>/<ruta>/<unidad>/<texto>`; admite callable,
  `.complete()` o cliente OpenAI) + `fallback_identity()` determinista si no hay
  LLM o falla; `ContextualizedUnit(chunk_id, identity, contextual_text, …)`.
- `rag/indexer.py`: `DocumentIndexer.contextualize_document(ref, llm=None,
  batch_size=None, force=False)` — incremental por hash de fuente
  (`sha1(título|ruta|unidad|texto)`): reutiliza unidades sin cambios sin llamar
  al LLM ni embeber; re-embebe SOLO lo cambiado en lotes (`embedding.batch_size`
  o `batch_size`), upsert en la MISMA colección, mismos ids, sin borrar ni
  re-indexar el documento; persiste `contextual_prefix`, `contextual_text`,
  `contextual_source_hash` en `document_chunks.metadata`. Evento
  `document.contextualized`.

**Evidencia medida:**
- Incremental/batching (3 unidades, `batch_size=2`): 1ª pasada `embedded=3`,
  `reused=0`, `batches=2` (lotes [2,1]), `store.count()` y conjunto de ids
  sin cambios; 2ª pasada `embedded=0`, `reused=3`, 0 llamadas a embed; tras
  editar 1 unidad: `embedded=1`, `reused=2`, 1 lote de 1 texto.
- Mock LLM capturado: prompts con `<documento>Ley 58/2003</documento>`, unidad
  `art. 68` y texto del precepto; fallback verificado con `LLMError`.
- Env client: headers `X-Account-Id: acc-42` y `X-Custom: yes` presentes en
  `client._custom_headers`; `LLM_BASE_URL` ausente → `LLMError`.
- **Gate top-20 (corpus legal: 6 leyes × 4 secciones × 5 artículos = 120
  preceptos, 24 queries doradas por offsets, `bow_embed` dim 64, SQLite,
  `k=20`):**
  - F2 jerárquico sin contextualizar: **failure@20 = 0.2917** (7/24 queries
    sin span dorado en top-20).
  - F3 contextualizado (mock LLM, `batch_size=16`): **failure@20 = 0.0000**
    (0/24).
  - Mejora relativa: **−100%** (meta −40% relativo alcanzada).
- Suite completa: **93 passed, 2 skipped** en 6.43 s.

---

## F4 — Indexación incremental (MEJORAS §4)

**Gate:** índice incremental (subconjunto 1K docs de test) produce vectores
idénticos al batch; tiempo O(delta) medido.

**Tests rojos primero:** `tests/test_incremental.py` (3 tests) → rojo
(`DocumentIndexer` sin `incremental_index`, store sin `all_ids`/`embeddings`).

**Implementación:**
- `rag/stores/*` + `VectorStore`: API extendida `all_ids()` y `embeddings(ids)`
  en los 4 backends (necesaria para verificar paridad de vectores; aditiva,
  backward-compatible).
- `rag/indexer.py`: `DocumentIndexer.incremental_index(contextual=False,
  llm=None, batch_size=None, force=False)`:
  - hash de contenido por documento `sha256(chunk_size|chunk_overlap|
    hierarchical_chunking|markdown)` en `documents.metadata["index_hash"]`;
  - documento sin cambios → se salta por completo (0 chunking, 0 embeddings);
  - documento cambiado → reutiliza unidades con mismo texto/unidad y vector
    presente (conserva su vector y su contextualización F3 si el hash de fuente
    `sha1(título|ruta|unidad|texto)` coincide); embebe SOLO nuevas/cambiadas en
    lotes; borra del store los ids obsoletos (`deleted_units`); reescribe filas
    SQLite (hojas + padres) en una transacción; actualiza `index_hash`.
- `services/documents.py`: `delete()` limpia vectores + chunks + grafo del
  documento (sin vectores huérfanos).
- `cli.py`: `minics reindex --incremental`.
- `docs/rag.md`: secciones de chunking jerárquico/parent retrieval, contextual
  chunking e indexación incremental.

**Evidencia medida:**
- Delta pequeño (6 docs, 2 unidades/doc): 1ª pasada `embedded=12`; 2ª pasada
  0 embeddings / 12 reutilizadas; tras editar 1 doc (2→1 unidades), añadir 1 y
  borrar 1: `changed_docs=2`, `embedded_units=3` (1 nueva + 2 del doc nuevo),
  `deleted_units=1`, `reused_units=8`, 3 textos embebidos; vectores por unidad
  (clave título+chunk_index+offset, `round 9`) idénticos a rebuild batch completo.
- Contextual incremental: `contextual=True` → 3/3 embebidas; 2ª pasada 0
  embebidas / 0 textos; editar 1 doc → 1 embebida; documentos contextualizados
  de unidades intactas conservados en el store.
- **Gate 1K docs** (1000 docs × 1 precepto, `bow_embed` dim 32, store SQLite,
  medición `time.perf_counter`):
  - Batch rebuild: **5 694.6 ms** (1000 unidades, 1000 llamadas embed).
  - Incremental 1ª pasada (todo nuevo): **1 639.0 ms** (mismos 1000 vectores,
    idénticos al batch).
  - Incremental delta (5 docs editados + 5 añadidos + 5 borrados):
    **64.6 ms**, **10 unidades embebidas / 1000** (1.0 % del batch), 10 textos
    embed; vectores finales por unidad idénticos al rebuild batch del corpus final
    (1000 unidades, comparación exacta por clave título+índice+offset); delta
    88× más rápido que el batch en esta medición.
- Suite completa: **96 passed, 2 skipped** en 15.75 s.

---

## F5 — Proxy de grounding OpenAI-compatible (MEJORAS §6, fases G1–G4)

**Gates:** (1) respuesta con ≥1 fuente contra LLM cloud configurado;
(2) pregunta fuera de corpus → honesty sin fuentes inventadas; (3) cliente SDK
OpenAI estándar funciona sin cambios de código; (4) TTFB <2 s y total <20 s en
consulta simple (medido).

**Tests rojos primero:** `tests/test_proxy_grounding.py` (11 tests) → rojo
(`ModuleNotFoundError minics.proxy.grounding`).

**Implementación:**
- `proxy/grounding.py`: `build_context_blocks()` (bloques numerados `[n]` con
  **texto íntegro** de la unidad expandida al padre + metadatos de acción:
  documento, unidad, ruta, vigencia, score, canales; presupuesto
  `max_context`), `strict_system_prompt()` / `hybrid_system_prompt()`
  (citar `[n]`, honesty exacta `no hay información en el sistema` + candidatos
  en strict; separar contexto/conocimiento en hybrid), `parse_citations()`
  (`[n]` → fuentes deduplicadas, ignora fuera de rango), `source_from_candidate`,
  `candidate_from_chunk`.
- `proxy/schemas.py`: `RagOptions` (`collection`, `top_k=12`, `rerank=None`,
  `max_context=24000`, `grounding="strict"|"hybrid"`, `document_ids`) +
  `ChatCompletionRequest.rag`; extras tolerados.
- `proxy/app.py`: ruta `rag` en `POST /v1/chat/completions` (contrato OpenAI +
  `grounding` en la respuesta; legacy `minics` intacto), cliente cloud por env
  (`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`/`LLM_ACCOUNT_ID`/`LLM_EXTRA_HEADERS`
  vía `minics.llm.env_client`, con fallback al config del studio), auth Bearer
  propia del proxy (`PROXY_API_KEY`/`MINICS_PROXY_API_KEY`, 401 OpenAI-style;
  `/health` abierta), streaming SSE con `grounding` en el **primer chunk**
  (`role: assistant`, delta vacío), fallbacks: LLM caído → 502 (nunca inventa),
  retrieval caído → prompt sin contexto + `grounding.applied=false`,
  `reason="retrieval_failed"`; `hybrid` añade contexto no citado con
  `grounded: false`; sin citas → `applied: false` + `candidates`.
- `services/context.py`: `vectorstore_for(collection)` (el `collection` del
  bloque `rag` direcciona la colección lógica).
- `rag/retriever.py`: `retrieve(..., use_rerank=None, collection=None)`
  (extensión retrocompatible; `rerank=false` por request → `disabled_by_request`).
- Docs: `docs/proxy.md` §8 (contrato `rag`, tabla de opciones, env cloud, auth,
  modos, prompt, respuesta, streaming, fallbacks, curl + SDK, troubleshooting);
  `examples/proxy_grounding.py` (SDK OpenAI + equivalente curl).

**Evidencia medida:**
- Gate (1) — **sin credenciales cloud en el entorno** (`LLM_BASE_URL`,
  `LLM_API_KEY`, `OPENAI_API_KEY` no definidas; `env | grep -E '^(LLM_|OPENAI_|PROXY_)'`
  vacío). Verificado end-to-end contra un **upstream OpenAI-compatible HTTP
  local** usando el camino real de env client: el upstream recibió
  `Authorization: Bearer sk-cloud-secret`, `X-Account-Id: acc-42` y
  `model: cloud-model`; la respuesta del proxy trajo `grounding.applied=true` y
  `grounding.sources` con ≥1 fuente (`unit="art. 68"`, `grounded=true`).
  Verificación cloud real documentada con curl en `docs/proxy.md` §8.8 (pendiente
  de ejecutar con credenciales reales).
- Gate (2) — pregunta fuera de corpus ("yen digital en Marte"): respuesta con
  `no hay información en el sistema`, `grounding.applied=false`,
  `grounding.sources=[]` (0 fuentes inventadas), `reason="no_citations"` y
  `candidates` listados.
- Gate (3) — `openai.OpenAI` estándar contra proxy uvicorn real (hilo, puerto
  efímero): llamada plana sin `rag` (legacy grounding: `minics.grounded=true`,
  `grounding.sources` presentes), llamada con `extra_body={"rag": {...}}`
  (`applied=true`, `sources[0].unit="art. 68"`) y streaming (grounding en el
  primer chunk `role=assistant`, texto ensamblado completo).
- Gate (4) — latencias medidas (`time.perf_counter`, consulta simple, upstream
  mock local): no-streaming total **59.7 ms**; `rag` no-streaming **4.2 ms**;
  streaming **TTFB 3.8 ms**, total **4.5 ms** → TTFB < 2 s y total < 20 s.
- Otros verificados: 401 sin Bearer/erróneo (`code=invalid_api_key`), LLM caído
  (upstream 503) → **502** sin respuesta inventada, retrieval caído →
  200 con prompt sin "Contexto:" y `reason="retrieval_failed"`, `hybrid` con
  fuentes citadas `grounded=true` y no citadas `grounded=false`.
- Suite completa: **107 passed, 2 skipped** en 22.00 s.

---

## Cierre del ciclo (0.6.0 → 0.7.0)

- Fases cerradas: **F0, F1, F2, F3, F4, F5** (orden `BUILD_PLAN.md`, TDD).
- Suite final: **107 passed, 2 skipped** en 22.00 s
  (`env -u PYTHONPATH .venv/bin/python -m pytest -q`). Skips explícitos:
  backend real `qdrant` (`qdrant_client` no instalado) y `pgvector` (`psycopg`
  no instalado); corren si hay `QDRANT_URL` / `PGVECTOR_DSN` + librería.
- `CHANGELOG.md` 0.7.0; versión 0.7.0 en `pyproject.toml` y `__init__.py`
  (metadatos editables del venv actualizados con `uv pip install -e . --no-deps
  --offline`; **`uv.lock` no tocado**, `dist/` y `build/` intactos).
- `MEJORAS_MINICS.md`: añadida al final la sección «Evidencia de
  implementación» (plan original sin editar).
- Docs actualizadas: `docs/proxy.md` §8 (contrato `rag`, grounding, auth, env,
  streaming, fallbacks, ejemplos), `docs/rag.md` (jerárquico, contextual,
  incremental, backends), `docs/migration-stores.md`, `examples/proxy_grounding.py`.
- Límite conocido y anotado: el gate (1) de F5 contra un LLM cloud real no se
  pudo ejecutar (sin `LLM_BASE_URL`/`LLM_API_KEY` en el entorno); verificado el
  camino completo con upstream OpenAI-compatible local y documentado el curl de
  verificación. Latencias del gate (4) medidas contra ese upstream local.

### 2026-12-17 — Post-ciclo 0.7.0: fix proxy model alias + gate F5(1) verificado contra LLM cloud real

- **Bug (hallado al verificar el gate F5(1) contra NAN)**: `_rag_client` priorizaba
  `request.model` (alias del cliente, p. ej. `"minics"`) sobre el modelo cloud
  configurado → upstream recibía el alias y NAN devolvía 403 "no access to the
  requested model". Fix: el modelo cloud configurado (env `LLM_MODEL` o
  `config.llm.model`) siempre gana; el alias solo es último recurso. Test de
  regresión: `test_client_model_alias_never_reaches_upstream`.
- **Gate F5(1) CERRADO contra cloud real** (NAN `deepseek-v4-flash`, embeddings
  bge-m3 reales :7002, corpus 2 docs, modo strict): `grounding.applied=true`,
  3 fuentes (LGT art. 26), respuesta citando [1][2][3] solo con el contexto,
  total 2.9 s. Suite: 108 passed, 2 skipped.

---

# Ciclo 0.8.0 — observabilidad OTel, semver público + compat 0.7.0, cache semántica

Base: release 0.7.0 (+ fix post-ciclo `6334014`). Baseline de tests: **108 passed,
2 skipped**. Contrato del ciclo: `DESIGN.md` (sección «Ciclo siguiente: 0.8.0»)
+ `BUILD_PLAN.md` (ciclo 0.8.0). Reglas: solo adiciones (backward-compat
estricto con 0.7.0), core sin dependencias nuevas obligatorias, suite verde por
fase, Gitea por fase / GitHub solo en F3.

## F0 — Observabilidad embebida (MEJORAS §7)

**Gate:** una query completa (retrieval 2+ canales + fusión + rerank) muestra la
jerarquía completa de spans en Phoenix — verificado vía API de trazas de
Phoenix (`:6006`), no navegador. Test unitario con exporter in-mem (sin
Phoenix).

**Tests rojos primero:** `tests/test_observability.py` (9 tests) → rojo
(`ModuleNotFoundError: minics.otel`, spans ausentes en retrieval/proxy, script
de gate inexistente).

**Implementación:**
- `src/minics/otel/__init__.py` (stdlib-only; **sin imports OTel a nivel de
  módulo**):
  - env: `tracing_enabled()`, `otel_endpoint()`, `otel_service_name()`,
    `otel_headers()` (`OTEL_EXPORTER_OTLP_HEADERS`,
    `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, fallback lab `PHOENIX_OTEL_AUTH` →
    header `authorization`), `otel_protocol()` (`grpc` default / `http`),
    `otel_project_name()` (`PHOENIX_PROJECT_NAME`/`PHOENIX_PROJECT` → servicio),
    kill switches `OTEL_SDK_DISABLED`, `OTEL_TRACES_EXPORTER=none`.
  - `attach_tracing(service_name, endpoint, headers, exporter,
    tracer_provider, processor, env)`: sin endpoint ni exporter/provider →
    `None` **sin importar** `opentelemetry`; con env → exporter OTLP gRPC o
    HTTP (`/v1/traces`) con `BatchSpanProcessor`; idempotente por firma
    (protocolo, servicio, proyecto, endpoint, headers); recurso con
    `service.name` + `openinference.project.name` (enrutado de proyectos
    Phoenix 22); `detach_tracing()`, `force_flush()`.
  - `span(name, attributes, parent=…)` context manager no-op si está off
    (atributos escalares normalizados, excepciones registradas, status por
    defecto), `set_attributes()`, `current_span()`, `current_trace_id()`,
    `mark_error()` (status ERROR + `error=true` + `error.message`).
- `rag/retriever.py`: spans `minics.retrieval.retrieve` →
  `channel.vector` / `channel.graph` → `fusion` → `rerank`; attributes
  mapeados de `result.diagnostics` y config (`retrieval.k`, `candidates`,
  `rrf_k`, `weights.vector/graph`, `n_candidates.vector/graph`, `n_fused`,
  `rerank.applied`, `rerank.reason`, `latency_ms`); canales con
  `n_candidates`, `limit`, `allowed_documents`, `latency_ms`, `degraded`,
  `reason`; rerank con `applied`, `reason`, `pool`, `pool_configured`, `top_k`,
  `input_candidates`, `output_candidates`, `latency_ms`; fusión con `channels`,
  `rrf_k`, `weights.*`, `input.*`, `output_candidates`, `latency_ms`.
- `proxy/app.py`: `create_proxy_app()` llama `attach_tracing()` (no-op si off;
  el proxy adjunta automáticamente con env). Spans
  `minics.proxy.chat_completion` → `minics.proxy.retrieval` (envuelve retrieval;
  diagnostics espejados) + `minics.proxy.generation` (no-streaming, streaming
  con `parent=` explícito, TTFB/chunks; error marca status ERROR y mantiene
  502); `minics.trace_id` añadido a `minics` solo si tracing activo. Camino
  legacy `minics` instrumentado igual (contrato `"minics"`).
- `tools/verify_otel_phoenix.py`: gate Phoenix self-contained (embeddings BOW
  deterministas, store SQLite, mock rerank + mock LLM locales, proxy rag query,
  flush OTLP, lectura de `GET /v1/projects/<project>/spans` con auth, asserts de
  jerarquía y attributes); `--json` emite evidencia. Test opcional en
  `tests/test_observability.py` (corre si hay Phoenix + auth; skip explícito en
  CI).
- `docs/observability.md` + página en `tools/build_docs.py`.

**Evidencia medida:**
- Off por defecto (subproceso con env `OTEL_*`/`PHOENIX_*` limpio): **0**
  módulos `opentelemetry*` importados por `minics`, `minics.rag`, `minics.eval`,
  `minics.otel`; `minics.proxy.app` añade **0** módulos OTel (FastAPI reciente
  importa OTel por su cuenta; código MiniCS no); `attach_tracing()` → `None`;
  overhead de `span()` no-op: **0.498 µs/span** (50 000 iteraciones).
- Unit in-memory exporter: jerarquía padre-hijo verificada
  (`retrieve`→`channel.vector`, `channel.graph`, `fusion`, `rerank`;
  proxy→`retrieval`→`retrieve`→… y `generation`), attributes mapeados de
  `diagnostics`, degradación de rerank (`rerank.reason` con error del endpoint)
  y de vector (canal `degraded=true` con grafo respondiendo), generación
  streaming/error.
- **Gate Phoenix (:6006 API de trazas): PASSED** — proyecto
  `minics-gate-1797480949-1708578`, traza
  `951760e6ac30f769a749ba1b1d56b35a`, **11 spans**, round-trip export→API
  **1 291.4 ms**. Jerarquía observada vía API:
  `POST /v1/chat/completions` → `fastapi.endpoint` →
  `minics.proxy.chat_completion` → {`minics.proxy.retrieval` →
  `minics.retrieval.retrieve` → (`channel.vector`, `channel.graph`, `fusion`,
  `rerank`), `minics.proxy.generation`}. Attributes observados:
  `retrieval.k=4`, `retrieval.rerank.applied=true`, `retrieval.n_fused=3`,
  `retrieval.latency_ms=23.248`, `channel.vector.n_candidates=3`,
  `channel.graph.n_candidates=2`, `fusion.channels="vector,graph"`,
  `fusion.rrf_k=60`, `fusion.weights.vector=1.0`, `fusion.weights.graph=1.0`,
  `fusion.output_candidates=3`, `rerank.applied=true`, `rerank.pool=8`,
  `grounding.applied=true`, `grounding.sources_count=1`,
  `grounding.context_tokens=292`, `generation.status="ok"`,
  `proxy.latency_ms=190.226`.
- Nota de entorno: el OTLP gRPC :4317 de este Phoenix responde
  `UNAUTHENTICATED` con el header disponible; el OTLP/HTTP de Phoenix en
  `:6006/v1/traces` autentica con `PHOENIX_OTEL_AUTH` y enruta proyecto por
  `openinference.project.name`. El módulo soporta ambos protocolos
  (`OTEL_EXPORTER_OTLP_PROTOCOL`), documentado en `docs/observability.md`.
  Para el gate se instaló en el venv el exporter opcional
  `opentelemetry-exporter-otlp-proto-http` (dependencia **opcional**, no añadida
  al core ni a `pyproject.toml`; `uv.lock` intacto).
- Suite completa: **117 passed, 2 skipped** en 28.84 s.

---

## F1 — Semver público + deprecaciones + compatibilidad 0.7.0 (MEJORAS §8)

**Gate:** suite de compatibilidad verde contra el minor anterior; docs de la API
pública commit. CI pytest integrado en workflow.

**Tests rojos primero:** `tests/test_public_api.py` (9 tests) y
`tests/test_compat_0_7_0.py` (7 tests) → rojo (8 fallos:
`minics.proxy` sin re-exports, `minics.deprecation` inexistente, snapshot
`tests/compat/surface_0_7_0.json` inexistente, `tools/check_compat.py`
inexistente, workflow CI inexistente).

**Implementación:**
- `src/minics/deprecation.py`: `deprecated(...)` (funciones y clases, mantiene
  identidad/isinstance y `functools.wraps`), `warn_deprecated()`,
  `deprecation_message()`, `validate_deprecation_window()` — regla dura **≥2
  minors** de aviso antes de quitar (`since=0.8.0` → `removed_in >= 0.10.0`;
  ventana inválida lanza `ValueError` en la decoración); `DeprecationWarning`
  con nombre, `since`, `removed_in`, `Use <alternative> instead`, motivo;
  `stacklevel` apuntando al llamador (verificado en test).
- API pública declarada: docstrings + `__all__` en `minics.rag`, `minics.eval`
  (contrato público explícito) y `minics.otel`; `minics.proxy/__init__.py`
  re-exporta `create_proxy_app`, `run_proxy`, `ChatCompletionRequest`,
  `ChatMessage`, `MinicsOptions`, `RagOptions`, `ModelObject`,
  `ModelListResponse` (aditivo).
- `tools/check_compat.py`: extrae `src/` del tag git `v0.7.0` a un directorio
  temporal, introspecciona la superficie (16 módulos: `__all__`, símbolos,
  tipo, firmas con tipos de parámetro/defaults, métodos públicos de clases,
  campos pydantic, constantes) en subproceso aislado con
  `PYTHONPATH=<tmp>/src` (mismo intérprete, sin venv nuevo), y la compara con el
  árbol actual; fallback a snapshot congelado si no hay tag (clones shallow);
  `--write` genera `tests/compat/surface_0_7_0.json` desde `v0.7.0`; `--json`
  emite evidencia. Reglas: módulos/símbolos/métodos/campos existentes intactos,
  mismos kinds y defaults; parámetros nuevos deben ser opcionales; constantes
  mismo tipo/valor; adiciones reportadas (permitidas).
- `tests/compat/surface_0_7_0.json`: snapshot congelado de la superficie real de
  0.7.0 (tag `v0.7.0`, 16 módulos).
- `tests/test_compat_0_7_0.py`: contratos de comportamiento de 0.7.0 —
  `fuse_hit_lists` (RRF, pesos, ranks, sources), chunking
  (`split_markdown`/`split_hierarchical`/`split_text`), `VectorStore`
  (sqlite: upsert/query/exists/all_ids/embeddings/delete/reset/errores),
  `HybridRetriever` (`top_k`/`use_rag`/`use_graph`/`document_ids` + claves de
  `diagnostics`), `contextualize_units`, `EvalSuite`/`EvalReport`
  (`recall@k`, citas válidas, JSON round-trip, `compare_reports`,
  `check_regression`), y proxy legacy (`minics` block, `References:` en prompt,
  streaming con `minics` en el primer chunk).
- CI: `.github/workflows/tests.yml` (push/PR, Python 3.12, `pip install -e
  ".[dev]"`, `pytest -q`, `python tools/check_compat.py`, `fetch-depth: 0` para
  tags).
- Docs: `docs/public-api.md` (superficie pública declarada por módulo, política
  semver, deprecaciones ≥2 minors, uso de `check_compat`, patrón de secciones de
  migración) + página en `tools/build_docs.py`; `CHANGELOG.md` con bloque
  «Release entry pattern (semver + migration guides)».

**Evidencia medida:**
- `python tools/check_compat.py` → **OK**: `source=tag v0.7.0`,
  **16 módulos** comparados, **0 breaking**, **8 adiciones** (solo re-exports de
  `minics.proxy.__init__`), `frozen_surface_match=True`,
  `frozen_matches_tag=True`.
- Compatibilidad con 0.6.0/0.7.0: ningún símbolo/firma/default existente
  cambió; suite de comportamiento 0.7.0 (7 tests) verde.
- Mecanismo de deprecación: ventana ≥2 minors aplicada (`0.8.0→0.10.0` OK,
  `0.8.0→0.9.0` y `0.8.0→0.8.1` → `ValueError`); warning con mensaje de
  migración y `stacklevel` al llamador.
- Suite completa: **133 passed, 2 skipped** en 29.00 s.

---

## F2 — Cache semántica (MEJORAS §9)

**Gate:** segunda query idéntica < 50 ms (medido); test de frescura: índice con
una unidad nueva → no se sirve el contexto del índice anterior.

**Tests rojos primero:** `tests/test_cache.py` (14 tests) → rojo (10 fallos:
`minics.cache` inexistente, `AppContext` sin versión de índice, config sin
`cache`, integración proxy ausente).

**Implementación:**
- `src/minics/cache.py` (stdlib: `hashlib`, `json`, `threading`, `OrderedDict`,
  `time.monotonic`): `SemanticCache(ttl_seconds, max_entries, clock,
  index_version)` con `make_key(query, collection, top_k, grounding,
  index_version, extra)` = **SHA-256 de
  `(query normalizada, collection, top_k, grounding, index_version, extra)`**;
  `get/set` con TTL, LRU (`move_to_end`, expulsión al superar `max_entries`),
  verificación de `index_version` en cada `get` (entrada de índice viejo se
  descarta → miss), `invalidate_version()`, `ttl_remaining()`, `clear()`,
  `stats()` (hits/misses/stores/evictions/expired/invalidated/entries).
- Versión de índice: `AppContext.index_version()` (persistida en
  `app_state["index_version"]`) y `AppContext.bump_index_version()`;
  incrementada en cada mutación del índice: `DocumentIndexer.index_document`,
  `remove_document`, `contextualize_document` (si cambió algo),
  `incremental_index` (si changed/deleted/embedded), `GraphIndexer.
  index_document/remove_document`, `DocumentService.delete`.
- Config `cache: CacheSettings {enabled=False, ttl_seconds=300, max_entries=256}`
  (off por defecto — el camino legacy `minics` y las respuestas sin cache
  conservan la forma 0.7.0 exacta, sin campo `cached`). Overrides de env del
  proxy: `MINICS_CACHE_ENABLED`, `MINICS_CACHE_TTL`, `MINICS_CACHE_MAX_ENTRIES`.
- Proxy (`rag` contract): clave con extra `{rerank, max_context, document_ids,
  stream}`; hit no-streaming → cuerpo cacheado con `grounding` original +
  `grounding.cached=true`, `minics.cached=true`, `minics.latency_ms` medido,
  `minics.cache={hit, key, ttl_remaining_seconds}`, `trace_id` actual si tracing;
  miss → `cached: false` + `minics.cache`; streaming miss acumula el contenido
  y guarda la entrada al terminar; streaming hit → primer chunk con
  `grounding.cached=true` (`role: assistant`, delta vacío) + chunk delta con el
  contenido completo + `[DONE]`, sin llamada al upstream; `/health` expone
  `cache` (enabled + stats); spans con `cache.enabled`/`cache.hit`.
- Docs: `docs/proxy.md` §9, `docs/configuration.md` (`cache`, `vector_store`,
  variables de entorno), `docs/public-api.md` (`minics.cache`).

**Evidencia medida (cliente TestClient + upstream LLM mock local, store SQLite,
embeddings BOW deterministas):**
- **Gate caché no-streaming:** 1ª query **15.19 ms** (miss, 1 llamada upstream),
  2ª query idéntica **3.61 ms** (hit, 0 llamadas upstream) → **< 50 ms**
  (rango observado entre ejecuciones: hit 2.6–4.0 ms). Respuesta cacheada con
  `grounding.sources` idénticos a la original, `applied=true`,
  `cached=true` en `grounding` y `minics`.
- **Gate streaming:** 1ª petición **12.77 ms** (2 chunks, miss); 2ª idéntica
  **5.90 ms** (hit, 0 llamadas upstream; rango observado 4.6–5.9 ms), primer
  chunk con `grounding.cached=true` y `sources` iguales, texto ensamblado igual
  al original.
- Claves: query normalizada (espacios/mayúsculas) → misma clave; cambios de
  `query`/`collection`/`top_k`/`grounding`/`index_version` → claves distintas
  (y misses medidos: top_k, hybrid, otra query → 4 llamadas upstream).
- **Frescura:** tras indexar "Norma Nueva" (index + graph), `ctx.index_version()`
  cambia, la misma query pasa de hit a **miss** (2ª llamada upstream,
  `cached=false`) y las fuentes frescas incluyen "Norma Nueva" (ausente en la
  respuesta cacheada antigua); `cache.get(old_key)` con versión vieja → `None`
  (`invalidated` contabilizado).
- TTL: con `MINICS_CACHE_TTL=0.05` (override de env sobre config deshabilitada)
  → hit inmediato y miss tras 80 ms (2 llamadas upstream).
- LRU/TTL unitarios con reloj falso: expulsión del menos reciente al superar
  `max_entries`, expiración por TTL, contadores `hits/misses/evictions/expired/
  invalidated`.
- Compat: cache deshabilitada por defecto → respuestas sin campo `cached`
  (forma 0.7.0 intacta); `tools/check_compat.py` OK (0 breaking, 8 adiciones).
- Suite completa: **144 passed, 2 skipped** en 30.96 s.

---

## F3 — Release 0.8.0 + sync a GitHub

- Versión **0.8.0** en `pyproject.toml` y `src/minics/__init__.py`; metadatos
  editables del venv actualizados con `uv pip install -e . --no-deps --offline`
  (`minics.__version__ == "0.8.0"`); **`uv.lock` no tocado**, `dist/`/`build/`
  intactos.
- `CHANGELOG.md`: entrada 0.8.0 (Added F0/F1/F2, Changed, Deprecated: ninguno,
  Migration guide 0.7.0 → 0.8.0 sin cambios de código requeridos).
- `JOURNAL.md`: secciones F0, F1, F2 y este cierre; `MEJORAS_MINICS.md`:
  sección final «Evidencia de implementación (0.7.0 → 0.8.0)» (plan original
  sin editar).
- Suite local final: **144 passed, 2 skipped**; `tools/check_compat.py` OK
  (16 módulos, 0 breaking, 8 adiciones, `frozen_surface_match=True`,
  `frozen_matches_tag=True`); `ruff check` limpio en `src`, `tests`,
  `tools/check_compat.py`, `tools/verify_otel_phoenix.py`.
- Push a Gitea `origin main` (commits por fase) y a GitHub
  `jasonjimnz/minics` (main + tag anotado `v0.8.0`); `HEAD` local == GitHub
  `main` == `v0.8.0^{}` (commit de release).
- **CI en GitHub Actions (run `49975663276`, push a main): VERDE.**
  - Workflow `Tests & compatibility` → verde en **1m20s** (Python 3.12.16):
    `Install package (editable, dev extras)`, `Run pytest suite` (146 tests: 143
    passed, 3 skipped en CI — qdrant/pgvector sin servicio y gate Phoenix sin
    `PHOENIX_OTEL_AUTH`; el SDK OTel llega como dependencia de chromadb y los
    tests in-mem corren) y `Compatibility check against previous minor (0.7.0)`:
    `compat check OK: source=tag v0.7.0 modules=16 additions=8
    frozen_surface_match=True frozen_matches_tag=True`.
  - Workflow `Deploy docs to GitHub Pages` (run `49975663333`): verde (build +
    deploy del sitio con las páginas nuevas `observability` y `public-api`).

---

# Ciclo 0.9.0 — skills, MCP + autoconfig, docs completas, release PyPI

Base: release 0.8.0 (`221f97e`, CI verde, GitHub + tag `v0.8.0`). Baseline de
tests: **144 passed, 2 skipped**. Contrato: `BUILD_PLAN.md` (ciclo 0.9.0) +
`DESIGN.md`; solo adiciones (superficie pública 0.8.0/0.7.0/0.6.0 intacta).

## M1 — Revisión del generador de skills (12 skills bundled)

**Gate:** tests de skills verdes + correcciones commiteadas + JOURNAL con la
auditoría (hallazgos y fixes).

**Tests rojos primero:** `tests/test_skills_audit.py` (6 tests) → rojo (4
fallos: flag `--index` inexistente en `minics-documents`, métodos
`ctx.authoring.enhance/evaluate/generate` inexistentes, `validate_skill`
inexistente y el instalador no rechazaba una skill malformada).

**Límites reales del formato (Agent Skills spec, Pi 1.10 `docs/skills.md`):**
`name`: minúsculas/dígitos/guiones simples, **≤64 chars**, sin guion inicial/
final/doble (Pi recomienda `name` == directorio); `description`: presente,
**≤1024 chars** (no 60 — ese límite no existe en Pi/OpenCode/Codex), Pi no
carga SKILL.md malformada o sin descripción; YAML estricto (un `: ` sin comillas
en `description` rompe el parseo y la skill se descarta silenciosamente).
Convención propia añadida: trigger `"Use when …"` en la descripción.

**Hallazgos y fixes (auditoría de las 12 skills):**
| Skill | Hallazgo | Fix |
| --- | --- | --- |
| `minics-documents` | `minics documents --import … --index` usaba un flag **inexistente** (`--import` indexa por defecto; flags reales `--no-index`, `--index-ref`); decía que el grafo "necesita un chat LLM"; chunking descrito solo como headings | Flags corregidos a los reales; grafo = extracción offline/estadística (enrich LLM opcional); documentados chunking jerárquico + parent retrieval, `--incremental`, contextual vía API, backends de vector store (`vector_store.backend`) |
| `minics-datasets` | `minics entries --status review` (estado inexistente: es `in_review`); diagrama `review` | `in_review` + estados reales (`draft`, `in_review`, `approved`, `rejected`); espacio sobrante eliminado |
| `minics-authoring` | Métodos **inexistentes** `ctx.authoring.enhance/evaluate/generate`; dimensiones inventadas (`accuracy`, `grounding`) | `enhance_entry_fields` (con `persist=True` para escribir), `suggest_tags`, `evaluate_entry`, `generate_entry(topic=…, dataset=…)`; dimensiones reales: `clarity`, `correctness`, `completeness`, `instruction_following`, `format`, `safety`; helpers `clean_document`/`enrich_graph` |
| `minics-retrieval` | "Chroma collection" único; "graph retrieval necesita chat LLM"; sin 0.7/0.8 | Reescrita: backends Chroma/SQLite/Qdrant/pgvector, unidades jerárquicas + small-to-big (`parent_text`, `route`), `use_rerank`, `diagnostics.channels`, incremental/contextual, `minics.eval`, `minics.otel` (tabla de knobs actualizada) |
| `minics-proxy` | Versión de ejemplo `0.5.0`; sin contrato `rag`/grounding/auth/env cloud/cache/tracing; decía "No authentication" | Reescrita para 0.9.0: bloque `rag` (`strict`/`hybrid`, bloques numerados, `grounding.sources`, streaming con grounding en primer chunk), LLM cloud por env (`LLM_BASE_URL/API_KEY/MODEL/ACCOUNT_ID/EXTRA_HEADERS`), `PROXY_API_KEY` Bearer opcional, cache semántica (`MINICS_CACHE_*`, `cached: true`), `minics.trace_id`, `/health` (cloud_llm/auth/cache), legacy `minics` intacto, ejemplos SDK con `extra_body` |
| `minics-setup` | Sin `vector_store`/`cache`; troubleshooting solo Chroma | Añadidos bloques `vector_store` y `cache`, env vars (`LLM_*`, `PROXY_API_KEY`, `MINICS_CACHE_*`, `OTEL_*`/`PHOENIX_*`); troubleshooting de dimensión multi-backend |
| `minics-server` | Tag GHCR de ejemplo obsoleto (`:0.5.1`); "endpoints solo en config, no env" | Tag `:0.9.0`; aclarado: studio por config, proxy/contextual por `LLM_*`, auth/cache/tracing por env; proxy en la misma imagen (`minics proxy --host 0.0.0.0`) |
| `minics-python` | Sin superficie 0.7/0.8 | Añadidos `incremental_index`, `contextualize_document`, `diagnostics.channels`, `index_version`, tabla de authoring correcta, snippets de `minics.eval`, `minics.cache`, `minics.otel`, `minics.proxy`, `minics.rag`; store multi-backend |
| `minics` (raíz) | Descripción/quick-ref sin 0.7/0.8; layout `vectordb/` solo Chroma | Descripción y sub-skill table actualizadas; `minics reindex --incremental`; sección "Beyond the studio" (eval, otel, cache, proxy, semver); layout con `vector_store`/`cache` y store multi-backend |
| `minics-skills` | Sin reglas de validación ni límites | Sección "Validation" (YAML estricto, name=directorio ≤64, description ≤1024 con `"Use when …"`, H1), lista completa de skills, idempotencia y `--force` |
| `minics-chat`, `minics-export` | Sin hallazgos (comandos/API reales) | Sin cambios |

**`skills_install.py` (instalador/generador):**
- `validate_skill(skill)` → lista de problemas: frontmatter YAML estricto
  (PyYAML si está; fallback), claves permitidas, `name` == directorio + regex +
  ≤64, `description` presente ≤1024 con `"Use when"`, whitespace, `: ` sin
  comillas, cuerpo con H1; `bundled_skills()` mantiene `name` = directorio (ya
  no renombra la skill si el frontmatter no coincide: lo reporta la validación).
- `install_skills`: valida **todas** las skills a instalar antes de escribir
  (si una es inválida → `ValueError` y no se escribe nada) y re-valida la copia
  escrita en el destino (si falla, la elimina); idempotente (skip si existe,
  `--force` reescribe); `--dry-run` no escribe; nombres desconocidos →
  `KeyError`. `.agents/skills` del repo resincronizado con `--force`.

**Evidencia medida:** `tests/test_skills_audit.py` (6 tests: frontmatter/límites
reales de las 12, comandos+flags del CLI parseados contra argparse — ≥20 líneas
`minics …` verificadas, referencias `docs/*.md` resueltas, llamadas Python
`ctx.<servicio>.<método>` contra las clases reales, `.agents/skills` == bundle,
instalación en destino válida/idempotente/dry-run/force) + `tests/
test_skills_install.py` (3) verdes. Suite completa: **150 passed, 2 skipped**.
Compat 0.8.0/0.7.0 intacta: `tools/check_compat.py` OK (0 breaking).

---

## M2 — Sistema MCP + autoconfiguración

**Gate:** handshake MCP real (`initialize` + `list_tools` + `call_tool` de
retrieval) vía cliente MCP de prueba commiteado; autoconfig probado en sandbox
aislado (create → re-run no-op); tests verdes; `docs/mcp.md` commiteado.

**Tests rojos primero:** `tests/mcp_test_client.py` (cliente MCP commiteado:
stdio / streamable-http / sse + `parse_tool_result`), `tests/test_mcp_server.py`
(6 tests) y `tests/test_autoconfig.py` (7 tests) → rojo (`minics.mcp_server` y
`minics.autoconfig` inexistentes, subcomando `minics mcp` inexistente).

**Decisión de dependencias:** el SDK oficial `mcp` es **opcional** — extra
`mcp = ["mcp>=1.0"]` en `pyproject.toml` (instalado en el venv de pruebas:
`mcp 2.3.0`); `import minics.mcp_server` **no** importa `mcp` (verificado en
subproceso: `"mcp" not in sys.modules`), `import_server_class()` soporta
`mcp.server.mcpserver.MCPServer` (mcp 2.x) y `mcp.server.fastmcp.FastMCP`
(1.x) con fallback; sin el extra → `McpUnavailableError` accionable
(`pip install 'minichat-studio[mcp]'`) y `minics mcp` sale con código 1 y el
mensaje en stderr. CI (`tests.yml`) instala `.[dev,mcp]` para correr el gate.

**Implementación:**
- `src/minics/mcp_server.py`: 10 herramientas MCP (`MCP_TOOL_NAMES`):
  `retrieve` (híbrido vector+grafo+rerank opcional → chunks/citations/
  context_text/diagnostics), `documents_import` (archivo local + indexado por
  defecto, vector+grafo), `documents_list`, `documents_index` (`contextual`
  opcional con LLM de env o fallback), `datasets_list`, `datasets_create`,
  `entries_list`, `proxy_chat_completions` (proxy in-process vía TestClient;
  contrato `rag` o legacy `minics`), `eval_run` (`EvalSuite` sobre golden →
  report dict), `skills_list` (skills bundled + estado de instalación).
  Transportes: `serve(transport="stdio"|"http"|"sse")` (`http` =
  streamable-http, endpoint `/mcp`; `sse` endpoint `/sse`).
- `src/minics/autoconfig.py`: `autoconfig(apply=False, command=None, home=None,
  env=None, cwd=None)` → `AutoconfigChange(target, path, format, action,
  entry, detail)` con acciones `create`/`update`/`noop`/`skip`. Objetivos
  reconocidos y documentados (tabla en `docs/mcp.md`): `hermes`
  (`~/.hermes/config.yaml`, `HERMES_HOME`; YAML `mcp_servers.minics` editado
  preservando texto/comentarios), `codex` (`~/.codex/config.toml`, `CODEX_HOME`;
  TOML `[mcp_servers.minics]`), `claude` (`~/.claude.json` o
  `~/.claude/settings.json`; JSON `mcpServers.minics`), `opencode`
  (`~/.config/opencode/opencode.json`; JSON `mcp.minics` local),
  `openclaw` (`~/.openclaw/mcp.json`, `OPENCLAW_HOME`; JSON `mcpServers`),
  `agents-global` (`~/.agents/mcp.json`), `project-mcp` (`<cwd>/.mcp.json`),
  `project-agents` (`<cwd>/.agents/mcp.json`). Dry-run por defecto
  (`--apply` escribe; `--dry-run` gana), resolución de comando
  (`bin/minics` junto al intérprete → `minics` en PATH → `python -m minics`),
  escritura atómica preservando permisos, y **validación round-trip** antes de
  escribir: re-parsea JSON/TOML/YAML y compara todo excepto
  `mcp_servers.minics`; formas inválidas o inesperadas → `skip` sin tocar el
  archivo. Solo añade/actualiza la entry `minics`.
- `src/minics/cli.py`: `cmd_mcp` + subcomando
  `minics mcp [--transport stdio|http|sse] [--host] [--port 8767]
  [--autoconfig] [--apply] [--dry-run] [--json]`; en stdio no imprime nada por
  stdout (solo JSON-RPC); `--autoconfig --json` emite una línea JSON.
- `pyproject.toml` extra `mcp`; `.github/workflows/tests.yml` instala
  `.[dev,mcp]`.
- Skill nueva `minics-mcp` (13ª skill bundled, frontmatter válido y comandos
  verificados por la suite de auditoría), actualizadas `minics` (sub-skill
  table, quick CLI ref, "Beyond the studio") y `minics-skills`; `.agents/skills`
  resincronizado (`minics skills install --force`); `EXPECTED_SKILLS` de la
  auditoría actualizado a 13.
- Docs: `docs/mcp.md` (herramientas + args/returns, transportes/endpoints,
  formatos de autoconfig + garantías de seguridad, ejemplos por agente, cliente
  Python MCP, tests y troubleshooting) + página añadida a `tools/build_docs.py`.

**Evidencia medida:**
- Handshake MCP real contra el proceso `minics --home <home> mcp`:
  - **stdio** (`tests/mcp_test_client.py`): `initialize` (server_info
    `"minics"`), `list_tools` (10 tools con description + input schema),
    `call_tool("retrieve")` → chunks con `document_title` del corpus,
    `context_text` no vacío, `diagnostics.channels` con `vector` **y** `graph`
    (vector_hits ≥ 1, graph_hits ≥ 1); `documents_list` (2 docs),
    `datasets_create`/`datasets_list`, `eval_run` → `recall_at_k = 1.0`
    (`k=3`), `proxy_chat_completions` → `grounding.applied=true` con fuentes,
    `skills_list` → 13 skills; `documents_import` + `documents_index` (nuevo
    doc importado, 1 chunk, grafo) y `entries_list`.
  - **streamable HTTP** (`--transport http`): handshake + `list_tools` +
    `call_tool("retrieve")` con chunks en `http://127.0.0.1:<port>/mcp`.
  - **SSE** (`--transport sse`): handshake + `list_tools` en `/sse`.
- Autoconfig en sandbox aislado (`HOME`/`XDG_CONFIG_HOME` redirigidos, 8
  objetivos detectados: hermes, codex, claude, opencode, openclaw,
  agents-global, project-mcp, project-agents):
  - dry-run: snapshot de archivos byte-idéntico antes/después; plan con
    `create`/`update`;
  - `--apply`: `mcp_servers.minics` / `[mcp_servers.minics]` / `mcpServers` /
    `mcp` (OpenCode local) escritos con `command=<exe>`, `args=["mcp", "--home",
    <store>]`; otros servidores (`social-tyness`, `node_repl`, `other`,
    `other-claw`), claves (`model`, `theme`, `$schema`, `tts`) y comentarios de
    Hermes preservados; YAML/TOML/JSON re-parseados válidos;
  - re-ejecución `--apply`: **todo `noop`, archivos byte-idénticos**;
  - entry obsoleta (`command: "/old/minics"`) → `update` corrige solo `minics`;
  - `mcp_servers: broken-string` en Hermes y `.mcp.json` con JSON inválido →
    `skip` con motivo, archivos intactos, resto de objetivos configurados;
  - directorios `~/.hermes` / `~/.codex` sin config → `create` de
    `config.yaml` / `config.toml` con solo la entry `minics`; sin entorno
    detectado no se inventan configs (`~/.claude.json`, `.openclaw`,
    `.mcp.json` ausentes);
  - CLI: `minics --home <h> mcp --autoconfig` (dry-run por defecto, sin
    escrituras), `--apply`, `--apply --json` (JSON de una línea parseable,
    segunda pasada toda `noop`), `--apply --dry-run` → dry-run gana.
- Nota de honestidad: durante una comprobación manual del CLI se ejecutó
  `--apply` con el `HERMES_HOME` real exportado en el entorno del agente y se
  añadió la entry `minics` a `~/.hermes/config.yaml`; se revirtió de inmediato
  (eliminadas exactamente las 3 líneas insertadas, YAML validado, resto del
  archivo intacto). Los tests usan `clean_env` que elimina `HERMES_*`/`CODEX_*`/
  `OPENCLAW_*` para no tocar configs reales.
- Suite completa: **163 passed, 2 skipped** en 46.69 s; `tools/check_compat.py`
  OK (16 módulos, 0 breaking, 8 adiciones — M2 solo añade módulos y
  subcomando).

---

## M3 — Documentación completa (todo lo que se puede hacer)

**Gate:** matriz completa en JOURNAL (feature → doc → estado); build de docs
verde; `pip install` desde PyPI documentado y probado (la prueba real de
instalación desde PyPI se ejecuta en el gate de M4 tras la subida).

**Tests rojos primero:** `tests/test_docs_coverage.py` (6 tests) → rojo
(5 fallos: `docs/eval.md`/`docs/cache.md` inexistentes, `migration-stores`
fuera de la navegación, `minics mcp` sin documentar en `docs/cli.md`,
`docs/skills.md` sin `minics-mcp` ni límites de formato, matriz de
capacidades incompleta).

**Correcciones y páginas nuevas:**
- **Nuevas páginas**: `docs/eval.md` (`minics.eval`: spans dorados en sus 3
  formas, `EvalSuite`, métricas, `EvalReport` JSON, `snapshot_baseline`
  delta=0, `check_regression`, medición en práctica, API pública) y
  `docs/cache.md` (`minics.cache`: clave SHA-256, `index_version` e
  invalidación, TTL/LRU, integración proxy con `cached`/streaming/frescura,
  latencias medidas, API pública).
- **`docs/cli.md` reescrito**: los 18 subcomandos (`app`, `config`, `datasets`,
  `documents`, `entries`, `export`, `info`, `init`, `mcp`, `models`, `proxy`,
  `reindex`, `scan`, `search`, `serve`, `setup`, `skills`, `version`) con flags
  reales; corregido `minics documents --import … --index` (flag inexistente →
  import indexa por defecto, `--no-index`, `--index-ref`); añadidos
  `reindex --incremental`, `minics mcp` (transports + autoconfig) y nota de
  validación de skills.
- **`docs/index.md`**: instalación PyPI (`pip install minichat-studio`,
  `[mcp]`) en portada, tabla de lectura ampliada (eval, cache, observabilidad,
  MCP+autoconfig, API pública+semver, migración de stores), cheat sheet con
  proxy/MCP/fencing/tracing y layout de código actualizado
  (`eval/`, `proxy/`, `otel/`, `cache.py`, `mcp_server.py`, `autoconfig.py`,
  `deprecation.py`, `skills/`), glosario (unidad jerárquica, index version).
- **`docs/getting-started.md`**: sección 0 «Install» (PyPI + `[mcp]`), fix
  `ctx.entries.add` → `ctx.entries.create`, `minics documents --import paper.pdf`
  (sin `--index`), chunking jerárquico + `--incremental`, y sección «Next
  steps — el resto del framework» enlazando proxy/eval/cache/OTel/MCP/stores/
  API pública.
- **`docs/installation.md`**: Python **3.12+** (decía 3.10), tabla de extras
  (`mcp`, `dev`), exporters OTel opcionales, verificación con `minics skills
  install`/`minics mcp --autoconfig`, y upgrade con `skills install --force`.
- **`docs/features.md`**: tablas de grounding/retrieval actualizadas
  (jerárquico + parent, contextual, multi-store, incremental, diagnostics) y
  secciones nuevas 12–16: eval harness, observabilidad OTel, cache semántica,
  grounding gateway (`rag`), MCP server + autoconfig.
- **`docs/skills.md`**: 13 skills (padre + 12 sub-skills), sección
  «Validation & format limits» (`name` ≤64, `description` ≤1024 con
  `"Use when …"`, YAML estricto con `: `, H1; límites reales de Pi/OpenCode/
  Codex), descripciones actualizadas (authoring con métodos y 6 dimensiones
  reales, retrieval, python, proxy 0.9, instalador) y sección `minics-mcp`.
- **`docs/public-api.md`**: filas `minics.mcp_server` y `minics.autoconfig`
  (0.9.0) y apartado «0.8.0 → 0.9.0 (additive)».
- **`docs/libraries.md`**: backends de vector store (Chroma default, SQLite
  stdlib, Qdrant/pgvector opcionales) y sección «Optional runtime extras»
  (`[mcp]`, exporters OTel, `qdrant-client`/`psycopg`), dev deps
  `markdown`/`pygments`.
- **`docs/development.md`**: `pip install -e ".[dev,mcp]"`, `check_compat.py`,
  build de docs, CI (`tests.yml` pytest+compat con `fetch-depth: 0`, `docs.yml`,
  flujo de release con `build`+`twine`), y tabla de módulos de test completa
  (añadidos eval, hierarchical, contextual, incremental, stores, observability,
  public_api, compat, cache, skills audit, mcp, autoconfig, docs coverage).
- **`docs/docker.md`**: nueva sección «Prebuilt GHCR image» (`docker pull
  ghcr.io/jasonjimnz/minics:latest` / `:0.9.0`, `docker run`,
  `docker-compose.ghcr.yml`) y proxy/MCP HTTP en la misma imagen;
  `docker-compose.ghcr.yml` ejemplo de tag `0.9.0`; vector store multi-backend.
- **Versiones obsoletas corregidas** en ejemplos de `docs/proxy.md`
  (`0.5.1`/`0.7.0` → `0.9.0`, «ChromaDB vectors» → vector store) y
  `docs/serving.md` (`0.5.0` → `0.9.0`).
- **`tools/build_docs.py`**: PAGES ahora incluye `eval`, `cache`,
  `migration-stores` (todas las páginas de `docs/*.md` están en la navegación).
- **`pyproject.toml`**: `dev` extra añade `markdown>=3.5` y `pygments>=2.17`
  para que el build de docs también se pruebe en la suite/CI de tests.

**Matriz de cobertura (feature → doc → estado):**

| Capacidad / subcomando | Página(s) | Estado |
| --- | --- | --- |
| RAG híbrido + fusión RRF (`fuse_hit_lists`, `HybridRetriever`, `minics search`) | `docs/rag.md`, `docs/cli.md` | ✅ |
| Chunking jerárquico + parent retrieval (`split_hierarchical`, `parent_retrieval`) | `docs/rag.md` | ✅ |
| Contextual chunking (`contextualize_units`, `contextualize_document`) | `docs/rag.md`, `docs/cli.md` | ✅ |
| Indexación incremental (`incremental_index`, `reindex --incremental`) | `docs/rag.md`, `docs/cli.md` | ✅ |
| Multi-store (`chroma`/`sqlite`/`qdrant`/`pgvector`) + migración | `docs/rag.md`, `docs/migration-stores.md`, `docs/configuration.md` | ✅ |
| `minics.eval` (spans dorados, métricas, baseline, gate) | `docs/eval.md` | ✅ |
| `minics.cache` + cache del proxy (`MINICS_CACHE_TTL`, `cached`) | `docs/cache.md`, `docs/proxy.md` §9, `docs/configuration.md` | ✅ |
| OTel embebido (`attach_tracing`, Phoenix/OTLP, off por defecto) | `docs/observability.md` | ✅ |
| Proxy grounding (`rag` strict/hybrid, `grounding.sources`, auth, env, SSE) | `docs/proxy.md` §8, `docs/cli.md` | ✅ |
| Proxy legacy (`minics` block) | `docs/proxy.md` §2–§3 | ✅ |
| Datasets + entries (ChatML, ciclo de vida, versiones) | `docs/features.md`, `docs/api.md`, `docs/cli.md` | ✅ |
| Documents + ingest (`scan`, `documents`, `reindex`, formatos) | `docs/features.md`, `docs/rag.md`, `docs/cli.md` | ✅ |
| Export (ChatML/JSONL/Alpaca/ShareGPT/Markdown) | `docs/features.md`, `docs/cli.md` | ✅ |
| Skills (13, validación, límites de formato, Pi trust) | `docs/skills.md`, `docs/skill-examples.md`, `docs/cli.md` | ✅ |
| MCP server (10 tools; stdio/http/sse) + autoconfig | `docs/mcp.md`, `docs/cli.md` | ✅ |
| Docker / GHCR (build, compose, imagen publicada, proxy/MCP en imagen) | `docs/docker.md` | ✅ |
| Colab + vLLM | `docs/colab-example.md` | ✅ |
| Instalación PyPI (+ extras `[mcp]`, OTel opcional) | `docs/installation.md`, `docs/getting-started.md`, `docs/index.md` | ✅ |
| API pública + semver + deprecaciones + compat 0.7.0 | `docs/public-api.md` | ✅ |
| Configuración (`vector_store`, `cache`, env vars) | `docs/configuration.md` | ✅ |
| CLI: 18/18 subcomandos (`app`, `config`, `datasets`, `documents`, `entries`, `export`, `info`, `init`, `mcp`, `models`, `proxy`, `reindex`, `scan`, `search`, `serve`, `setup`, `skills`, `version`) | `docs/cli.md` | ✅ |
| Desarrollo/tests/CI/release | `docs/development.md` | ✅ |

**Evidencia medida:**
- `tests/test_docs_coverage.py` (6 tests): todas las páginas `docs/*.md` en la
  navegación y viceversa; 18/18 subcomandos en `docs/cli.md`; ≥30 invocaciones
  `minics …` de `cli/getting-started/index/mcp` parseadas contra argparse sin
  flags/subcomandos inexistentes; matriz de 22 capacidades con marcadores por
  página; `docs/skills.md` lista las 13 skills bundled + límites (`1024`, `64`,
  frontmatter); build real del sitio con `tools/build_docs.py --out` →
  **27 páginas** generadas, nav con MCP/Eval/Cache/Observability/Public API.
- Suite completa: **169 passed, 2 skipped** en 48.44 s; `ruff check` limpio;
  `tools/check_compat.py` OK (0 breaking).

---

## M4 — Release 0.9.0 + PyPI (Twine) + GitHub

- Versión **0.9.0** en `pyproject.toml` y `src/minics/__init__.py`
  (`minics.__version__ == "0.9.0"`; editable del venv actualizado con
  `uv pip install -e . --no-deps --offline`). `uv.lock` **sincronizado** con
  `uv lock` tras añadir los extras `mcp` (`mcp>=1.0`) y `dev`
  (`markdown>=3.5`, `pygments>=2.17`).
- `CHANGELOG.md`: entrada **0.9.0** (Added M1/M2/M3, Changed, Deprecated:
  ninguno, Migration guide 0.8.0 → 0.9.0 sin cambios de código; nota: 0.8.0 no
  se publicó en PyPI, se sube 0.9.0).
- `JOURNAL.md`: secciones M1–M4 + cierre; `MEJORAS_MINICS.md`: sección final
  «Evidencia de implementación (0.8.0 → 0.9.0)» (plan original sin editar).
- Suite local final: **169 passed, 2 skipped** (49.03 s);
  `tools/check_compat.py` OK (16 módulos, 0 breaking, 8 adiciones vs tag
  `v0.7.0`, `frozen_surface_match=True`, `frozen_matches_tag=True`); `ruff
  check` limpio en `src`, `tests`, `tools/check_compat.py`,
  `tools/verify_otel_phoenix.py`; build de docs: **27 páginas**.
- **Build + PyPI (Twine 7.0.0 instalado en el venv, no es dependencia del
  proyecto):**
  - `python -m build` → `dist/minichat_studio-0.9.0-py3-none-any.whl` (273 kB,
    102 ficheros, **13 skills** incluidas, módulos nuevos `otel/`, `eval/`,
    `cache.py`, `mcp_server.py`, `autoconfig.py`, `deprecation.py`, metadata
    `0.9.0`, extras `dev`/`mcp`) y `minichat_studio-0.9.0.tar.gz` (292 kB).
  - `twine check dist/*` → PASSED (wheel + sdist).
  - `~/.pypirc` verificado: existe, permisos **600**, sección `[pypi]` presente
    (token **nunca** impreso ni commiteado); propiedad del paquete verificada en
    pypi.org (`author_email = jasonjimenezcruz@gmail.com`; última versión
    publicada antes: 0.5.1).
  - `python -m twine upload dist/* --non-interactive` → **subido**:
    `https://pypi.org/project/minichat-studio/0.9.0/` (wheel + sdist).
- **Gate PyPI (venv efímero, instalación real desde PyPI, no local):**
  - `uv venv` nuevo en `/tmp/minics-pypi-gate/venv` +
    `uv pip install minichat-studio==0.9.0` → instalado en
    `venv/lib/python3.13/site-packages/minics` (no editable);
    `minics.__version__ == 0.9.0`, `importlib.metadata.version == 0.9.0`.
  - `minics --version` → `minics 0.9.0`.
  - `minics info --home …` → store resuelto correctamente.
  - `minics skills install --dir …` → **13 installed, 0 skipped** (incluye
    `minics-mcp`, frontmatter validado con PyYAML: `name=minics-mcp`,
    description 437 chars, `"Use when"` presente).
- **GitHub:** push a `jasonjimnz/minics` `main` + tag anotado `v0.9.0`
  (`HEAD` local == Gitea `main` == GitHub `main` == `v0.9.0^{}`, commit
  `505fef6`); workflows CI verificados en verde tras el push:
  - `Tests & compatibility` (run `50086195665`, 1m28s, Python 3.12):
    `pip install -e ".[dev,mcp]"`, `Run pytest suite` (171 tests: **168
    passed, 3 skipped** en CI — qdrant/pgvector sin servicio + gate Phoenix sin
    auth; MCP stdio/http/sse y docs build corren con `.[dev,mcp]`) y
    `Compatibility check against previous minor (0.7.0)` →
    `compat check OK: source=tag v0.7.0 modules=16 additions=8
    frozen_surface_match=True frozen_matches_tag=True`.
  - `Deploy docs to GitHub Pages` (run `50086195732`, 41s): build + deploy de
    las **27 páginas** (incluye eval, cache, observability, mcp, public-api,
    migration-stores).

## M5 — Imagen GHCR real + CI de contenedores (2026-12-17)

- **Brecha detectada:** `docs/docker.md`, `README.md` y
  `docker-compose.ghcr.yml` documentaban `docker pull
  ghcr.io/jasonjimnz/minics:0.9.0/:latest`, pero en GHCR **no existía ningún
  package de contenedores** de la cuenta (`gh api user/packages?package_type=CONTAINER`
  → `[]`) y no había workflow que hiciera build/push (solo `tests.yml` y
  `docs.yml`). El «imagen publicada ✅» de la matriz M3 era documentación sin
  evidencia.
- **Publicación manual desde la GX10 (2026-12-17):**
  - `docker build -t ghcr.io/jasonjimnz/minics:0.9.0 .` →
    `sha256:511551684f61…` (imagen 776 MB).
  - `docker login ghcr.io` (token gh) + `docker push` →
    `0.9.0: digest sha256:8fab93b0edc2…` y `latest: digest sha256:8fab93b0edc2…`.
  - Verificación en el registro: `docker manifest inspect` → **OK en ambas
    tags**.
  - Smoke de la imagen publicada: `docker run -d -p 18765:8765
    ghcr.io/jasonjimnz/minics:0.9.0` → `GET /healthz` →
    `{"ok":true,"version":"0.9.0"}`, health del contenedor `healthy`;
    contenedor retirado tras el smoke.
- **CI de contenedores (nuevo):** `.github/workflows/docker.yml` —
  `permissions: packages:write`; push a tag `v*.*.*` →
  `ghcr.io/jasonjimnz/minics:<versión sin v>`; `workflow_dispatch` → `:latest`;
  buildx + cache `type=gh,scope=minics`. A partir de aquí cada release publica
  su imagen sin tocar la máquina.
- **Nota de proceso:** la matriz de `docs/docker.md` ahora sí corresponde a
  una imagen real y verificable; el gate de la regla de oro (cada cifra apunta
  a evidencia) se aplica también a las imágenes: build, digest, manifest y
  smoke quedan en esta entrada.
