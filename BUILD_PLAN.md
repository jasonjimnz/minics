# BUILD_PLAN — Ciclo de mejoras MiniCS (base 0.6.0)

Fases en el orden de `MEJORAS_MINICS.md §10`. Este ciclo cubre F0–F5
(eval, multi-store, jerárquico, contextual, incremental, proxy grounding).
Observabilidad, semver público y cache semántica van al ciclo siguiente.
Reglas y entorno: `DESIGN.md`. Cada fase: tests rojos → implementación → gate
→ suite verde → commit → JOURNAL.md.

## F0 — `minics.eval` (MEJORAS §1)
- Nuevo módulo `src/minics/eval/`: `EvalSuite(golden, retriever).run() -> EvalReport`.
- Spans dorados (id de unidad + offsets o `doc_id+unit`); métricas: span
  Recall@k / Precision@k, % citas válidas, honesty (preguntas fuera de corpus),
  latencia (TTFB/total), tokens de contexto. EvalReport serializable a JSON.
- Snapshot de baseline (2 runs, delta=0) + gate de regresión vs baseline guardado.
- **Gate:** suite corre contra stores fake de los tests propios; métricas
  reproducibles (2 runs delta=0). El harness de TynessLegal NO se toca en este
  repo — solo se deja el módulo listo para que lo consuma.

## F1 — Multi-store unificado (MEJORAS §5)
- `VectorStore` con backends: ChromaDB / Qdrant / pgvector (+ SQLite para tests).
- Property tests: mismo corpus ⇒ mismo top-k en los 3 backends disponibles en
  el entorno de test (Qdrant/pgvector solo si hay servicio; si no, se simula
  con fakes y el property test se parametriza con skip explícito + motivo).
- **Gate:** property tests verdes; docs de migración local→prod (`docs/`).

## F2 — Chunking jerárquico + parent retrieval (MEJORAS §2)
- Estructura-aware (headings/sections): documento → sección → precepto/chunk.
- Small-to-big: recuperar la unidad pequeña, devolver el padre con su ruta.
- El precepto es unidad de primera clase (es el span dorado del eval).
- **Gate:** eval — Recall@5 a nivel de precepto ≥ chunking plano +20 pts (medido
  con F0 contra un mini-corpus de test con estructura de ley).

## F3 — Contextual chunking (MEJORAS §3)
- `contextualize_units(doc, llm)`: anteponer frase de identidad por unidad.
- LLM por env (OpenAI-compatible, como en el proxy); tests con LLM mock.
- Re-embeddeado por lotes e incremental (misma colección, mismo
  modelo/dimensión); nunca re-índex masivo en caliente.
- **Gate:** eval — fallo top-20 (queries sin span dorado) mejorado vs F2
  (meta −40% relativo; si no se alcanza, anotar la medida real en JOURNAL y
  no inventar).

## F4 — Indexación incremental (MEJORAS §4)
- Upsert/borrar por hash de contenido del documento; delta vs rebuild total;
  re-embeddear solo lo cambiado (con F3, solo unidades contextualizadas nuevas).
- **Gate:** índice incremental (subconjunto 1K docs de test) produce vectores
  idénticos al batch (test); tiempo O(delta) medido en JOURNAL.

## F5 — Proxy de grounding OpenAI-compatible (MEJORAS §6, fases G1–G4)
- G1: contrato `POST /v1/chat/completions` con bloque `rag` + client cloud
  OpenAI-compatible (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, cabeceras extra
  configurables p. ej. `X-Account-Id`); retrieval con HybridRetriever sobre los
  stores configurados; Bearer API key propia del proxy.
- G2: grounding `strict` (default: responder solo con contexto; sin soporte →
  "no hay información en el sistema" + candidatos) y `hybrid`; bloques de
  contexto numerados con el texto íntegro de la unidad + metadatos; parseo de
  citas → `grounding.sources[]` (sin citas → `applied: false`).
- G3: streaming SSE — `grounding` viaja en el primer chunk; testearlo.
- G4: tests (mock LLM + store de test), docs y ejemplos (curl + SDK OpenAI).
- **Gates:** (1) respuesta con ≥1 fuente contra un LLM cloud configurado;
  (2) pregunta fuera de corpus → honesty sin fuentes inventadas;
  (3) cliente SDK OpenAI estándar funciona sin cambios de código;
  (4) TTFB <2 s y total <20 s en consulta simple (medido en JOURNAL).

## Cierre del ciclo
- Suite completa verde (local + CI), CHANGELOG 0.7.0, JOURNAL.md completo.
- Sección "Evidencia de implementación" añadida al final de
  `MEJORAS_MINICS.md` (sin editar el plan). Commit final + push.
- NO tocar: `dist/`, `build/`, `uv.lock` salvo que una fase lo exija (anotarlo).
- NO lanzar servicios de lab ajenos; el gate (1) de F5 usa un LLM cloud
  configurable — si no hay credenciales en el entorno, se documenta el curl de
  verificación y se deja el test con el LLM mock, anotándolo en JOURNAL.
