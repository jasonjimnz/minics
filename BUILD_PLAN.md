# BUILD_PLAN — Ciclo MiniCS 0.8.0: observabilidad + semver público + cache

Base: release 0.7.0 (F0-F5 del ciclo anterior: eval, multi-store, jerárquico,
contextual, incremental, proxy grounding — 107 tests; gate cloud verificado
contra NAN). Plan de referencia: `MEJORAS_MINICS.md` §7/§8/§9 (NO se edita
salvo añadir la sección de evidencia al final al cierre). Reglas y entorno:
`DESIGN.md` (sección "Ciclo siguiente: 0.8.0").

Reglas duras:
- **Solo adiciones**: `minics.rag`, `minics.eval`, `minics.proxy` (y todo lo
  público de 0.7.0) siguen funcionando idénticos — lt-app pinnea v0.6.0 y debe
  seguir siendo compatible. Semver: 0.7.0 → **0.8.0** (minor, aditivo).
- Core sin dependencias de terceros obligatorias nuevas: OTel es opcional
  (import guardado; off por defecto); cache con stdlib.
- Tests: `env -u PYTHONPATH .venv/bin/python -m pytest -q` verde en cada cierre.
- Commits pequeños por fase a Gitea `jason/minics` (main); push a GitHub
  `jasonjimnz/minics` SOLO al cierre (F3) + tag. JOURNAL.md con evidencias
  medidas.

## F0 — Observabilidad embebida (MEJORAS §7)
- Spans OTel sobre el pipeline: retrieval por canal, fusión, rerank (con motivo
  de degradación si aplica) y generación (proxy); attributes: n_candidatos, k,
  pesos por canal, latencias, motivo de degradación (los conteos ya existen en
  diagnostics de 0.6.0/0.7.0 — mapear, no duplicar).
- Export OTLP standard a Phoenix (lab, `:6006`) vía env
  (`OTEL_EXPORTER_OTLP_ENDPOINT`/`OTEL_SERVICE_NAME`); **off por defecto** —
  sin env, cero overhead medible y cero import de paquete OTel.
- API: `minics.otel.attach_tracing()` o equivalente declarativo (decisiones de
  diseño propias, documentadas en `docs/observability.md`).
- **Gate:** una query completa (retrieval 2+ canales + fusión + rerank) muestra
  la jerarquía completa de spans en Phoenix — verificar vía API de trazas de
  Phoenix (`:6006`), no navegador: el trace tiene los spans padre-hijo con los
  attributes requeridos. Test unitario con exporter in-mem (sin Phoenix).
  Suite verde + commit.

## F1 — Semver público + deprecaciones (MEJORAS §8)
- API pública declarada por módulo: `minics.rag`, `minics.eval`, `minics.proxy`
  (exports en `__init__` documentados como públicos; el resto explícitamente
  interno con aviso en el docstring).
- Mecanismo de deprecación: `DeprecationWarning` con mensaje de migración y
  versión de remoción (regla: aviso ≥2 minors antes de quitar nada).
- `CHANGELOG.md` con guías de migración por minor (0.6.0→0.7.0 ya tiene
  entrada; añadir patrón de sección reutilizable).
- **Test de compatibilidad contra el minor anterior**: suite que fija la
  superficie pública de 0.7.0 (imports, firmas, comportamiento de contrato —
  p. ej. `fuse_hit_lists`, `EvalSuite`, `create_proxy_app`/run_proxy,
  `contextualize_units`, VectorStore) y la verifica contra el código actual;
  `tools/check_compat.py` que, si es posible, instala 0.7.0 en un venv
  efímero y compara la superficie (si no es factible en el entorno, el test de
  superficie cubre el gate y se documenta). Integrar en CI (workflow pytest —
  el repo solo tiene CI de docs hoy).
- **Gate:** suite de compatibilidad verde; docs de la API pública
  (`docs/api.md` o equivalente) commit. Suite verde + commit.

## F2 — Cache semántica (MEJORAS §9)
- `SemanticCache` en el proxy (y usable desde la librería): clave =
  hash(query + collection + top_k + grounding + **versión del índice**); TTL
  configurable (env/config); invalidación al cambiar el índice (subir la
  versión de índice → claves viejas no sirven).
- Integración: hit → respuesta cacheada con la metadata de grounding
  original (marcar `cached: true` en el bloque `minics`/`grounding`);
  streaming coherente (el chunk inicial cacheado lleva el grounding).
- **Gate:** segunda query idéntica <50 ms (medido, no estimado); test de
  frescura: índice con una unidad nueva → no se sirve el contexto del índice
  anterior. Suite verde + commit.

## F3 — Release 0.8.0 + sync a GitHub
- Versión 0.8.0 (`pyproject.toml`, `__init__.py`), `CHANGELOG.md` 0.8.0,
  JOURNAL.md completo, sección "Evidencia de implementación (0.7.0 → 0.8.0)"
  añadida al final de `MEJORAS_MINICS.md` (sin editar el plan).
- Suite completa verde (local); CI (docs + pytest) verde tras el push.
- Push a GitHub `jasonjimnz/minics` (main) + tag `v0.8.0` — HEAD local ==
  GitHub. Informe final: gates por fase, métricas, compatibilidad 0.7.0
  verificada.
