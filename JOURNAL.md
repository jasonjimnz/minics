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
