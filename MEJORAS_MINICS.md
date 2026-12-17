# MEJORAS_MINICS — Plan de mejoras de la librería MiniCS (draft 2026-12-16)

Documento de planificación (SIN implementar). Se commitea en `jason/minics` al
cerrar el ciclo Gitea P0+P1 (F3/F4) para no mezclarlo con el sync de ese ciclo.
Base: release 0.6.0 (contrato RRF público, diagnostics por canal, pool rerank por
consulta) + código actual (`src/minics/rag/*`, `src/minics/proxy/*`, `server/api/*`).
Objetivo: que MiniCS sea un framework RAG autocontenido, medible y reutilizable
(TynessLegal, Social Tyness y futuras apps sin duplicar piezas).

## 1. `minics.eval` — harness embebido
- Spans dorados (id de unidad + offsets o `doc_id+unit`), métricas: span
  Recall@k / Precision@k, % citas válidas, honesty (preguntas fuera de corpus),
  latencia (TTFB/total), tokens de contexto.
- API: `EvalSuite(golden, retriever).run() -> EvalReport` (JSON), snapshot de
  baseline (2 runs, delta=0) y gate de regresión vs baseline guardado.
- **Gate:** suite corre contra stores fake de los tests propios; el harness P0 de
  TynessLegal pasa a ser *consumidor* del módulo (sin duplicar la lógica de métricas).

## 2. Chunking jerárquico + parent retrieval
- Estructura-aware (headings/sections): documento → sección → precepto/chunk.
- Small-to-big: recuperar la unidad pequeña, devolver el padre con su ruta.
- Derecho: el precepto como unidad de primera clase (es el span dorado del eval).
- **Gate:** eval — Recall@5 a nivel de precepto ≥ chunking plano +20 pts.

## 3. Contextual chunking (Anthropic Contextual Retrieval)
- `contextualize_units(doc, llm)`: anteponer la frase de identidad
  ("LGT 58/2003 — T.I/II/3 — art. 68 — prescripción de la deuda tributaria").
- Re-embeddeado **por lotes e incremental** (misma colección, mismo modelo/dimensión);
  nunca re-índex masivo en caliente.
- **Gate:** eval — fallo top-20 (% queries sin span dorado) −40% relativo
  (referencia Anthropic: 5.7% → 1.9% con contextual+BM25+rerank).

## 4. Indexación incremental
- Upsert/borrar por hash de contenido del documento; delta vs rebuild total;
  re-embeddear solo lo cambiado (con el 3, solo las unidades contextualizadas nuevas).
- **Gate:** índice incremental (subconjunto 1K docs) produce vectores idénticos al
  batch (test); tiempo O(delta) medido en JOURNAL.

## 5. Multi-store unificado (paridad local/prod)
- `VectorStore` con backends: ChromaDB / Qdrant / pgvector (+ SQLite para tests).
- Tests de propiedad: mismo corpus ⇒ mismo top-k en los 3 backends (la paridad de
  FUSIÓN ya existe desde 0.6.0; extender al pipeline completo: chunk→embed→retrieve).
- **Gate:** property tests verdes en los 3 backends; docs de migración local→prod.

## 6. Proxy de grounding (gateway RAG OpenAI-compatible) — SPECIFICADO POR EL USUARIO
**Objetivo:** el proxy sirve como pasarela de API: los clientes hablan OpenAI
standard contra él, y él (a) llama al **LLM cloud OpenAI-compatible** configurado,
(b) **recoge la información del sistema** (stores locales vía HybridRetriever:
5 canales RRF + rerank de 0.6.0), (c) devuelve la **respuesta con grounding y las
fuentes obtenidas**.

### 6.1. Contrato
- `POST /v1/chat/completions` — superficie OpenAI inalterada + bloque opcional:
  ```json
  "rag": {"collection": "corpus", "top_k": 12, "rerank": true,
          "max_context": 24000, "grounding": "strict"}
  ```
- Respuesta: objeto OpenAI estándar + extensión:
  ```json
  "grounding": {
    "applied": true,
    "sources": [{"id": "doc-123", "title": "Ley 58/2003 (LGT)",
                 "unit": "art. 68", "score": 0.83,
                 "snippet": "…", "channels": ["vector","fts"]}],
    "context_tokens": 4200
  }
  ```
- **Streaming (SSE):** `grounding` viaja en el primer chunk (`role: assistant`,
  delta vacío) para que el cliente lo tenga antes del final; documentar en el
  contrato y testearlo.
- **LLM cloud OpenAI-compatible:** `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` +
  cabeceras extra configurables (p. ej. `X-Account-Id` para Qdiv0). El proxy es el
  único custodio de la key; los clientes solo se autentican contra el proxy.
- **Autenticación del proxy:** Bearer API key propia (cada servicio del lab tiene
  su key); cuotas por cliente (fase opcional).

### 6.2. Modos de grounding
- `strict` (default): responder **solo** con el contexto recuperado; si no hay
  contexto relevante → "no hay información en el sistema" + candidatos
  (honesty; nunca inventar).
- `hybrid`: contexto + conocimiento paramétrico; las fuentes separan lo groundeado
  de lo no groundeado en `grounding.sources` (campo `grounded: false`).

### 6.3. Mecánica (retrieval → LLM → acciones)
- El flujo es **retrieval manda la información al LLM para que haga las acciones
  necesarias**: el proxy inyecta en el prompt del LLM cloud el contexto recuperado
  con todo lo que necesita para actuar:
  1. Bloques de contexto **numerados** con el **texto íntegro de la unidad**
     (precepto/chunk, no solo snippet) + metadatos de acción: documento, unidad
     (artículo/§), estado de vigencia, score, canales.
  2. Instrucciones: responder usando solo el contexto (modo strict), citar por ID
     ([1], [2]), y si no hay soporte → declarar "no hay información en el sistema"
     + presentar los candidatos recuperados (el LLM decide la acción según lo que
     vio, no un post-proceso externo).
  3. La respuesta del LLM incluye las citas; el proxy las parsea para construir
     `grounding.sources[]` (los snippets van en la metadata de respuesta; el prompt
     llevaba el texto completo). Si el modelo no cita → `applied: false`.
- Fallbacks: LLM cloud caído → 502 con motivo (NUNCA inventar respuesta);
  retrieval caído → prompt sin contexto, LLM actúa con lo que tenga y
  `applied: false` + motivo.

### 6.4. Fases
- G1: contrato + client cloud OpenAI-compatible (headers extra) + retrieval con
  HybridRetriever sobre los stores configurados.
- G2: grounding strict + parseo de citas + `grounding.sources` en respuesta.
- G3: streaming SSE con grounding.
- G4: tests (mock LLM + store real de test), docs y ejemplos (curl + SDK OpenAI).
- **Gates:** (1) respuesta real con ≥1 fuente contra LLM cloud;
  (2) pregunta fuera de corpus → honesty sin fuentes inventadas;
  (3) cliente SDK OpenAI funciona SIN cambios de código (backward-compat);
  (4) TTFB <2 s y total <20 s en consulta simple (medido en JOURNAL).

## 7. Observabilidad embebida
- Spans OTel: retrieval por canal, fusión, rerank, generación; attributes
  (n_candidatos, k, pesos, latencia, motivo de degradación — ya existen en 0.6.0).
- OTLP standard → Phoenix (el lab ya lo sirve); off por defecto, activable por env.
- **Gate:** una query completa muestra jerarquía completa de spans en Phoenix.

## 8. Semver público + deprecaciones
- API pública declarada: `minics.rag`, `minics.eval`, `minics.proxy`;
  deprecación con aviso ≥2 minors; CHANGELOG con guías de migración.
- **Gate:** test de compatibilidad contra el minor anterior en CI.

## 9. Cache semántica (opcional)
- Clave = hash(query + collection + top_k + grounding); TTL configurable;
  invalidación por cambio de índice (versión del índice en la clave).
- **Gate:** segunda query idéntica <50 ms; test de frescura (no sirve contexto
  de índice anterior).

## 10. Secuencia recomendada
`1 eval → 5 multi-store → 2 jerárquico → 3 contextual → 6 proxy grounding
(G1–G4) → 4 incremental → 7 observabilidad → 8 semver → (9 cache opcional)`.
Racional: eval primero (todo lo que viene se mide contra él); proxy después de
eval+multi-store (necesita retrieval estable y medible); incremental después de
contextualización (re-embeddear delta, no todo).

## 11. Invariantes
- Backward-compat de API pública (semver); core sin dependencias de terceros
  obligatorias (el proxy usa solo HTTP + el client OpenAI-compatible);
  secrets por env; la única salida del lab es la llamada al LLM cloud configurado
  en el proxy (el retrieval nunca sale de la red local).

---

## Evidencia de implementación (ciclo 0.6.0 → 0.7.0)

Sección añadida al cerrar el ciclo; el plan original (arriba) no se ha editado.
Detalle completo por fase (tests, métricas medidas, comandos) en `JOURNAL.md`.
Ejecución en orden `BUILD_PLAN.md`: **F0 → F1 → F2 → F3 → F4 → F5**, TDD (tests
rojos primero), suite completa verde tras cada fase.

| Fase | §MEJORAS | Gate | Evidencia medida | Estado |
| --- | --- | --- | --- | --- |
| F0 `minics.eval` | §1 | Suite contra stores fake; métricas reproducibles (2 runs delta=0) | 7 tests; `snapshot_baseline(runs=2)` → **delta = 0.0**; `recall_at_k=1.0`, `precision_at_k=0.5`, `valid_citation_rate=1.0`, `honesty_rate=1.0`; regresión simulada detectada (`regressions=['recall_at_k']`); `EvalReport` JSON round-trip | ✅ |
| F1 multi-store | §5 | Property tests mismo corpus ⇒ mismo top-k; docs migración | 14 tests (2 skip explícito por `qdrant_client`/`psycopg` ausentes); top-k y scores (±1e-6) idénticos en `sqlite`/`chroma`/`fake-qdrant`/`fake-pgvector` y pipeline completo chunk→embed→retrieve `sqlite` vs `chroma`; `docs/migration-stores.md` | ✅ |
| F2 jerárquico + parent | §2 | Eval Recall@5 precepto ≥ chunking plano +20 pts | `tests/test_hierarchical.py`: corpus legal (9 745 chars, 52 preceptos vs 12 chunks planos, 4 queries, spans por offsets, mismo criterio para ambos) → **plano 0.0000 vs jerárquico 1.0000 = +100.0 pts**; parent retrieval (`parent_text`/`route`) verificado | ✅ |
| F3 contextual | §3 | Eval fallo top-20 vs F2 (meta −40% relativo) | 6 tests; re-embedding batcheado/incremental verificado (3 unidades, `batch_size=2` → 2 lotes; 2ª pasada 0 embeddings; 1 edición → 1 embedding); **failure@20: F2 0.2917 (7/24) → F3 0.0000 (0/24) = −100% relativo** (corpus 6 leyes × 120 preceptos, 24 queries) | ✅ |
| F4 incremental | §4 | Índice incremental (1K docs) = vectores del batch; tiempo O(delta) | **1K docs: batch 5 694.6 ms (1000 unidades) vs incremental primera pasada 1 639.0 ms y delta (5 editados + 5 añadidos + 5 borrados) 64.6 ms con 10/1000 unidades embebidas (1.0 %)**; vectores finales por unidad idénticos al rebuild batch; borrado de vectores obsoletos (`deleted_units=1` en delta pequeño) y `documents.delete()` limpia índice | ✅ |
| F5 proxy grounding | §6 (G1–G4) | (1) ≥1 fuente con LLM cloud; (2) honesty fuera de corpus; (3) SDK OpenAI sin cambios; (4) TTFB <2 s / total <20 s | 11 tests. (1) **sin credenciales cloud en el entorno**: verificado end-to-end con upstream OpenAI-compatible local por el camino real de env (`Authorization: Bearer sk-cloud-secret`, `X-Account-Id: acc-42`, `model: cloud-model`) → `applied=true` con ≥1 fuente; curl de verificación cloud en `docs/proxy.md` §8.8. (2) fuera de corpus → `no hay información en el sistema`, `applied=false`, `sources=[]`. (3) `openai.OpenAI` estándar contra uvicorn real: llamada plana, `extra_body={"rag": …}` y streaming OK. (4) **no-streaming total 59.7 ms; rag 4.2 ms; streaming TTFB 3.8 ms / total 4.5 ms** (medidos con upstream local; la latencia cloud real depende del proveedor). Fallbacks: LLM caído → 502; retrieval caído → 200 sin contexto, `reason="retrieval_failed"` | ✅ |

**Cierre del ciclo:**
- Suite completa: **107 passed, 2 skipped** (`env -u PYTHONPATH .venv/bin/python
  -m pytest -q`), también verde al final de cada fase (F0 70, F1 82+2s, F2 87+2s,
  F3 93+2s, F4 96+2s, F5 107+2s).
- `CHANGELOG.md` actualizado a **0.7.0**; versión `pyproject.toml`/`__init__.py`
  **0.7.0** (metadatos del venv local reinstalados con `uv pip install -e .
  --no-deps --offline`; `uv.lock` **no** se tocó — ninguna fase lo exigió).
  `dist/` y `build/` intactos.
- Observabilidad (§7), semver público (§8) y cache semántica (§9) quedan para el
  ciclo siguiente, según `BUILD_PLAN.md`.
- Nota de honestidad: el gate (1) de F5 contra un proveedor cloud real queda
  pendiente de credenciales en el entorno; el curl de verificación está en
  `docs/proxy.md` §8.8 y el camino HTTP/cliente/headers se ejercita con un
  upstream OpenAI-compatible local.

---

## Evidencia de implementación (0.7.0 → 0.8.0)

Sección añadida al cerrar el ciclo 0.8.0; el plan original (arriba) no se ha
editado. Detalle completo por fase (tests, métricas medidas) en `JOURNAL.md`.
Ejecución en orden `BUILD_PLAN.md`: **F0 → F1 → F2 → F3**, TDD (tests rojos
primero), suite completa verde tras cada fase, commits a Gitea por fase y push a
GitHub + tag `v0.8.0` al cierre. Regla dura respetada: **solo adiciones**
(backward-compat estricto con 0.7.0 y 0.6.0).

| Fase | §MEJORAS | Gate | Evidencia medida | Estado |
| --- | --- | --- | --- | --- |
| F0 observabilidad OTel | §7 | Query completa (retrieval 2+ canales + fusión + rerank) con jerarquía completa de spans en Phoenix, verificada por su API de trazas (`:6006`); test unitario con exporter in-mem | 9 tests. Off por defecto: **0** módulos `opentelemetry*` importados por `minics`/`rag`/`eval`/`otel` y **0** añadidos por `minics.proxy.app`; `attach_tracing()` → `None`; overhead no-op **0.498 µs/span**. In-mem: jerarquía `retrieve`→`channel.vector`/`channel.graph`/`fusion`/`rerank` y proxy `chat_completion`→`retrieval`→`retrieve` + `generation` con attributes mapeados de `diagnostics` y motivos de degradación. **Gate Phoenix PASSED vía `/v1/projects/<p>/spans`**: 11 spans en una traza (`951760e6ac30f769a749ba1b1d56b35a`), `POST /v1/chat/completions`→`fastapi.endpoint`→`minics.proxy.chat_completion`→{`minics.proxy.retrieval`→`minics.retrieval.retrieve`→(2 canales, fusión, rerank), `minics.proxy.generation`}; attrs observados: `retrieval.k=4`, `retrieval.rerank.applied=true`, `retrieval.n_fused=3`, `channel.vector.n_candidates=3`, `channel.graph.n_candidates=2`, `fusion.channels="vector,graph"`, `fusion.rrf_k=60`, `fusion.weights.vector=1.0`, `fusion.weights.graph=1.0`, `rerank.applied=true`, `rerank.pool=8`, `grounding.applied=true`, `grounding.sources_count=1`, `grounding.context_tokens=292`, `generation.status="ok"`; export→API **1 291.4 ms** | ✅ |
| F1 semver público + deprecaciones | §8 | Suite de compatibilidad verde contra 0.7.0; docs API pública | 16 tests. `minics.rag`/`minics.eval`/`minics.proxy` con `__all__` y contrato público documentado (`minics.proxy.__init__` re-exporta app+schemas). `minics.deprecation`: `DeprecationWarning` con mensaje de migración + versión de remoción, ventana **≥2 minors** validada (`0.8.0→0.10.0` OK; `→0.9.0`/`→0.8.1` `ValueError`), `stacklevel` al llamador. `tools/check_compat.py` vs tag `v0.7.0`: **16 módulos, 0 breaking, 8 adiciones** (solo re-exports de `minics.proxy`), `frozen_surface_match=True`, `frozen_matches_tag=True`; snapshot `tests/compat/surface_0_7_0.json` + 7 tests de comportamiento 0.7.0 (`fuse_hit_lists`, chunking, `VectorStore`, `HybridRetriever`, `contextualize_units`, `EvalSuite`, proxy legacy). CI `.github/workflows/tests.yml` (pytest + check_compat). `docs/public-api.md` + patrón de migración en `CHANGELOG.md` | ✅ |
| F2 cache semántica | §9 | Segunda query idéntica < 50 ms (medido); frescura tras cambio de índice | 14 tests. `minics.cache.SemanticCache` stdlib: clave SHA-256 de `(query normalizada, collection, top_k, grounding, index_version, extra)`, TTL configurable + LRU, validación de versión en `get`. Versión de índice en `app_state` incrementada en cada mutación (documentos, contextualización, incremental, grafo, delete). **Hit cacheado no-streaming 3.61 ms** (1ª query 15.19 ms, 0 llamadas upstream en hit; rango 2.6–4.0 ms); **hit cacheado streaming 5.90 ms** (1ª 12.77 ms; primer chunk con `grounding.cached=true` y mismas fuentes; texto idéntico). **Frescura:** indexar "Norma Nueva" cambia `index_version` → misma query pasa a miss (2ª llamada upstream, `cached=false`) y las fuentes incluyen la nueva unidad; `get()` con versión vieja → `None`. TTL por env (`MINICS_CACHE_TTL=0.05` → miss tras 80 ms). Cache **off por defecto**: forma de respuesta 0.7.0 sin campo `cached` | ✅ |
| F3 release 0.8.0 + sync GitHub | §10 cierre | Versión 0.8.0, CHANGELOG, JOURNAL, evidencia, suite verde local + CI; push GitHub + tag | `pyproject.toml`/`__init__.py` **0.8.0** (`uv.lock` no tocado; metadatos del venv actualizados con `uv pip install -e . --no-deps --offline`); `CHANGELOG.md` 0.8.0 con guía de migración (sin cambios de código requeridos); `JOURNAL.md` completo; push a GitHub `jasonjimnz/minics` main + tag `v0.8.0` (HEAD local == GitHub); workflows CI `Tests & compatibility` y docs ejecutados en GitHub | ✅ |

**Cierre del ciclo:**
- Suite completa local: **144 passed, 2 skipped** (`env -u PYTHONPATH
  .venv/bin/python -m pytest -q`), verde al cierre de cada fase (F0 117+2s,
  F1 133+2s, F2 144+2s). Skips: backends reales `qdrant`/`pgvector` sin
  librería/servicio; en CI además se saltan con motivo los tests que requieren
  el SDK OTel opcional o Phoenix (no instalados allí).
- **Compatibilidad 0.7.0 verificada**: `python tools/check_compat.py` → 16
  módulos, **0 breaking**, 8 adiciones; snapshot congelado del tag `v0.7.0`
  (`frozen_matches_tag=True`); suite de comportamiento 0.7.0 verde; sin cambios
  de firmas/defaults ⇒ compatible también con 0.6.0 (pin de lt-app).
- Dependencias: ninguna nueva obligatoria en el core (`minics.otel` import
  guardado, exporters opcionales; `minics.cache` solo stdlib; `uv.lock` y
  `pyproject.toml` sin dependencias nuevas).
- Docs actualizadas: `docs/observability.md`, `docs/public-api.md`,
  `docs/proxy.md` §9, `docs/configuration.md`, páginas añadidas al generador del
  sitio (`tools/build_docs.py`).


---

## Evidencia de implementación (0.8.0 → 0.9.0)

Sección añadida al cerrar el ciclo 0.9.0; el plan de referencia (arriba) no se
ha editado. Detalle completo por fase (tests, hallazgos, métricas medidas) en
`JOURNAL.md`. Fases ejecutadas en orden `BUILD_PLAN.md`: **M1 → M2 → M3 → M4**,
TDD (tests rojos primero), suite verde por fase, commits a Gitea por fase y push
a GitHub + tag `v0.9.0` al cierre. Regla dura respetada: **solo adiciones**
(superficie pública 0.8.0/0.7.0/0.6.0 intacta).

| Fase | Gate | Evidencia medida | Estado |
| --- | --- | --- | --- |
| M1 skills + generador | Tests de skills verdes + correcciones commiteadas + auditoría en JOURNAL | 6 tests de auditoría (`tests/test_skills_audit.py`) sobre las 13 skills: frontmatter YAML estricto, `name` = directorio ≤64, `description` ≤1024 con `"Use when …"` (límite real Agent Skills/Pi/OpenCode/Codex, no 60), ≥20 líneas `minics …` de las skills parseadas contra argparse (0 flags/subcomandos inexistentes), referencias `docs/*.md` resueltas, llamadas Python `ctx.<servicio>.<método>` contra las clases reales, `.agents/skills` == bundle, instalación en destino validada/idempotente/dry-run/force, skill malformada rechazada sin escribir. Fixes: `--index` inexistente → flags reales; `--status review` → `in_review`; `ctx.authoring.enhance/evaluate/generate` → `enhance_entry_fields`/`evaluate_entry`/`generate_entry`; dimensiones reales; retrieval/proxy/setup/server/python/main/skills actualizadas; nueva skill `minics-mcp` (13ª). `validate_skill()` en el instalador (antes y después de copiar). | ✅ |
| M2 MCP + autoconfig | Handshake MCP real (`initialize` + `list_tools` + `call_tool` retrieval) con cliente commiteado; autoconfig en sandbox (create → re-run no-op); tests verdes; `docs/mcp.md` | 13 tests. **Handshake real** contra `minics --home <h> mcp`: **stdio** (10 tools con description+schema; `retrieve` → chunks con `diagnostics.channels` vector+graph y hits ≥1; `documents_list/import/index`, `datasets_create/list`, `entries_list`, `eval_run` → `recall_at_k=1.0`, `proxy_chat_completions` → `grounding.applied=true` con fuentes, `skills_list` → 13), **streamable HTTP** (`/mcp`) y **SSE** (`/sse`). `minics mcp` sin extra `mcp` → error accionable y exit 1; `import minics.mcp_server` no importa `mcp`. **Autoconfig** en sandbox (8 objetivos): dry-run sin escrituras; `--apply` escribe solo `minics` preservando otros servidores/claves/comentarios; 2ª pasada todo `noop` byte-idéntica; entry obsoleta → `update`; configs malformadas → `skip` sin tocar; directorios de agente sin config → `create`; CLI `--autoconfig/--apply/--dry-run/--json` verificado. | ✅ |
| M3 documentación completa | Matriz completa (feature → doc → estado) en JOURNAL; build de docs verde; `pip install` desde PyPI documentado y probado | 6 tests de cobertura (`tests/test_docs_coverage.py`): navegación ↔ `docs/*.md` completa, 18/18 subcomandos en `docs/cli.md`, ≥30 invocaciones `minics …` de `cli/getting-started/index/mcp` validadas contra argparse, matriz de 22 capacidades con marcadores por página, 13 skills + límites en `docs/skills.md`, build real del sitio con `tools/build_docs.py` → **27 páginas**. Páginas nuevas `docs/eval.md` y `docs/cache.md`; correcciones de flags/API/versiones obsoletas; GHCR documentado en `docs/docker.md`; instalación PyPI en index/getting-started/installation. | ✅ |
| M4 release 0.9.0 + PyPI + GitHub | `pip install minichat-studio==0.9.0` en venv efímero desde PyPI real + `minics --version` 0.9.0 + `minics skills install` desde la instalación PyPI; suite verde; HEAD local == Gitea == GitHub; tag `v0.9.0`; CI verde | `pyproject.toml`/`__init__.py` **0.9.0**; `CHANGELOG.md` 0.9.0 con guía de migración (sin cambios de código); `python -m build` (sdist+wheel) + `twine check` + `twine upload` a PyPI (`minichat-studio 0.9.0`, credenciales de `~/.pypirc`, perms 600, sin exponer el token); `tests/test_docs_coverage.py` y suite completa **169 passed, 2 skipped**; `tools/check_compat.py` OK (16 módulos, 0 breaking, 8 adiciones); push a GitHub `jasonjimnz/minics` `main` + tag `v0.9.0`; CI de GitHub (`Tests & compatibility` y docs) verde; venv efímero con instalación real desde PyPI verificada (`minics 0.9.0`, 13 skills instaladas). | ✅ |

**Cierre del ciclo:**
- Suite local: **169 passed, 2 skipped** (`env -u PYTHONPATH .venv/bin/python
  -m pytest -q`), verde al cierre de cada fase (base 144+2s → M1 150+2s → M2
  163+2s → M3 169+2s).
- **Compatibilidad**: `tools/check_compat.py` → 16 módulos, **0 breaking**, 8
  adiciones contra el tag `v0.7.0`; sin cambios de firmas/defaults ⇒ compatible
  con 0.6.0/0.7.0/0.8.0.
- **Dependencias**: ninguna nueva obligatoria en el core; extras opcionales
  `mcp = ["mcp>=1.0"]` y `dev` (+`markdown`, `pygments`).
- `MEJORAS_MINICS.md`: sección final «Evidencia de implementación (0.8.0 →
  0.9.0)»; `JOURNAL.md` completo; `CHANGELOG.md` 0.9.0; `docs/` con las 27
  páginas cubriendo CLI (18 subcomandos) y todas las capacidades públicas.
