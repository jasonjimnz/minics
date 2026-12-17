# Observability (embedded OpenTelemetry)

MiniCS embeds **opt-in OTel tracing** over the retrieval pipeline and the proxy.
It maps the retrieval **diagnostics that already exist** (0.6.0/0.7.0: per-channel
hit counts, ranked channel lists, rerank applied/reason, fusion counters) into
`parent → child` spans and exports them to any OTLP backend — the lab's Phoenix
(`:6006` UI/API, OTLP ingest) works out of the box.

**Off by default.** No OTel package is imported — and no span is recorded —
unless tracing is explicitly enabled by environment.

---

## 1. Quick start

### With Phoenix (lab)

Phoenix 22 routes spans to projects by the resource attribute
`openinference.project.name`; MiniCS sets it together with `service.name`.
Phoenix exposes OTLP/HTTP on its UI port (`http://localhost:6006/v1/traces`) and
OTLP gRPC on `:4317`.

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf   # Phoenix OTLP/HTTP on :6006
export OTEL_SERVICE_NAME=minics                    # service.name (and default project)
export PHOENIX_PROJECT_NAME=minics                 # optional: explicit Phoenix project
export PHOENIX_OTEL_AUTH="Bearer <token>"          # optional: authorization header
```

The proxy attaches tracing automatically on app creation when the env is set:

```bash
minics proxy --port 8766
```

Programmatic (library / retriever):

```python
from minics.otel import attach_tracing, detach_tracing

attach_tracing()                 # reads the OTEL_* / PHOENIX_* env vars
...                              # run retrievals / proxy requests
detach_tracing()                 # flushes and shuts the provider down
```

### Any other OTLP backend (gRPC, default)

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4317
export OTEL_SERVICE_NAME=minics
```

`OTEL_EXPORTER_OTLP_PROTOCOL` selects the exporter: `grpc` (default) or
`http/protobuf` (HTTP endpoint gets `/v1/traces` appended automatically).

---

## 2. Environment variables

| Variable | Meaning |
| --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | OTLP endpoint. **Presence enables tracing.** Without it MiniCS never imports `opentelemetry`. |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | Per-signal override (wins over the generic one). |
| `OTEL_EXPORTER_OTLP_PROTOCOL` / `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` | `grpc` (default) or `http/protobuf`. |
| `OTEL_SERVICE_NAME` | `service.name` resource attribute (default `minics`); also the default Phoenix project. |
| `PHOENIX_PROJECT_NAME` / `PHOENIX_PROJECT` | Phoenix project (`openinference.project.name` resource attribute). Falls back to the service name. |
| `OTEL_EXPORTER_OTLP_HEADERS` / `OTEL_EXPORTER_OTLP_TRACES_HEADERS` | Extra exporter headers as `k=v,k2=v2`. |
| `PHOENIX_OTEL_AUTH` | Lab convenience: used verbatim as the `authorization` header when no explicit authorization header is set. Used by both the OTLP exporter and Phoenix's REST API. |
| `OTEL_EXPORTER_OTLP_TIMEOUT` | Exporter timeout in milliseconds (default `10000`). |
| `OTEL_SDK_DISABLED=true` | Standard kill switch — forces tracing off even if an endpoint is configured. |
| `OTEL_TRACES_EXPORTER=none` | Standard switch — disables the OTLP trace exporter. |

Optional packages: `opentelemetry-sdk` + one exporter
(`opentelemetry-exporter-otlp-proto-grpc` or
`opentelemetry-exporter-otlp-proto-http`). They are **not** core dependencies:
`minics` runs unchanged without them, and `attach_tracing()` logs a warning and
returns `None` if the requested exporter is missing.

---

## 3. Span hierarchy

One retrieval query (`HybridRetriever.retrieve`, including the proxy path):

```
minics.proxy.chat_completion              (proxy requests only)
├── minics.proxy.retrieval                (proxy retrieval wrapper; mirrors diagnostics)
│   └── minics.retrieval.retrieve         (retrieval root)
│       ├── minics.retrieval.channel.vector
│       ├── minics.retrieval.channel.graph
│       ├── minics.retrieval.fusion
│       └── minics.retrieval.rerank
└── minics.proxy.generation               (upstream LLM call; streaming covered end-to-end)
```

With FastAPI's own instrumentation active (it is in recent FastAPI versions when
a global tracer provider is registered) the HTTP server spans appear above
`minics.proxy.chat_completion` automatically.

### Attributes (mapped from existing diagnostics/config)

| Span | Attributes |
| --- | --- |
| `minics.retrieval.retrieve` | `retrieval.k`, `retrieval.candidates`, `retrieval.rrf_k`, `retrieval.weights.vector`, `retrieval.weights.graph`, `retrieval.use_rag`, `retrieval.use_graph`, `retrieval.collection`, `retrieval.query_length`, `retrieval.rerank.requested`, `retrieval.channels` (e.g. `vector,graph`), `retrieval.n_candidates.vector`, `retrieval.n_candidates.graph`, `retrieval.n_fused`, `retrieval.rerank.applied`, `retrieval.rerank.reason`, `retrieval.latency_ms` |
| `minics.retrieval.channel.vector` / `.graph` | `channel`, `n_candidates`, `limit`, `allowed_documents`, `latency_ms`, `degraded`, `reason` (degradation cause: embedding/vector error, graph unavailable, …) |
| `minics.retrieval.fusion` | `channels`, `rrf_k`, `weights.vector`, `weights.graph`, `input.vector`, `input.graph`, `output_candidates`, `latency_ms` |
| `minics.retrieval.rerank` | `rerank.applied`, `rerank.reason` (degradation reason when not applied: `disabled`, `disabled_by_request`, endpoint error…), `rerank.pool`, `rerank.pool_configured`, `rerank.top_k`, `rerank.input_candidates`, `rerank.output_candidates`, `rerank.latency_ms`, `rerank.requested` |
| `minics.proxy.chat_completion` | `proxy.contract` (`rag`\|`minics`), `proxy.endpoint`, `request.model`, `request.stream`, `grounding.mode`, `grounding.applied`, `grounding.sources_count`, `grounding.context_tokens`, `retrieval.top_k`, `retrieval.collection`, `generation.model`, `http.status_code`, `proxy.latency_ms` |
| `minics.proxy.retrieval` | `retrieval.latency_ms`, `retrieval.n_fused`, `retrieval.n_candidates.vector`, `retrieval.n_candidates.graph`, `retrieval.channels`, `retrieval.rerank.applied`, `retrieval.rerank.reason`, `retrieval.n_candidates`, `retrieval.reason` |
| `minics.proxy.generation` | `generation.model`, `generation.stream`, `generation.status` (`ok`\|`error`), `generation.error`, `generation.latency_ms`, and for streaming `generation.ttfb_ms`, `generation.chunks` |

Failures mark the affected span **ERROR** (`error=true`, `error.message`,
exception event) and still return the same HTTP responses as before (502 on
LLM failure, graceful retrieval degradation).

When tracing is active the proxy also adds `minics.trace_id` to the response
metadata so a response can be traced back in Phoenix. This field is absent when
tracing is off (backward compatible).

---

## 4. Off-by-default guarantees (measured)

Guaranteed by `tests/test_observability.py` (run in a subprocess with the
`OTEL_*` / `PHOENIX_*` env cleared):

- importing `minics`, `minics.rag`, `minics.eval`, `minics.otel` leaves **0**
  `opentelemetry*` modules in `sys.modules`; importing `minics.proxy.app` adds
  **0** new OTel modules (recent FastAPI versions may import OTel themselves —
  MiniCS code does not);
- `tracing_enabled()` is `False`, `attach_tracing()` returns `None` without
  touching the SDK, `current_trace_id()` is `""`, `current_span()` is `None`;
- `span()` is a no-op context manager yielding `None`; measured overhead
  **≈ 0.5 µs per span** (0.498 µs/span over 50 000 iterations in the gate run);
- every span-producing call is wrapped so telemetry errors never break
  retrieval or the proxy.

---

## 5. Verification

### Unit tests (no Phoenix)

`tests/test_observability.py` uses an `InMemorySpanExporter` and asserts:

- the complete parent-child hierarchy for a 2-channel + fusion + rerank query;
- attributes mapped from the real `result.diagnostics` values;
- degradation reasons (rerank endpoint failure, vector embedding failure with
  graph fallback) land on the rerank/channel spans;
- proxy generation spans for non-streaming success, upstream failure (ERROR
  status + 502) and SSE streaming (generation span covers the whole stream,
  `generation.ttfb_ms` / `generation.chunks`).

### Phoenix gate (traces API, not the browser)

`tools/verify_otel_phoenix.py` runs a complete query through the grounding
proxy (2 retrieval channels + fusion + rerank + generation), flushes OTLP, then
reads the trace back from Phoenix's REST API
(`GET /v1/projects/<project>/spans`) and asserts the parent-child links and the
required attributes. `tests/test_observability.py::test_phoenix_gate_optional`
runs it automatically when `PHOENIX_OTEL_AUTH`/`PHOENIX_API_KEY` is present and
Phoenix answers, and skips with an explicit reason otherwise (e.g. CI).

```bash
export PHOENIX_OTEL_AUTH="Bearer <token>"
.venv/bin/python tools/verify_otel_phoenix.py          # human summary
.venv/bin/python tools/verify_otel_phoenix.py --json   # evidence JSON (last line)
```

Gate evidence (measured, 2026-12-17, Phoenix :6006):

- project `minics-gate-…`, **11 spans** in one trace, trace id
  `951760e6ac30f769a749ba1b1d56b35a`;
- hierarchy verified via API: `POST /v1/chat/completions` → `fastapi.endpoint`
  → `minics.proxy.chat_completion` → {`minics.proxy.retrieval` →
  `minics.retrieval.retrieve` → (`channel.vector`, `channel.graph`, `fusion`,
  `rerank`), `minics.proxy.generation`};
- attributes observed on the Phoenix trace: `retrieval.k=4`,
  `retrieval.rerank.applied=true`, `retrieval.n_fused=3`,
  `channel.vector.n_candidates=3`, `channel.graph.n_candidates=2`,
  `fusion.channels="vector,graph"`, `fusion.rrf_k=60`,
  `fusion.weights.vector=1.0`, `fusion.weights.graph=1.0`,
  `rerank.rerank.applied=true` / `rerank.pool=8`, `grounding.applied=true`,
  `grounding.sources_count=1`, `grounding.context_tokens=292`,
  `generation.status="ok"`;
- export → Phoenix API verification round-trip: **≈ 1.3 s** (`verify_ms`).

---

## 6. Design notes

- `minics.otel` is a tiny façade over the OTel API/SDK: all OTel imports happen
  inside `attach_tracing()` / span helpers that only run when a tracer is
  attached. The module itself uses only the standard library.
- Spans are attached to the *existing* diagnostics instead of re-instrumenting
  each stage with new counters: `diagnostics["vector_hits"]`,
  `["graph_hits"]`, `["fused"]`, `["channels"]`, `["rerank"]`,
  `["rerank_reason"]` are the single source of truth for both the eval harness
  and the spans.
- Env-driven OTLP export uses `BatchSpanProcessor` (off the request path);
  tests/embedders passing an explicit `exporter`/`tracer_provider` default to a
  synchronous `SimpleSpanProcessor`.
- `attach_tracing()` is idempotent for the same resolved configuration
  (protocol, service, project, endpoint, headers), so calling `create_proxy_app`
  after an explicit `attach_tracing()` reuses the provider instead of creating a
  second one.
- `span(..., parent=span_obj)` allows attaching children to an explicit parent
  when context variables do not survive (SSE streaming responses generated after
  the route returns).
