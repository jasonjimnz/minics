"""F0 — embedded OpenTelemetry observability (MEJORAS §7).

Off by default: no ``OTEL_EXPORTER_OTLP_ENDPOINT`` → no OTel package import and
no-op spans.  When enabled, the retrieval pipeline emits a span hierarchy
(retrieval → per-channel → fusion → rerank) with attributes mapped from the
existing 0.6/0.7 diagnostics (never duplicated) and the proxy adds generation
spans.  Unit tests use an in-memory exporter; the Phoenix gate is verified via
Phoenix's traces API (``tools/verify_otel_phoenix.py``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest


# ---------------------------------------------------------------------------
# env parsing / off-by-default guarantees
# ---------------------------------------------------------------------------
def test_otel_env_settings_parse(monkeypatch):
    from minics import otel

    for var in (
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_SERVICE_NAME",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "PHOENIX_OTEL_AUTH",
        "OTEL_SDK_DISABLED",
        "OTEL_TRACES_EXPORTER",
    ):
        monkeypatch.delenv(var, raising=False)
    assert otel.tracing_enabled() is False
    assert otel.otel_endpoint() == ""
    assert otel.otel_service_name() == "minics"
    assert otel.otel_headers() == {}

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "minics-lab")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-tenant=lab,x-extra=1")
    monkeypatch.setenv("PHOENIX_OTEL_AUTH", "Bearer secret-token")
    assert otel.tracing_enabled() is True
    assert otel.otel_endpoint() == "http://localhost:4317"
    assert otel.otel_service_name() == "minics-lab"
    headers = otel.otel_headers()
    assert headers["x-tenant"] == "lab" and headers["x-extra"] == "1"
    # PHOENIX_OTEL_AUTH is the lab convenience fallback for the authorization header
    assert headers["authorization"] == "Bearer secret-token"

    # protocol + Phoenix project routing (openinference.project.name)
    assert otel.otel_protocol() == "grpc"
    assert otel.otel_project_name() == "minics-lab"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    assert otel.otel_protocol() == "http"
    monkeypatch.setenv("PHOENIX_PROJECT_NAME", "minics-rag")
    assert otel.otel_project_name() == "minics-rag"

    # standard kill switch
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert otel.tracing_enabled() is False


def test_disabled_by_default_no_otel_import_and_noop_overhead(tmp_path):
    """Without env config: zero OTel import and no-op spans with negligible cost."""
    script = r"""
import sys, time
import minics, minics.rag, minics.eval, minics.otel
from minics import otel

assert otel.tracing_enabled() is False
assert otel.attach_tracing() is None
assert otel.is_active() is False
assert otel.current_trace_id() == ""
assert otel.current_span() is None

def work():
    with otel.span("minics.noop", {"a": 1}) as sp:
        assert sp is None
        pass

for _ in range(1000):
    work()

iterations = 20000
t0 = time.perf_counter()
for _ in range(iterations):
    with otel.span("minics.noop", {"retrieval.k": 8}) as sp:
        pass
with_span = time.perf_counter() - t0
t0 = time.perf_counter()
for _ in range(iterations):
    pass
baseline = time.perf_counter() - t0
per_span_us = (with_span - baseline) / iterations * 1e6
leaked = sorted(m for m in sys.modules if m == "opentelemetry" or m.startswith("opentelemetry."))
print("PER_SPAN_US", round(per_span_us, 3))
print("OTEL_MODULES", len(leaked))
assert not leaked, leaked

# The proxy module must not add OTel imports when tracing is off either (recent
# FastAPI versions may import opentelemetry themselves; MiniCS code must not).
import fastapi  # noqa: F401
before = {m for m in sys.modules if m == "opentelemetry" or m.startswith("opentelemetry.")}
import minics.proxy.app  # noqa: F401
after = {m for m in sys.modules if m == "opentelemetry" or m.startswith("opentelemetry.")}
added = sorted(after - before)
print("PROXY_ADDED_OTEL_MODULES", len(added))
assert not added, added
"""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("OTEL_", "PHOENIX_"))
    }
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    per_span_line = next(
        line for line in result.stdout.splitlines() if line.startswith("PER_SPAN_US")
    )
    per_span = float(per_span_line.split()[1])
    assert "OTEL_MODULES 0" in result.stdout
    assert "PROXY_ADDED_OTEL_MODULES 0" in result.stdout
    assert per_span < 50.0  # measured no-op span overhead per call (µs)


# ---------------------------------------------------------------------------
# in-memory exporter fixtures
# ---------------------------------------------------------------------------
@pytest.fixture()
def otel_exporter():
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from minics import otel

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    otel.detach_tracing()
    tracer = otel.attach_tracing(tracer_provider=provider, service_name="minics-test")
    assert tracer is not None
    assert otel.is_active() is True
    yield exporter
    otel.detach_tracing()
    provider.shutdown()


def _spans_by_name(exporter) -> dict[str, list]:
    out: dict[str, list] = {}
    for span in exporter.get_finished_spans():
        out.setdefault(span.name, []).append(span)
    return out


def _one(spans, name):
    matches = spans.get(name) or []
    assert matches, f"missing span {name!r}; got {sorted(spans)}"
    return matches[-1]


# ---------------------------------------------------------------------------
# retrieval span hierarchy (2+ channels + fusion + rerank)
# ---------------------------------------------------------------------------
def _indexed_retrieval_ctx(ctx, monkeypatch, *, rerank_ok: bool = True):
    import minics.rag.retriever as retriever_module
    from minics.rag.retriever import RetrievedChunk  # noqa: F401 - imported for clarity

    ctx.update_config(
        {
            "retrieval": {
                "rerank": {
                    "enabled": True,
                    "model": "mock-reranker",
                    "base_url": "http://127.0.0.1:1",
                    "pool": 8,
                }
            }
        }
    )
    captured: list = []

    def fake_rerank(query, texts, config=None, *, top_n=None, client=None):
        captured.append({"query": query, "n": len(texts), "top_n": top_n})
        ranked = [
            {"index": index, "score": max(0.0, 1.0 - index * 0.1)}
            for index in range(len(texts))
        ]
        return ranked[:top_n] if top_n is not None else ranked

    if rerank_ok:
        monkeypatch.setattr(retriever_module, "rerank_docs", fake_rerank)
    else:
        from minics.llm.client import LLMError

        def failing_rerank(query, texts, config=None, **kwargs):
            raise LLMError("Rerank request failed (http://127.0.0.1:1/rerank): connection refused")

        monkeypatch.setattr(retriever_module, "rerank_docs", failing_rerank)

    document = ctx.documents.add_text(
        "# Ley 58/2003\n\n## Título II. La deuda tributaria\n\n"
        "Artículo 68. Prescripción de la deuda tributaria\n\n"
        "La deuda tributaria prescribe a los cuatro años desde la declaración.\n\n"
        "Artículo 115. Facultades de comprobación\n\n"
        "La administración podrá comprobar las obligaciones tributarias.",
        title="Ley 58/2003",
    )
    ctx.indexer.index_document(document.id)
    ctx.graph_indexer.index_document(document.id)
    return captured


def test_retrieval_spans_hierarchy_and_attributes_from_diagnostics(
    ctx, otel_exporter, monkeypatch
):
    _indexed_retrieval_ctx(ctx, monkeypatch)
    result = ctx.retriever.retrieve(
        "prescripción de la deuda tributaria a los cuatro años", top_k=3
    )
    assert result.diagnostics.get("rerank") is True
    assert "vector" in result.diagnostics["channels"]
    assert "graph" in result.diagnostics["channels"]

    spans = _spans_by_name(otel_exporter)
    root = _one(spans, "minics.retrieval.retrieve")
    vector = _one(spans, "minics.retrieval.channel.vector")
    graph = _one(spans, "minics.retrieval.channel.graph")
    fusion = _one(spans, "minics.retrieval.fusion")
    rerank = _one(spans, "minics.retrieval.rerank")

    # hierarchy: all spans share the trace and hang below the retrieval root
    trace_id = root.context.trace_id
    root_span_id = root.context.span_id
    assert root.parent is None
    for child in (vector, graph, fusion, rerank):
        assert child.context.trace_id == trace_id
        assert child.parent is not None and child.parent.span_id == root_span_id

    # attributes mapped from the existing diagnostics/config (not duplicated)
    attrs = dict(root.attributes)
    assert attrs["retrieval.k"] == 3
    assert attrs["retrieval.candidates"] == ctx.config.retrieval.candidates
    assert attrs["retrieval.rrf_k"] == ctx.config.retrieval.rrf_k
    assert attrs["retrieval.weights.vector"] == 1.0
    assert attrs["retrieval.weights.graph"] == 1.0
    assert attrs["retrieval.channels"] == "vector,graph"
    assert attrs["retrieval.n_candidates.vector"] == result.diagnostics["vector_hits"]
    assert attrs["retrieval.n_candidates.graph"] == result.diagnostics["graph_hits"]
    assert attrs["retrieval.n_fused"] == result.diagnostics["fused"]
    assert attrs["retrieval.rerank.applied"] is True
    assert attrs["retrieval.latency_ms"] >= 0
    assert attrs["retrieval.use_rag"] is True and attrs["retrieval.use_graph"] is True

    channel_vector_attrs = dict(vector.attributes)
    assert channel_vector_attrs["channel"] == "vector"
    assert channel_vector_attrs["n_candidates"] == result.diagnostics["vector_hits"]
    assert channel_vector_attrs["limit"] == ctx.config.retrieval.candidates
    assert channel_vector_attrs["degraded"] is False
    assert channel_vector_attrs["latency_ms"] >= 0

    channel_graph_attrs = dict(graph.attributes)
    assert channel_graph_attrs["channel"] == "graph"
    assert channel_graph_attrs["n_candidates"] == result.diagnostics["graph_hits"]
    assert channel_graph_attrs["degraded"] is False
    assert channel_graph_attrs["latency_ms"] >= 0

    fusion_attrs = dict(fusion.attributes)
    assert fusion_attrs["channels"] == "vector,graph"
    assert fusion_attrs["rrf_k"] == ctx.config.retrieval.rrf_k
    assert fusion_attrs["weights.vector"] == 1.0
    assert fusion_attrs["weights.graph"] == 1.0
    assert fusion_attrs["input.vector"] == result.diagnostics["vector_hits"]
    assert fusion_attrs["input.graph"] == result.diagnostics["graph_hits"]
    assert fusion_attrs["output_candidates"] >= result.diagnostics["fused"]
    assert fusion_attrs["latency_ms"] >= 0

    rerank_attrs = dict(rerank.attributes)
    assert rerank_attrs["rerank.applied"] is True
    assert rerank_attrs["rerank.pool"] == 8
    assert rerank_attrs["rerank.pool_configured"] == 8
    assert rerank_attrs["rerank.top_k"] == 3
    assert rerank_attrs["rerank.input_candidates"] >= 1
    assert rerank_attrs["rerank.latency_ms"] >= 0
    assert "reason" not in rerank_attrs or rerank_attrs["reason"] in ("", None)


def test_rerank_degradation_reason_in_span(ctx, otel_exporter, monkeypatch):
    _indexed_retrieval_ctx(ctx, monkeypatch, rerank_ok=False)
    result = ctx.retriever.retrieve("prescripción de la deuda", top_k=2)
    assert result.chunks
    assert result.diagnostics["rerank"] is False
    reason = result.diagnostics["rerank_reason"]
    assert "Rerank request failed" in reason

    spans = _spans_by_name(otel_exporter)
    rerank_attrs = dict(_one(spans, "minics.retrieval.rerank").attributes)
    assert rerank_attrs["rerank.applied"] is False
    assert reason in rerank_attrs["rerank.reason"]
    root_attrs = dict(_one(spans, "minics.retrieval.retrieve").attributes)
    assert root_attrs["retrieval.rerank.applied"] is False
    assert reason in root_attrs["retrieval.rerank.reason"]


def test_vector_channel_degradation_span_keeps_graph_channel(
    ctx, otel_exporter, monkeypatch
):
    import minics.rag.retriever as retriever_module
    from minics.llm.client import LLMError

    _indexed_retrieval_ctx(ctx, monkeypatch)

    def broken_embed(*args, **kwargs):
        raise LLMError("Embedding request failed: connection refused")

    monkeypatch.setattr(retriever_module, "embed_texts", broken_embed)
    result = ctx.retriever.retrieve("prescripción de la deuda tributaria", top_k=2)
    assert result.chunks  # answered by the graph side
    assert result.diagnostics["vector_hits"] == 0
    assert result.diagnostics["graph_hits"] > 0

    spans = _spans_by_name(otel_exporter)
    vector_attrs = dict(_one(spans, "minics.retrieval.channel.vector").attributes)
    assert vector_attrs["degraded"] is True
    assert "Embedding request failed" in vector_attrs["reason"]
    assert vector_attrs["n_candidates"] == 0
    graph_attrs = dict(_one(spans, "minics.retrieval.channel.graph").attributes)
    assert graph_attrs["degraded"] is False
    root_attrs = dict(_one(spans, "minics.retrieval.retrieve").attributes)
    assert root_attrs["retrieval.channels"] == "graph"


# ---------------------------------------------------------------------------
# proxy generation spans
# ---------------------------------------------------------------------------
class _Obj:
    def __init__(self, data):
        self._data = data

    def model_dump(self, exclude_none=True):
        return self._data


def _upstream_response(content: str):
    return _Obj(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "fake-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )


def _upstream_chunk(delta: dict):
    return _Obj(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "fake-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
    )


@pytest.fixture()
def otel_proxy(ctx, monkeypatch):
    """Proxy app with a fake upstream LLM and no env cloud LLM (legacy client path)."""
    from fastapi.testclient import TestClient

    import minics.proxy.app as proxy_app
    from minics.services.context import set_context

    for var in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_ACCOUNT_ID", "PROXY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    captured: list[dict] = []
    state = {"fail": False}

    class _Completions:
        def create(self, **kwargs):
            captured.append(kwargs)
            if state["fail"]:
                raise RuntimeError("upstream LLM exploded")
            if kwargs.get("stream"):
                return iter(
                    [
                        _upstream_chunk({"role": "assistant", "content": "La deuda "}),
                        _upstream_chunk({"content": "prescribe a los cuatro años [1]."}),
                    ]
                )
            return _upstream_response("La deuda prescribe a los cuatro años [1].")

    class _Client:
        def __init__(self):
            self.chat = type("Chat", (), {})()
            self.chat.completions = _Completions()

    monkeypatch.setattr(proxy_app, "build_openai_client", lambda config=None, **kw: _Client())
    set_context(ctx)
    ctx.update_config(
        {
            "llm": {"base_url": "http://fake.local/v1", "model": "fake-model", "api_key": "k"},
            "embedding": {"model": "fake-embed", "dimension": 8},
            "vector_store": {"backend": "sqlite"},
        }
    )
    document = ctx.documents.add_text(
        "# Ley 58/2003\n\n## Título II\n\nArtículo 68. Prescripción\n\n"
        "La deuda tributaria prescribe a los cuatro años desde la declaración.",
        title="Ley 58/2003",
    )
    ctx.indexer.index_document(document.id)
    ctx.graph_indexer.index_document(document.id)
    app = proxy_app.create_proxy_app(ctx)
    return TestClient(app), captured, state


RAG_BODY = {
    "model": "minics",
    "messages": [{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
    "rag": {"top_k": 3, "grounding": "strict"},
}


def test_proxy_generation_spans(otel_proxy, otel_exporter):
    client, captured, _state = otel_proxy
    response = client.post("/v1/chat/completions", json=RAG_BODY)
    assert response.status_code == 200
    body = response.json()
    assert body["grounding"]["applied"] is True
    trace_id = body["minics"].get("trace_id")
    assert trace_id and len(trace_id) == 32

    spans = _spans_by_name(otel_exporter)
    root = _one(spans, "minics.proxy.chat_completion")
    retrieval = _one(spans, "minics.proxy.retrieval")
    inner = _one(spans, "minics.retrieval.retrieve")
    generation = _one(spans, "minics.proxy.generation")
    assert format(root.context.trace_id, "032x") == trace_id
    assert root.parent is None
    assert retrieval.parent.span_id == root.context.span_id
    assert inner.parent.span_id == retrieval.context.span_id
    assert generation.parent.span_id == root.context.span_id
    # inner retrieval spans nest under minics.proxy.retrieval
    channel = _one(spans, "minics.retrieval.channel.vector")
    assert channel.parent.span_id == inner.context.span_id

    root_attrs = dict(root.attributes)
    assert root_attrs["proxy.contract"] == "rag"
    assert root_attrs["grounding.mode"] == "strict"
    assert root_attrs["grounding.applied"] is True
    assert root_attrs["grounding.sources_count"] >= 1
    assert root_attrs["grounding.context_tokens"] > 0
    assert root_attrs["retrieval.top_k"] == 3
    assert root_attrs["proxy.latency_ms"] >= 0

    retrieval_attrs = dict(retrieval.attributes)
    assert retrieval_attrs["retrieval.n_fused"] >= 1
    assert retrieval_attrs["retrieval.latency_ms"] >= 0

    generation_attrs = dict(generation.attributes)
    assert generation_attrs["generation.model"]
    assert generation_attrs["generation.stream"] is False
    assert generation_attrs["generation.status"] == "ok"
    assert generation_attrs["generation.latency_ms"] >= 0
    assert captured  # upstream was called


def test_proxy_generation_failure_marks_span_error(otel_proxy, otel_exporter):
    from opentelemetry.trace import StatusCode

    client, _captured, state = otel_proxy
    state["fail"] = True
    response = client.post("/v1/chat/completions", json=RAG_BODY)
    assert response.status_code == 502

    spans = _spans_by_name(otel_exporter)
    generation = _one(spans, "minics.proxy.generation")
    attrs = dict(generation.attributes)
    assert attrs["generation.status"] == "error"
    assert "upstream LLM exploded" in attrs["generation.error"]
    assert generation.status.status_code == StatusCode.ERROR
    root = _one(spans, "minics.proxy.chat_completion")
    assert dict(root.attributes)["http.status_code"] == 502
    assert root.status.status_code == StatusCode.ERROR


def test_proxy_streaming_generation_span(otel_proxy, otel_exporter):
    client, _captured, _state = otel_proxy
    body = dict(RAG_BODY)
    body["stream"] = True
    with client.stream("POST", "/v1/chat/completions", json=body) as response:
        assert response.status_code == 200
        events = [
            line.removeprefix("data: ")
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]
    payloads = [json.loads(event) for event in events[:-1]]
    trace_id = payloads[0]["minics"]["trace_id"]
    assert payloads[0]["grounding"]["sources"]

    spans = _spans_by_name(otel_exporter)
    root = _one(spans, "minics.proxy.chat_completion")
    generation = _one(spans, "minics.proxy.generation")
    assert format(generation.context.trace_id, "032x") == format(root.context.trace_id, "032x")
    assert format(root.context.trace_id, "032x") == trace_id
    assert generation.parent is not None
    assert generation.parent.span_id == root.context.span_id
    attrs = dict(generation.attributes)
    assert attrs["generation.stream"] is True
    assert attrs["generation.status"] == "ok"
    assert attrs["generation.latency_ms"] >= 0
    assert attrs["generation.ttfb_ms"] >= 0
    assert dict(root.attributes)["request.stream"] is True


# ---------------------------------------------------------------------------
# Phoenix gate (optional in CI: runs when Phoenix + auth are available)
# ---------------------------------------------------------------------------
def test_phoenix_gate_optional(tmp_path):
    auth = os.environ.get("PHOENIX_OTEL_AUTH") or os.environ.get("PHOENIX_API_KEY")
    if not auth:
        pytest.skip("Phoenix no disponible: sin PHOENIX_OTEL_AUTH/PHOENIX_API_KEY")
    import urllib.request

    base = os.environ.get("PHOENIX_API_URL", "http://127.0.0.1:6006").rstrip("/")
    header = auth if auth.lower().startswith("bearer ") else f"Bearer {auth}"
    try:
        request = urllib.request.Request(f"{base}/healthz", headers={"Authorization": header})
        with urllib.request.urlopen(request, timeout=4):
            pass
    except Exception as exc:  # noqa: BLE001 - gate is optional outside the lab
        pytest.skip(f"Phoenix no disponible en {base}: {exc}")
    pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(repo, "tools", "verify_otel_phoenix.py")
    result = subprocess.run(
        [sys.executable, script, "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=repo,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    evidence = json.loads(result.stdout.strip().splitlines()[-1])
    assert evidence["gate_passed"] is True
    assert evidence["span_names"] == sorted(evidence["span_names"])
    assert "minics.retrieval.channel.vector" in evidence["span_names"]
    assert "minics.retrieval.channel.graph" in evidence["span_names"]
    assert "minics.retrieval.fusion" in evidence["span_names"]
    assert "minics.retrieval.rerank" in evidence["span_names"]
