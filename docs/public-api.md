# Public API & semver policy

MiniCS follows **Semantic Versioning** for its Python library surface: within a
minor series (``0.8.x``) releases only **add**; breaking changes require a new
minor with a deprecation window of at least **two minor releases** (and in
practice a major bump).

The declared public API is the content of ``__all__`` in these packages:

| Package | Declared public surface |
| --- | --- |
| ``minics.rag`` | ``HybridRetriever``, ``RetrievalResult``, ``RetrievedChunk``, ``build_grounding_block``, ``fuse_hit_lists``, ``reciprocal_rank_fusion``, ``normalise``, ``Chunk``, ``Hierarchy``, ``split_markdown``, ``split_hierarchical``, ``split_text``, ``estimate_tokens``, ``precept_label``, ``VectorStore``, ``VectorStoreError``, ``DEFAULT_COLLECTION`` |
| ``minics.eval`` | ``EvalSuite``, ``EvalReport``, ``QueryMetrics``, ``GoldenQuery``, ``GoldenSpan``, ``BaselineSnapshot``, ``GateResult``, ``CompareResult``, ``check_regression``, ``compare_reports``, ``save_baseline``, ``load_baseline``, ``normalize_unit``, ``units_match``, ``hit_unit_label``, ``coerce_golden``, ``QUALITY_METRICS``, ``TIMING_METRICS`` |
| ``minics.proxy`` | ``create_proxy_app``, ``run_proxy``, ``ChatCompletionRequest``, ``ChatMessage``, ``MinicsOptions``, ``RagOptions``, ``ModelObject``, ``ModelListResponse`` |
| ``minics.otel`` *(0.8.0)* | ``attach_tracing``, ``detach_tracing``, ``tracing_enabled``, ``is_active``, ``force_flush``, ``span``, ``set_attributes``, ``current_span``, ``current_trace_id``, ``mark_error``, ``otel_endpoint``, ``otel_service_name``, ``otel_headers``, ``otel_protocol``, ``otel_project_name`` |
| ``minics.cache`` *(0.8.0)* | ``SemanticCache``, ``normalize_query`` |
| ``minics.mcp_server`` *(0.9.0)* | ``MCP_TOOL_NAMES``, ``McpUnavailableError``, ``import_server_class``, ``build_mcp_server``, ``serve`` and the ``tool_*`` functions (``tool_retrieve``, ``tool_documents_import``, ``tool_documents_list``, ``tool_documents_index``, ``tool_datasets_list``, ``tool_datasets_create``, ``tool_entries_list``, ``tool_proxy_chat_completions``, ``tool_eval_run``, ``tool_skills_list``) |
| ``minics.autoconfig`` *(0.9.0)* | ``AutoconfigChange``, ``ENTRY_NAME``, ``autoconfig``, ``build_mcp_entry``, ``resolve_minics_command`` |
| ``minics.deprecation`` *(0.8.0)* | ``deprecated``, ``warn_deprecated``, ``deprecation_message``, ``validate_deprecation_window`` |

Submodules under ``minics.rag.*``, ``minics.eval.*`` and ``minics.proxy.*`` are
importable for advanced use and their **existing** symbols/signatures are also
frozen by the compatibility suite (``tests/compat/surface_0_7_0.json``), but new
code should import from the declared packages above.

Everything else in the repository (``minics.core``, ``minics.services``,
``minics.server``, ``minics.llm``, ``minics.documents``, ``minics.domain``,
``minics.cli``, ``minics.rag.graph``, internal helpers) is **internal**: it may
change between minor releases without a deprecation cycle. They are documented
in the developer docs and are not part of the stability promise.

---

## 1. Additive-only guarantees (0.7.0 → 0.8.0)

The 0.8.0 cycle added, without changing anything that existed in 0.7.0:

- `minics.otel` (opt-in tracing, off by default, zero OTel import when off);
  new spans/attributes are additive and telemetry never changes retrieval or
  proxy responses (the only new response field is `minics.trace_id`, present
  only while tracing is active);
- `minics.deprecation` (deprecation helpers);
- `minics.proxy.__init__` re-exports (`from minics.proxy import
  create_proxy_app, run_proxy, …` now works; the modules were already
  importable);
- `minics.cache.SemanticCache` + optional proxy response-caching (off by
  default; enabled by config/env), response/streaming fields `cached`;
- optional `HybridRetriever.retrieve(..., use_rerank=…, collection=…)` keyword
  arguments with defaults, `VectorStore.all_ids()/embeddings()`, etc.

### 0.8.0 → 0.9.0 (additive)

The 0.9.0 cycle adds, without changing anything from 0.8.0:

- `minics.mcp_server` (optional `mcp` extra — importing it never imports `mcp`)
  and `minics.autoconfig` (agent MCP config detection/editing);
- the `minics mcp` CLI subcommand and the 13th bundled skill (`minics-mcp`);
- documentation pages (`docs/eval.md`, `docs/cache.md`, `docs/mcp.md`,
  `docs/observability.md`, `docs/public-api.md`, `docs/migration-stores.md`)
  and a docs-coverage test suite;
- the optional extras `mcp` (`mcp>=1.0`) and docs/test deps in `dev`.

Backward-compatibility with **0.6.0** is preserved as well (lt-app pins v0.6.0):
the 0.7.0/0.8.0 additions never altered existing signatures or defaults;
`tests/test_compat_0_7_0.py` plus the frozen 0.7.0 surface lock the contract.

## 2. Deprecation policy

- Every deprecated symbol emits a `DeprecationWarning` whose message contains
  the symbol name, `since <version>`, `removed in <version>` and the migration
  target (`Use <alternative> instead.`).
- **Minimum window: two minor releases.** Deprecating in `0.8.0` means removal
  cannot be earlier than `0.10.0`. `minics.deprecation.validate_deprecation_window`
  enforces it at decoration time (`ValueError` if violated).
- Removal is announced in `CHANGELOG.md` (breaking-change section) and in the
  deprecation message.

```python
from minics.deprecation import deprecated

@deprecated(
    since="0.8.0",
    removed_in="0.10.0",
    alternative="minics.rag.HybridRetriever",
    reason="replaced by the multi-channel retriever",
)
def legacy_retrieve(...): ...
```

Classes can be decorated too: `isinstance()` keeps working and the warning is
emitted on instantiation.

## 3. Compatibility testing

`tests/compat/surface_0_7_0.json` is the frozen public surface of **0.7.0**
(modules, `__all__`, symbols, kinds, signatures with defaults, class methods and
pydantic model fields, constants), generated from git tag `v0.7.0`:

```bash
python tools/check_compat.py --write    # regenerate from the v0.7.0 tag
python tools/check_compat.py            # compare current tree vs v0.7.0 + frozen snapshot
python tools/check_compat.py --json     # machine-readable evidence (last stdout line)
python tools/check_compat.py --frozen-only   # no git extraction (shallow clones)
```

The check extracts `src/` from the tag into a temporary directory and imports it
in an isolated subprocess (`PYTHONPATH=<tmp>/src`, same interpreter) — no
virtualenv is needed. If the tag is unavailable (shallow clone) it falls back to
the frozen snapshot and notes it. Rule:

- every 0.7.0 module/symbol/method/field/parameter must still exist with the
  same kind;
- parameter kinds and defaults are preserved; new parameters must be optional
  (defaulted or `*args`/`**kwargs`);
- constants keep their type and value;
- new modules/symbols/methods/parameters are reported as **additions** (allowed).

`tests/test_compat_0_7_0.py` complements the surface diff with runtime behaviour
contracts: `fuse_hit_lists` RRF math, chunking (`split_markdown` /
`split_hierarchical`), `VectorStore` contract, `HybridRetriever` diagnostics
keys, `contextualize_units`, `EvalSuite` metrics/JSON, and the legacy proxy
request shape (`minics` block, streaming metadata on the first chunk).

CI (`.github/workflows/tests.yml`) runs the full pytest suite and
`python tools/check_compat.py` on every push/PR with `fetch-depth: 0` so the tag
is available.

## 4. CHANGELOG migration guides

Each minor release entry in `CHANGELOG.md` uses a reusable section pattern:

```markdown
## [x.y.0] — YYYY-MM-DD
### Added
### Changed
### Deprecated            (symbol → since → removal version → alternative)
### Migration guide (prev → x.y.0)
```

The **Migration guide** section is required whenever a release changes or
deprecates anything: it lists each affected symbol and the exact call/signature
to move to. Additive-only releases still include the section stating that no
code changes are required.

## 5. Checking the surface from Python

```python
import minics.rag as rag

assert "fuse_hit_lists" in rag.__all__
```
