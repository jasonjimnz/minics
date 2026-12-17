# Evaluation harness (`minics.eval`)

MiniCS ships an embedded, dependency-free evaluation harness so retrieval and
grounding quality is **measured**, not guessed. It turns golden queries (with
their evidence spans) into a reproducible JSON report, snapshots baselines and
fails regressions with a gate.

```python
from minics.eval import (
    EvalSuite, GoldenQuery, GoldenSpan, EvalReport,
    save_baseline, load_baseline, check_regression, compare_reports,
)
```

---

## 1. Golden queries and spans

A **golden span** identifies the evidence a query must retrieve. Three
interchangeable forms:

| Form | Fields | Matching |
| --- | --- | --- |
| Unit + document | `unit="art. 68"`, `doc_id=1` (or document title) | Hit's `unit`/heading equals `art. 68` (normalised: accents, `Artículo`→`art`, trailing titles) and document matches. |
| Unit id | `unit_id="doc-1-chunk-5"` | Exact `chunk_id`/`id` equality. |
| Offsets | `start=100`, `end=180` | The hit's `start_offset..end_offset` (same document) contains the span. |

```python
golden = [
    GoldenQuery(
        id="q-prescripcion",
        query="prescripción de la deuda tributaria a los cuatro años",
        spans=[GoldenSpan(unit="art. 68", doc_id=1)],
    ),
    GoldenQuery(
        id="q-fuera",
        query="tipo de cambio del yen digital en Marte",
        out_of_corpus=True,          # honesty question
    ),
]
```

Golden queries and spans can also be plain dicts (`{"id", "query", "spans":
[{"unit", "doc_id"} | {"unit_id"} | {"start", "end"}], "out_of_corpus"}`) —
the same shape the MCP tool `eval_run` accepts.

## 2. Running a suite

`EvalSuite(golden, retriever, k=5, suite_name="default")` accepts any
MiniCS-shaped retriever:

- an object with `retrieve(query, top_k=k)` — e.g. `ctx.retriever`
  (`HybridRetriever`) returning a `RetrievalResult`,
- a plain callable `retriever(query, top_k=k)` returning a `RetrievalResult`,
  a dict with `chunks`/`citations`/`answer`/`grounding`, or a list of hit dicts,
- a generator yielding hits (then **TTFB** is measured to the first hit).

```python
report = EvalSuite(golden, ctx.retriever, k=5, suite_name="my-suite").run()
print(report.metrics)
print(report.to_json())
```

### Metrics (`EvalReport.metrics`)

| Metric | Meaning |
| --- | --- |
| `recall_at_k` | Mean fraction of golden spans covered in the top-k (queries with spans). |
| `precision_at_k` | Mean covered spans / retrieved hits. |
| `valid_citation_rate` | Valid citations / total citations (a citation is valid when its `ref` is a returned hit id or a known ref; out-of-corpus queries never have valid citations). |
| `honesty_rate` | Share of out-of-corpus queries answered honestly: no citations, no `[n]` marks in the answer, `grounded != True`, no golden span hit. |
| `context_tokens_mean` | Mean estimated tokens (`estimate_tokens`) of the retrieved hit texts. |
| `ttfb_ms_mean` / `total_ms_mean` / `ttfb_ms_p95` / `total_ms_p95` | Measured latency (`time.perf_counter`); separated from quality metrics. |

Per-query rows (`report.queries[]`) carry the same fields plus `returned_ids`,
`covered_spans`, `golden_spans`, `honest` and `citations_valid`.

### Report JSON and reproducibility

- `report.to_json()` / `EvalReport.from_dict(json)` — lossless round-trip.
- `report.stable_metrics()` / `report.stable_json()` — quality metrics only
  (timings excluded), deterministic across runs.
- `snapshot_baseline(path=None, runs=2)` runs the suite N times and verifies
  the quality delta is **0** (`BaselineSnapshot(report, runs, delta)`); pass a
  path to persist the baseline.
- `compare_reports(current, reference)` → per-metric deltas.
- `check_regression(report, baseline, tolerance=0.0)` → `GateResult(passed,
  regressions, deltas, …)`: any quality metric dropping more than `tolerance`
  below the baseline fails the gate.

```python
snapshot = EvalSuite(golden, ctx.retriever, k=5).snapshot_baseline("baseline.json", runs=2)
assert snapshot.delta == 0.0

gate = check_regression(
    EvalSuite(golden, ctx.retriever, k=5).run(),
    load_baseline("baseline.json"),
    tolerance=0.0,
)
assert gate.passed, gate.regressions
```

`save_baseline(report, path)` / `load_baseline(path)` store and read the JSON
report (quality metrics + queries).

## 3. Measuring the pipeline in practice

- **Precept-level quality** (hierarchical chunking): golden spans by
  `unit`/offsets; the 0.7.0 cycle measured flat vs hierarchical Recall@5 on a
  mini legal corpus (reported in `JOURNAL.md`).
- **Contextual chunking / incremental indexing**: run the suite before/after
  `ctx.indexer.contextualize_document(...)` or after adding documents; compare
  with `check_regression`.
- **Proxy grounding / honesty**: point the suite at a callable that posts to
  `/v1/chat/completions` and returns the response JSON — `out_of_corpus` queries
  measure `honesty_rate`, and the grounding sources measure the citation rate.
- **CI / MCP**: the MCP tool `eval_run` runs the same `EvalSuite` in-process
  (`docs/mcp.md`).

## 4. Public API

`minics.eval` is a declared public API (semver, additions only — see
`docs/public-api.md`): `EvalSuite`, `EvalReport`, `QueryMetrics`,
`GoldenQuery`, `GoldenSpan`, `BaselineSnapshot`, `GateResult`, `CompareResult`,
`check_regression`, `compare_reports`, `save_baseline`, `load_baseline`,
`normalize_unit`, `units_match`, `hit_unit_label`, `coerce_golden`,
`QUALITY_METRICS`, `TIMING_METRICS`. Submodules: `minics.eval.golden`,
`minics.eval.report`, `minics.eval.suite`.
