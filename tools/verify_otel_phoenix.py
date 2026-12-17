#!/usr/bin/env python
"""F0 gate — verify the full MiniCS span hierarchy in Phoenix via its traces API.

Runs a complete query through the grounding proxy (retrieval over 2 channels +
fusion + rerank + generation) with OTLP tracing enabled, then reads the trace
back from Phoenix (:6006 REST API, not the browser) and asserts the parent-child
hierarchy and the attributes mapped from MiniCS diagnostics.

Usage::

    export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4317
    export PHOENIX_OTEL_AUTH="Bearer …"          # Phoenix API + OTLP auth
    .venv/bin/python tools/verify_otel_phoenix.py [--json]

Environment:
    PHOENIX_API_URL   Phoenix HTTP API (default http://127.0.0.1:6006)
    OTEL_EXPORTER_OTLP_ENDPOINT  OTLP gRPC endpoint (default http://127.0.0.1:4317)

The script is self-contained: deterministic hashed bag-of-words embeddings, a
SQLite vector store, a local Cohere-compatible rerank mock and a local
OpenAI-compatible LLM mock (so no cloud credentials are required).  Exit code 0
means the Phoenix trace gate passed; evidence is printed (and as JSON with
``--json`` on the last stdout line).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# ---------------------------------------------------------------------------
# deterministic embeddings (local; no embedding server required)
# ---------------------------------------------------------------------------
def bow_embed(texts, config=None, *, dim=32):
    vectors = []
    for text in texts:
        vector = [0.0] * dim
        for token in re.findall(r"[a-záéíóúñ0-9/]+", text.lower()):
            digest = hashlib.md5(token.encode()).digest()
            vector[digest[0] % dim] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        vectors.append([v / norm for v in vector])
    return vectors


# ---------------------------------------------------------------------------
# local mocks (rerank + OpenAI-compatible LLM)
# ---------------------------------------------------------------------------
class _RerankHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.calls.append(body)
        query_tokens = set(re.findall(r"\w+", str(body.get("query", "")).lower()))
        documents = body.get("documents") or []
        results = []
        for index, doc in enumerate(documents):
            tokens = set(re.findall(r"\w+", str(doc).lower()))
            score = len(query_tokens & tokens) / max(1, len(query_tokens))
            results.append({"index": index, "relevance_score": score})
        results.sort(key=lambda item: -item["relevance_score"])
        if "top_n" in body:
            results = results[: int(body["top_n"])]
        payload = json.dumps({"results": results}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # pragma: no cover
        pass


class _LLMHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.calls.append(body)
        content = "La deuda tributaria prescribe a los cuatro años [1]."
        model = body.get("model") or "mock-cloud"
        payload = json.dumps(
            {
                "id": "chatcmpl-otel-gate",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": 42, "completion_tokens": 9, "total_tokens": 51},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # pragma: no cover
        pass


def _serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.calls = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


# ---------------------------------------------------------------------------
# Phoenix traces API
# ---------------------------------------------------------------------------
def _api_get(base: str, path: str, auth_header: str) -> dict:
    request = urllib.request.Request(
        f"{base.rstrip('/')}{path}", headers={"Authorization": auth_header}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _fetch_trace_spans(
    base: str, auth_header: str, project: str, trace_id: str, timeout: float = 25.0
):
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            payload = _api_get(
                base,
                f"/v1/projects/{project}/spans?limit=200",
                auth_header,
            )
            spans = payload.get("data") or []
            matching = [
                span
                for span in spans
                if str((span.get("context") or {}).get("trace_id", "")) == trace_id
            ]
            if matching:
                return matching
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(0.5)
    raise RuntimeError(
        f"trace {trace_id} not found in Phoenix project {project!r} after {timeout}s"
        + (f" ({last_error})" if last_error else "")
    )


# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------
EXPECTED_PARENTS = {
    "minics.proxy.retrieval": "minics.proxy.chat_completion",
    "minics.retrieval.retrieve": "minics.proxy.retrieval",
    "minics.retrieval.channel.vector": "minics.retrieval.retrieve",
    "minics.retrieval.channel.graph": "minics.retrieval.retrieve",
    "minics.retrieval.fusion": "minics.retrieval.retrieve",
    "minics.retrieval.rerank": "minics.retrieval.retrieve",
    "minics.proxy.generation": "minics.proxy.chat_completion",
}


def run_gate() -> dict:
    auth = os.environ.get("PHOENIX_OTEL_AUTH") or os.environ.get("PHOENIX_API_KEY") or ""
    if not auth:
        raise RuntimeError("PHOENIX_OTEL_AUTH / PHOENIX_API_KEY not set")
    auth_header = auth if auth.lower().startswith("bearer ") else f"Bearer {auth}"
    phoenix_api = os.environ.get("PHOENIX_API_URL", "http://127.0.0.1:6006").rstrip("/")
    project = f"minics-gate-{int(time.time())}-{os.getpid()}"
    # Phoenix serves OTLP/HTTP on its UI port (/v1/traces); gRPC on :4317 is also
    # supported when OTEL_EXPORTER_OTLP_ENDPOINT/PROTOCOL point there.
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        otlp_endpoint = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"].rstrip("/")
    else:
        otlp_endpoint = phoenix_api
        os.environ.setdefault("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = otlp_endpoint
    os.environ["OTEL_SERVICE_NAME"] = project
    os.environ["PHOENIX_PROJECT_NAME"] = project

    started = time.perf_counter()
    rerank_server, rerank_url = _serve(_RerankHandler)
    llm_server, llm_url = _serve(_LLMHandler)
    os.environ["LLM_BASE_URL"] = f"{llm_url}/v1"
    os.environ["LLM_API_KEY"] = "local-mock-key"
    os.environ["LLM_MODEL"] = "mock-cloud"
    os.environ["LLM_ACCOUNT_ID"] = "otel-gate"

    import minics.rag.indexer as indexer_module
    import minics.rag.retriever as retriever_module
    from minics import otel
    from minics.core.config import Config
    from minics.proxy.app import create_proxy_app
    from minics.services.context import AppContext

    indexer_module.embed_texts = bow_embed
    retriever_module.embed_texts = bow_embed

    home = tempfile.mkdtemp(prefix="minics-otel-gate-")
    config = Config()
    config.embedding.model = "bow"
    config.embedding.dimension = 32
    config.embedding.chunk_size = 1000
    config.embedding.chunk_overlap = 0
    config.vector_store.backend = "sqlite"
    config.retrieval.rerank.enabled = True
    config.retrieval.rerank.model = "mock-rerank"
    config.retrieval.rerank.base_url = rerank_url
    config.retrieval.rerank.pool = 8
    config.llm.base_url = f"{llm_url}/v1"
    config.llm.model = "mock-cloud"
    ctx = AppContext(home, config=config)
    ctx.ensure_ready()

    documents = [
        (
            "Ley 58/2003",
            "# Ley 58/2003\n\n## Título II. La deuda tributaria\n\n"
            "Artículo 68. Prescripción de la deuda tributaria\n\n"
            "La deuda tributaria prescribe a los cuatro años desde la declaración.\n\n"
            "Artículo 69. Cómputo de los plazos\n\n"
            "Los plazos de prescripción se interrumpen por la reclamación.",
        ),
        (
            "Ley 29/1987",
            "# Ley 29/1987\n\n## Título II. Prescripción\n\n"
            "Artículo 20. Prescripción del impuesto de sucesiones\n\n"
            "La prescripción del impuesto de sucesiones llega a los cinco años.\n",
        ),
    ]
    for title, markdown in documents:
        document = ctx.documents.add_text(markdown, title=title)
        ctx.indexer.index_document(document.id)
        if ctx.graph.is_available():
            ctx.graph_indexer.index_document(document.id)
    graph_available = bool(ctx.graph.is_available())

    otel.detach_tracing()
    tracing_attached = otel.attach_tracing() is not None or otel.is_active()
    from fastapi.testclient import TestClient

    app = create_proxy_app(ctx)  # auto-attaches tracing from env when enabled
    tracing_attached = otel.is_active()
    if not tracing_attached:
        raise RuntimeError(
            "tracing did not attach: is opentelemetry-exporter-otlp-proto-grpc installed?"
        )

    client = TestClient(app)
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": "minics",
            "messages": [
                {
                    "role": "user",
                    "content": "¿Cuál es el plazo de prescripción de la deuda tributaria?",
                }
            ],
            "rag": {"top_k": 4, "grounding": "strict", "rerank": True},
        },
    )
    if response.status_code != 200:
        raise RuntimeError(f"proxy request failed: {response.status_code} {response.text[:300]}")
    body = response.json()
    trace_id = (body.get("minics") or {}).get("trace_id") or ""
    if not trace_id:
        raise RuntimeError(f"proxy response carried no minics.trace_id: {body.get('minics')}")
    if not (body.get("grounding") or {}).get("applied"):
        raise RuntimeError(f"grounding not applied in gate response: {body.get('grounding')}")

    otel.force_flush(10000)
    spans = _fetch_trace_spans(phoenix_api, auth_header, project, trace_id, timeout=25.0)
    otel.detach_tracing()

    by_id = {str(span["context"]["span_id"]): span for span in spans}
    name_of = {span["name"]: span for span in spans}
    span_names = sorted(name_of)

    problems: list[str] = []
    topmost = [
        span
        for span in spans
        if not span.get("parent_id") or str(span.get("parent_id")) not in by_id
    ]
    if len(topmost) != 1:
        problems.append(
            f"expected exactly one topmost span in the trace, got {len(topmost)}: "
            f"{[span['name'] for span in topmost]}"
        )
    root = name_of.get("minics.proxy.chat_completion")
    if root is None:
        problems.append("missing root span minics.proxy.chat_completion")
    for child_name, parent_name in EXPECTED_PARENTS.items():
        child = name_of.get(child_name)
        if child is None:
            problems.append(f"missing span {child_name}")
            continue
        parent = name_of.get(parent_name)
        if parent is None:
            problems.append(f"missing parent span {parent_name} for {child_name}")
            continue
        if str(child.get("parent_id")) != str(parent["context"]["span_id"]):
            problems.append(
                f"broken parent link: {child_name}.parent_id={child.get('parent_id')} "
                f"!= {parent_name}.span_id={parent['context']['span_id']}"
            )

    def attrs(name: str) -> dict:
        span = name_of.get(name)
        return dict(span.get("attributes") or {}) if span else {}

    root_attrs = attrs("minics.proxy.chat_completion")
    checks = [
        ("root", "retrieval.top_k", 4, root_attrs.get("retrieval.top_k")),
        ("root", "grounding.applied", True, root_attrs.get("grounding.applied")),
        (
            "root",
            "grounding.sources_count>=1",
            True,
            int(root_attrs.get("grounding.sources_count") or 0) >= 1,
        ),
        (
            "root",
            "grounding.context_tokens>0",
            True,
            int(root_attrs.get("grounding.context_tokens") or 0) > 0,
        ),
        ("root", "proxy.latency_ms>=0", True, float(root_attrs.get("proxy.latency_ms") or -1) >= 0),
    ]
    vector_attrs = attrs("minics.retrieval.channel.vector")
    checks += [
        (
            "channel.vector",
            "n_candidates>=1",
            True,
            int(vector_attrs.get("n_candidates") or 0) >= 1,
        ),
        ("channel.vector", "degraded", False, vector_attrs.get("degraded")),
        ("channel.vector", "latency_ms>=0", True, float(vector_attrs.get("latency_ms") or -1) >= 0),
    ]
    graph_attrs = attrs("minics.retrieval.channel.graph")
    if graph_available:
        checks += [
            (
                "channel.graph",
                "n_candidates>=1",
                True,
                int(graph_attrs.get("n_candidates") or 0) >= 1,
            ),
            (
                "channel.graph",
                "latency_ms>=0",
                True,
                float(graph_attrs.get("latency_ms") or -1) >= 0,
            ),
        ]
    fusion_attrs = attrs("minics.retrieval.fusion")
    checks += [
        (
            "fusion",
            "channels contains vector,graph",
            True,
            "vector" in str(fusion_attrs.get("channels", ""))
            and "graph" in str(fusion_attrs.get("channels", "")),
        ),
        ("fusion", "rrf_k", 60, fusion_attrs.get("rrf_k")),
        ("fusion", "weights.vector", 1.0, float(fusion_attrs.get("weights.vector") or 0) == 1.0),
        ("fusion", "weights.graph", 1.0, float(fusion_attrs.get("weights.graph") or 0) == 1.0),
        (
            "fusion",
            "output_candidates>=1",
            True,
            int(fusion_attrs.get("output_candidates") or 0) >= 1,
        ),
        ("fusion", "latency_ms>=0", True, float(fusion_attrs.get("latency_ms") or -1) >= 0),
    ]
    rerank_attrs = attrs("minics.retrieval.rerank")
    checks += [
        ("rerank", "rerank.applied", True, rerank_attrs.get("rerank.applied")),
        ("rerank", "rerank.pool", 8, rerank_attrs.get("rerank.pool")),
        (
            "rerank",
            "rerank.latency_ms>=0",
            True,
            float(rerank_attrs.get("rerank.latency_ms") or -1) >= 0,
        ),
    ]
    retrieve_attrs = attrs("minics.retrieval.retrieve")
    checks += [
        ("retrieve", "retrieval.k", 4, retrieve_attrs.get("retrieval.k")),
        (
            "retrieve",
            "retrieval.rerank.applied",
            True,
            retrieve_attrs.get("retrieval.rerank.applied"),
        ),
        (
            "retrieve",
            "retrieval.n_fused>=1",
            True,
            int(retrieve_attrs.get("retrieval.n_fused") or 0) >= 1,
        ),
        (
            "retrieve",
            "retrieval.latency_ms>=0",
            True,
            float(retrieve_attrs.get("retrieval.latency_ms") or -1) >= 0,
        ),
    ]
    generation_attrs = attrs("minics.proxy.generation")
    checks += [
        ("generation", "generation.status", "ok", generation_attrs.get("generation.status")),
        ("generation", "generation.model", "mock-cloud", generation_attrs.get("generation.model")),
        (
            "generation",
            "generation.latency_ms>=0",
            True,
            float(generation_attrs.get("generation.latency_ms") or -1) >= 0,
        ),
    ]
    for scope, label, expected, actual in checks:
        if actual != expected:
            problems.append(
                f"attribute check failed [{scope}] {label}: expected {expected!r}, got {actual!r}"
            )

    hierarchy = {}
    for name, span in name_of.items():
        parent_id = span.get("parent_id")
        parent_span = by_id.get(str(parent_id)) if parent_id else None
        hierarchy[name] = parent_span["name"] if parent_span else None

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    evidence = {
        "gate_passed": not problems,
        "project": project,
        "trace_id": trace_id,
        "otlp_endpoint": otlp_endpoint,
        "phoenix_api": phoenix_api,
        "span_count": len(spans),
        "span_names": span_names,
        "hierarchy": hierarchy,
        "graph_available": graph_available,
        "attributes": {
            "root": root_attrs,
            "retrieve": retrieve_attrs,
            "channel.vector": vector_attrs,
            "channel.graph": graph_attrs,
            "fusion": fusion_attrs,
            "rerank": rerank_attrs,
            "generation": generation_attrs,
        },
        "problems": problems,
        "verify_ms": elapsed_ms,
        "mock_calls": {
            "rerank": len(rerank_server.calls),
            "llm": len(llm_server.calls),
        },
    }
    rerank_server.shutdown()
    llm_server.shutdown()
    ctx.close()
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print evidence JSON as last line.")
    args = parser.parse_args()
    try:
        evidence = run_gate()
    except Exception as exc:  # noqa: BLE001
        print(f"PHOENIX GATE ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"Phoenix gate {'PASSED' if evidence['gate_passed'] else 'FAILED'} — "
            f"project={evidence['project']} trace={evidence['trace_id']} "
            f"spans={evidence['span_count']} verify_ms={evidence['verify_ms']}"
        )
        print("hierarchy:")
        for name in evidence["span_names"]:
            parent = evidence["hierarchy"].get(name)
            print(f"  {name}  (parent: {parent})")
        if evidence["problems"]:
            print("problems:")
            for problem in evidence["problems"]:
                print(f"  - {problem}")
    return 0 if evidence["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
