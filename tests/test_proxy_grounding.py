"""F5 — OpenAI-compatible grounding proxy (G1–G4).

Covers: ``rag`` request contract, numbered grounding blocks with full unit text,
strict/hybrid modes, citation parsing → ``grounding.sources[]``, honesty for out
of corpus questions, cloud LLM via env (``LLM_BASE_URL``/``LLM_API_KEY``/
``LLM_MODEL`` + extra headers), proxy Bearer auth, SSE streaming with grounding
in the first chunk, retrieval/LLM fallbacks, and the standard OpenAI SDK client
working without code changes (live uvicorn + measured TTFB/total).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from minics.proxy.grounding import (
    HONESTY_PHRASE,
    build_context_blocks,
    parse_citations,
    strict_system_prompt,
)


# ---------------------------------------------------------------------------
# fake cloud LLM (OpenAI-compatible HTTP server)
# ---------------------------------------------------------------------------
class _UpstreamHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - stdlib naming
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        server = self.server
        server.requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": body}
        )
        if server.fail_status:
            payload = json.dumps({"error": {"message": "upstream down"}}).encode()
            self.send_response(server.fail_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        messages = body.get("messages") or []
        system = " ".join(
            str(m.get("content") or "") for m in messages if m.get("role") == "system"
        )
        user = next(
            (str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "Marte" in user:
            content = HONESTY_PHRASE + ". Candidatos recuperados: los listados."
        elif "Contexto:" in system or "[1]" in system:
            content = "Según el contexto, la respuesta es la indicada [1]."
        else:
            content = "respuesta sin contexto"
        model = body.get("model") or "cloud-model"
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            pieces = [content[:12], content[12:]]
            for index, piece in enumerate(pieces):
                delta = {"content": piece}
                if index == 0:
                    delta["role"] = "assistant"
                chunk = {
                    "id": "chatcmpl-up",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model,
                    "choices": [
                        {"index": 0, "delta": delta, "finish_reason": None}
                    ],
                }
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return

        payload = json.dumps(
            {
                "id": "chatcmpl-up",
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
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # pragma: no cover
        pass


@pytest.fixture()
def upstream_llm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    server.requests = []
    server.fail_status = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1", server
    server.shutdown()


@pytest.fixture()
def grounding_proxy(ctx, monkeypatch, upstream_llm):
    from minics.proxy.app import create_proxy_app
    from minics.services.context import set_context

    base_url, upstream = upstream_llm
    monkeypatch.setenv("LLM_BASE_URL", base_url)
    monkeypatch.setenv("LLM_API_KEY", "sk-cloud-secret")
    monkeypatch.setenv("LLM_MODEL", "cloud-model")
    monkeypatch.setenv("LLM_ACCOUNT_ID", "acc-42")
    monkeypatch.setenv("PROXY_API_KEY", "proxy-key-123")
    set_context(ctx)

    ctx.update_config(
        {
            "llm": {"base_url": "http://fake.local/v1", "model": "cloud-model", "api_key": "x"},
            "embedding": {"model": "fake-embed", "dimension": 8},
            "vector_store": {"backend": "sqlite"},
        }
    )
    document = ctx.documents.add_text(
        "# Ley 58/2003\n\n## Título II. La deuda tributaria\n\n"
        "Artículo 68. Prescripción de la deuda tributaria\n\n"
        "La deuda tributaria prescribe a los cuatro años desde la declaración.\n\n"
        "Artículo 69. Cómputo de los plazos\n\n"
        "Los plazos de prescripción se interrumpen por la reclamación.",
        title="Ley 58/2003",
    )
    ctx.indexer.index_document(document.id)
    app = create_proxy_app(ctx)
    return app, ctx, upstream, document


def _client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)


def _auth(key: str = "proxy-key-123") -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _header(headers: dict, name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


RAG_BODY = {
    "model": "minics",
    "messages": [
        {"role": "user", "content": "¿Cuál es el plazo de prescripción de la deuda tributaria?"}
    ],
    "rag": {"collection": "minics", "top_k": 4, "rerank": False, "max_context": 24000},
}


# ---------------------------------------------------------------------------
# G2 — grounding prompt + citation parsing helpers
# ---------------------------------------------------------------------------
def test_grounding_prompt_has_numbered_full_units_metadata_and_strict_rules():
    from minics.rag.retriever import RetrievedChunk

    chunks = [
        RetrievedChunk(
            chunk_id="doc-1-chunk-0",
            document_id=1,
            document_title="Ley 58/2003",
            heading="Ley 58/2003 › Título II",
            text="La deuda tributaria prescribe a los cuatro años.",
            parent_text=(
                "La deuda tributaria prescribe a los cuatro años. "
                "Los plazos se interrumpen por la reclamación."
            ),
            unit="art. 68",
            route="Ley 58/2003 › Título II",
            fused_score=0.0312,
            sources=["vector", "graph"],
        )
    ]
    context, candidates = build_context_blocks(chunks, max_context_tokens=24000)
    assert "[1]" in context
    assert "Ley 58/2003" in context and "art. 68" in context
    assert "La deuda tributaria prescribe a los cuatro años." in context  # full unit text
    assert "Los plazos se interrumpen" in context  # parent section text expanded
    assert "vector" in context and "graph" in context
    prompt = strict_system_prompt(context)
    assert "solo" in prompt.lower() or "SOLO" in prompt
    assert HONESTY_PHRASE in prompt
    assert "[1]" in prompt and "[2]" in prompt  # citation instructions
    assert len(candidates) == 1 and candidates[0]["id"] == "doc-1-chunk-0"


def test_parse_citations_maps_numbers_dedupes_and_ignores_out_of_range():
    sources = [
        {"id": "a", "title": "A", "unit": "art. 1"},
        {"id": "b", "title": "B", "unit": "art. 2"},
    ]
    cited = parse_citations("Ver [2] y también [1], y otra vez [2]; [9] no existe.", sources)
    assert [item["id"] for item in cited] == ["b", "a"]
    assert parse_citations("no hay información en el sistema", sources) == []


# ---------------------------------------------------------------------------
# G1/G2 — contract, retrieval, prompt, citation parsing → grounding.sources
# ---------------------------------------------------------------------------
def test_rag_request_returns_grounding_and_sends_numbered_context_upstream(grounding_proxy):
    app, _ctx, upstream, _doc = grounding_proxy
    client = _client(app)
    response = client.post("/v1/chat/completions", json=RAG_BODY, headers=_auth())
    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"].startswith("Según el contexto")
    grounding = body["grounding"]
    assert grounding["applied"] is True
    assert grounding["mode"] == "strict"
    assert grounding["context_tokens"] > 0
    assert len(grounding["sources"]) >= 1
    source = grounding["sources"][0]
    for field in ("id", "title", "unit", "score", "snippet", "channels", "grounded"):
        assert field in source
    assert source["grounded"] is True
    assert source["unit"] == "art. 68"
    assert source["id"].startswith("doc-")

    # The cloud LLM was called with the proxy-custodied key + extra header.
    assert len(upstream.requests) == 1
    sent = upstream.requests[0]
    assert _header(sent["headers"], "Authorization") == "Bearer sk-cloud-secret"
    assert _header(sent["headers"], "X-Account-Id") == "acc-42"
    assert sent["body"]["model"] == "cloud-model"
    system = sent["body"]["messages"][0]["content"]
    assert "Contexto:" in system and "[1]" in system
    assert "art. 68" in system and "prescribe a los cuatro años" in system
    assert HONESTY_PHRASE in system


def test_proxy_bearer_auth_required_when_configured(grounding_proxy):
    app, _ctx, _upstream, _doc = grounding_proxy
    client = _client(app)
    assert client.post("/v1/chat/completions", json=RAG_BODY).status_code == 401
    wrong = client.post("/v1/chat/completions", json=RAG_BODY, headers=_auth("wrong"))
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_api_key"
    ok = client.post("/v1/chat/completions", json=RAG_BODY, headers=_auth())
    assert ok.status_code == 200
    assert client.get("/health").status_code == 200  # health stays open


def test_strict_mode_out_of_corpus_is_honest_without_invented_sources(grounding_proxy):
    app, _ctx, _upstream, _doc = grounding_proxy
    client = _client(app)
    body = {
        "model": "minics",
        "messages": [
            {"role": "user", "content": "¿tipo de cambio del yen digital en Marte?"}
        ],
        "rag": {"grounding": "strict"},
    }
    response = client.post("/v1/chat/completions", json=body, headers=_auth())
    assert response.status_code == 200
    payload = response.json()
    assert HONESTY_PHRASE in payload["choices"][0]["message"]["content"]
    grounding = payload["grounding"]
    assert grounding["applied"] is False
    assert grounding["sources"] == []
    assert grounding["mode"] == "strict"


def test_hybrid_mode_marks_uncited_context_as_not_grounded(grounding_proxy):
    app, _ctx, _upstream, _doc = grounding_proxy
    client = _client(app)
    body = {
        "model": "minics",
        "messages": [
            {"role": "user", "content": "¿Cuál es el plazo de prescripción de la deuda tributaria?"}
        ],
        "rag": {"grounding": "hybrid", "top_k": 4},
    }
    response = client.post("/v1/chat/completions", json=body, headers=_auth())
    assert response.status_code == 200
    grounding = response.json()["grounding"]
    assert grounding["mode"] == "hybrid"
    assert grounding["applied"] is True
    grounded_flags = {source["grounded"] for source in grounding["sources"]}
    assert True in grounded_flags
    assert len(grounding["sources"]) >= 2
    assert False in grounded_flags  # uncited context marked grounded: false
    assert any(source["grounded"] for source in grounding["sources"])


def test_rag_request_schema_tolerates_unknown_fields_and_defaults():
    from minics.proxy.schemas import ChatCompletionRequest

    request = ChatCompletionRequest.model_validate(
        {
            "model": "m",
            "messages": [{"role": "user", "content": "hi"}],
            "rag": {"grounding": "strict", "future_option": 1},
            "unknown_extra": True,
        }
    )
    assert request.rag is not None
    assert request.rag.grounding == "strict"
    assert request.rag.top_k == 12
    assert request.rag.max_context == 24000


# ---------------------------------------------------------------------------
# G3 — streaming SSE with grounding in the first chunk
# ---------------------------------------------------------------------------
def test_streaming_sends_grounding_in_first_chunk(grounding_proxy):
    app, _ctx, _upstream, _doc = grounding_proxy
    client = _client(app)
    body = dict(RAG_BODY)
    body["stream"] = True
    with client.stream("POST", "/v1/chat/completions", json=body, headers=_auth()) as response:
        assert response.status_code == 200
        events = [
            line.removeprefix("data: ")
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]
    assert events[-1] == "[DONE]"
    payloads = [json.loads(event) for event in events[:-1]]
    first = payloads[0]
    assert first["choices"][0]["delta"]["role"] == "assistant"
    assert first["choices"][0]["delta"]["content"] == ""
    grounding = first["grounding"]
    assert grounding["applied"] is True
    assert grounding["sources"] and grounding["sources"][0]["unit"] == "art. 68"
    assert grounding["context_tokens"] > 0
    # subsequent chunks are the upstream deltas
    text = "".join(
        str(chunk["choices"][0]["delta"].get("content") or "")
        for chunk in payloads[1:]
    )
    assert "Según el contexto" in text


# ---------------------------------------------------------------------------
# fallbacks
# ---------------------------------------------------------------------------
def test_llm_down_returns_502_never_invents_answer(monkeypatch, ctx, upstream_llm):
    from minics.proxy.app import create_proxy_app
    from minics.services.context import set_context

    _base_url, upstream = upstream_llm
    upstream.fail_status = 503
    monkeypatch.setenv("LLM_BASE_URL", _base_url)
    monkeypatch.setenv("LLM_API_KEY", "sk-cloud")
    monkeypatch.setenv("LLM_MODEL", "cloud-model")
    monkeypatch.delenv("PROXY_API_KEY", raising=False)
    set_context(ctx)
    app = create_proxy_app(ctx)
    response = _client(app).post("/v1/chat/completions", json=RAG_BODY)
    assert response.status_code == 502
    assert "error" in response.json()
    assert "grounding" not in response.json()


def test_retrieval_failure_falls_back_to_uncontextualized_prompt(grounding_proxy, monkeypatch):
    app, ctx, upstream, _doc = grounding_proxy

    def _broken(*args, **kwargs):
        raise RuntimeError("vector store offline")

    monkeypatch.setattr(ctx.retriever, "retrieve", _broken)
    client = _client(app)
    response = client.post("/v1/chat/completions", json=RAG_BODY, headers=_auth())
    assert response.status_code == 200
    body = response.json()
    assert body["grounding"]["applied"] is False
    assert body["grounding"]["sources"] == []
    assert body["grounding"]["reason"] == "retrieval_failed"
    # the LLM was still called, with a prompt without a context block
    system = upstream.requests[-1]["body"]["messages"][0]["content"]
    assert "Contexto:" not in system


# ---------------------------------------------------------------------------
# G3/G4 — standard OpenAI SDK client works unchanged + measured TTFB/total
# ---------------------------------------------------------------------------
@pytest.fixture()
def live_proxy(grounding_proxy):
    import uvicorn

    app, ctx, upstream, _doc = grounding_proxy
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f"http://127.0.0.1:{port}/v1", ctx, upstream
    server.should_exit = True
    thread.join(timeout=5)


def test_openai_sdk_client_works_unchanged_and_meets_latency_gates(live_proxy):
    from openai import OpenAI

    base_url, _ctx, _upstream = live_proxy
    sdk = OpenAI(base_url=base_url, api_key="proxy-key-123", max_retries=0)

    # 1) Plain standard OpenAI client call — zero proxy-specific code.
    started = time.perf_counter()
    reply = sdk.chat.completions.create(
        model="minics",
        messages=[{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
    )
    total_seconds = time.perf_counter() - started
    assert reply.choices[0].message.content
    extra = reply.model_extra or {}
    assert extra.get("minics", {}).get("grounded") is True
    assert extra.get("grounding", {}).get("sources")

    # 2) Same SDK, grounding contract via the standard extra_body mechanism.
    started = time.perf_counter()
    reply2 = sdk.chat.completions.create(
        model="minics",
        messages=[{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
        extra_body={"rag": {"grounding": "strict", "top_k": 4}},
    )
    rag_total = time.perf_counter() - started
    grounding = (reply2.model_extra or {}).get("grounding")
    assert grounding and grounding["applied"] is True
    assert len(grounding["sources"]) >= 1
    assert grounding["sources"][0]["unit"] == "art. 68"

    # 3) Streaming with the standard SDK: grounding arrives on the first chunk.
    stream_started = time.perf_counter()
    stream = sdk.chat.completions.create(
        model="minics",
        stream=True,
        messages=[{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
        extra_body={"rag": {"grounding": "strict", "top_k": 4}},
    )
    first = next(iter(stream))
    ttfb_seconds = time.perf_counter() - stream_started
    first_extra = getattr(first, "model_extra", None) or {}
    assert first_extra.get("grounding", {}).get("sources")
    assert first.choices[0].delta.role == "assistant"
    text = str(first.choices[0].delta.content or "")
    for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            text += chunk.choices[0].delta.content
    stream_total = time.perf_counter() - stream_started
    assert "Según el contexto" in text

    print(
        f"\nF5 GATE latency: non-streaming total={total_seconds * 1000:.1f} ms | "
        f"rag non-streaming={rag_total * 1000:.1f} ms | "
        f"streaming TTFB={ttfb_seconds * 1000:.1f} ms total={stream_total * 1000:.1f} ms"
    )
    assert ttfb_seconds < 2.0  # gate (4) TTFB < 2 s
    assert total_seconds < 20.0  # gate (4) total < 20 s
    assert rag_total < 20.0 and stream_total < 20.0
