"""F2 — semantic cache (MEJORAS §9).

Key = hash(query + collection + top_k + grounding + index version); TTL
configurable (config/env); index changes bump the version and old entries are
never served.  Proxy hits return the cached response with the original grounding
metadata marked ``cached: true``; streaming replays the grounding in the first
chunk.  Gate: second identical query < 50 ms (measured) + freshness test.
"""

from __future__ import annotations

import hashlib
import json
import re
import time

import pytest


# ---------------------------------------------------------------------------
# SemanticCache unit contract (stdlib only)
# ---------------------------------------------------------------------------
def test_semantic_cache_key_components_and_query_normalization():
    from minics.cache import SemanticCache

    cache = SemanticCache(ttl_seconds=60, index_version="v1")
    base = cache.make_key(
        query="¿Cuál es el plazo?", collection="minics", top_k=4, grounding="strict"
    )
    assert len(base) == 64 and re.fullmatch(r"[0-9a-f]{64}", base)

    # identical query (whitespace/case normalized) → same key
    same = cache.make_key(
        query="  ¿cuál   es el PLAZO? ", collection="minics", top_k=4, grounding="strict"
    )
    assert same == base

    # every key component changes the key
    assert cache.make_key(query="otra", collection="minics", top_k=4, grounding="strict") != base
    assert (
        cache.make_key(query="¿Cuál es el plazo?", collection="otra", top_k=4, grounding="strict")
        != base
    )
    assert (
        cache.make_key(query="¿Cuál es el plazo?", collection="minics", top_k=8, grounding="strict")
        != base
    )
    assert (
        cache.make_key(query="¿Cuál es el plazo?", collection="minics", top_k=4, grounding="hybrid")
        != base
    )

    other_version = SemanticCache(ttl_seconds=60, index_version="v2")
    assert (
        other_version.make_key(
            query="¿Cuál es el plazo?", collection="minics", top_k=4, grounding="strict"
        )
        != base
    )

    # expected sha256 of the canonical JSON payload
    canonical = json.dumps(
        ["¿cuál es el plazo?", "minics", 4, "strict", "v1", None], ensure_ascii=False
    ).encode("utf-8")
    assert base == hashlib.sha256(canonical).hexdigest()


def test_semantic_cache_ttl_lru_eviction_and_stats():
    from minics.cache import SemanticCache

    now = [1000.0]
    cache = SemanticCache(ttl_seconds=10.0, max_entries=2, clock=lambda: now[0])
    key_a = cache.make_key(query="a", collection="c", top_k=1, grounding="strict")
    key_b = cache.make_key(query="b", collection="c", top_k=1, grounding="strict")
    key_c = cache.make_key(query="c", collection="c", top_k=1, grounding="strict")

    assert cache.get(key_a) is None  # miss
    cache.set(key_a, {"answer": "A"})
    cache.set(key_b, {"answer": "B"})
    assert cache.get(key_a) == {"answer": "A"}
    assert cache.get(key_a) == {"answer": "A"}

    now[0] += 5.0  # still fresh
    cache.set(key_c, {"answer": "C"})  # pushes over max_entries → LRU (key_b) evicted
    assert cache.get(key_b) is None
    assert cache.get(key_a) == {"answer": "A"}  # recently used → kept
    assert cache.get(key_c) == {"answer": "C"}

    now[0] += 6.0  # key_a set at t=1000 → expires at 1010 (now 1011)
    assert cache.get(key_a) is None
    stats = cache.stats()
    assert stats["hits"] >= 3
    assert stats["misses"] >= 3
    assert stats["evictions"] >= 1
    assert stats["expired"] >= 1
    assert stats["ttl_seconds"] == 10.0
    assert stats["max_entries"] == 2

    cache.clear()
    assert cache.stats()["entries"] == 0


def test_semantic_cache_index_version_invalidation():
    from minics.cache import SemanticCache

    version = {"value": "idx-1"}
    cache = SemanticCache(ttl_seconds=60, index_version=lambda: version["value"])
    key = cache.make_key(query="prescripción", collection="minics", top_k=4, grounding="strict")
    cache.set(key, {"sources": ["old"]})
    assert cache.get(key) == {"sources": ["old"]}
    assert cache.stats()["entries"] == 1

    # index changes → old entries are not served anymore
    version["value"] = "idx-2"
    assert cache.get(key) is None
    assert cache.stats()["invalidated"] >= 1
    assert cache.stats()["entries"] == 0

    cache.set(key, {"sources": ["new"]})
    version["value"] = "idx-3"
    removed = cache.invalidate_version()
    assert removed == 1
    assert cache.get(key) is None


def test_app_context_index_version_bumps_on_index_changes(ctx, fake_embed):
    start = int(ctx.index_version())
    document = ctx.documents.add_text(
        "# Norma\n\nArtículo 1. Objeto\n\nContenido del precepto sobre la materia.", title="Norma"
    )
    ctx.indexer.index_document(document.id)
    after_index = int(ctx.index_version())
    assert after_index > start

    # reading alone does not change the version
    assert int(ctx.index_version()) == after_index

    ctx.indexer.contextualize_document(document.id, llm=None)
    after_contextual = int(ctx.index_version())
    assert after_contextual > after_index

    server_document = ctx.documents.add_text(
        "# Otra\n\nArtículo 2. Plazo\n\nEl plazo es de cuatro años.", title="Otra"
    )
    ctx.indexer.incremental_index()
    after_incremental = int(ctx.index_version())
    assert after_incremental > after_contextual

    ctx.documents.delete(server_document.id)
    assert int(ctx.index_version()) > after_incremental


def test_config_cache_defaults_are_off():
    from minics.core.config import Config

    config = Config()
    assert config.cache.enabled is False
    assert config.cache.ttl_seconds > 0
    assert config.cache.max_entries >= 1


# ---------------------------------------------------------------------------
# proxy integration (fake upstream LLM, deterministic embeddings)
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


class _Obj:
    def __init__(self, data):
        self._data = data

    def model_dump(self, exclude_none=True):
        return self._data


@pytest.fixture()
def cache_proxy(ctx, monkeypatch):
    from fastapi.testclient import TestClient

    import minics.proxy.app as proxy_app
    import minics.rag.indexer as indexer_module
    import minics.rag.retriever as retriever_module
    from minics.services.context import set_context

    monkeypatch.setattr(indexer_module, "embed_texts", bow_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", bow_embed)
    for var in (
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "PROXY_API_KEY",
        "MINICS_CACHE_ENABLED",
        "MINICS_CACHE_TTL",
        "MINICS_CACHE_MAX_ENTRIES",
    ):
        monkeypatch.delenv(var, raising=False)

    state = {"llm_calls": 0}

    class _Completions:
        def create(self, **kwargs):
            state["llm_calls"] += 1
            content = "La deuda tributaria prescribe a los cuatro años [1]."
            if kwargs.get("stream"):
                chunks = [
                    {"role": "assistant", "content": content[:18]},
                    {"content": content[18:]},
                ]
                return iter(
                    [
                        _Obj(
                            {
                                "id": "chatcmpl-cache",
                                "object": "chat.completion.chunk",
                                "created": 1,
                                "model": "fake-model",
                                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                            }
                        )
                        for delta in chunks
                    ]
                )
            return _Obj(
                {
                    "id": "chatcmpl-cache",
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
                }
            )

    class _Client:
        def __init__(self):
            self.chat = type("Chat", (), {})()
            self.chat.completions = _Completions()

    monkeypatch.setattr(proxy_app, "build_openai_client", lambda config=None, **kw: _Client())
    set_context(ctx)
    ctx.update_config(
        {
            "llm": {"base_url": "http://fake.local/v1", "model": "fake-model", "api_key": "k"},
            "embedding": {"model": "bow", "dimension": 32, "chunk_size": 1000, "chunk_overlap": 0},
            "vector_store": {"backend": "sqlite"},
            "cache": {"enabled": True, "ttl_seconds": 300.0, "max_entries": 64},
        }
    )
    document = ctx.documents.add_text(
        "# Norma Antigua\n\nArtículo 68. Prescripción\n\n"
        "La deuda tributaria prescribe a los cuatro años en la norma antigua.",
        title="Norma Antigua",
    )
    ctx.indexer.index_document(document.id)
    ctx.graph_indexer.index_document(document.id)
    app = proxy_app.create_proxy_app(ctx)
    return TestClient(app), ctx, state


RAG_BODY = {
    "model": "minics",
    "messages": [
        {"role": "user", "content": "¿Cuál es el plazo de prescripción de la deuda tributaria?"}
    ],
    "rag": {"top_k": 3, "grounding": "strict"},
}


def test_proxy_cache_hit_measured_under_50ms_and_marks_cached(cache_proxy):
    client, _ctx, state = cache_proxy

    first_started = time.perf_counter()
    first = client.post("/v1/chat/completions", json=RAG_BODY)
    first_seconds = time.perf_counter() - first_started
    assert first.status_code == 200
    first_body = first.json()
    assert state["llm_calls"] == 1
    assert first_body["grounding"]["applied"] is True
    assert first_body["grounding"]["cached"] is False
    assert first_body["minics"]["cached"] is False
    assert first_body["grounding"]["sources"]

    second_started = time.perf_counter()
    second = client.post("/v1/chat/completions", json=RAG_BODY)
    hit_seconds = time.perf_counter() - second_started
    assert second.status_code == 200
    second_body = second.json()
    assert state["llm_calls"] == 1  # upstream NOT called on cache hit
    assert second_body["grounding"]["cached"] is True
    assert second_body["minics"]["cached"] is True
    # cached response carries the original grounding metadata
    assert second_body["grounding"]["sources"] == first_body["grounding"]["sources"]
    assert second_body["grounding"]["applied"] is True
    assert second_body["grounding"]["context_tokens"] == first_body["grounding"]["context_tokens"]
    assert (
        second_body["choices"][0]["message"]["content"]
        == first_body["choices"][0]["message"]["content"]
    )
    assert second_body["minics"]["grounded"] is True
    assert second_body["minics"]["latency_ms"] >= 0
    assert "cache" in second_body["minics"]

    print(
        f"\nF2 GATE cache: first={first_seconds * 1000:.2f} ms "
        f"cached hit={hit_seconds * 1000:.2f} ms"
    )
    assert hit_seconds < 0.050, f"cached hit took {hit_seconds * 1000:.1f} ms (gate < 50 ms)"
    assert hit_seconds < first_seconds


def test_proxy_cache_key_dimensions_miss_on_changes(cache_proxy):
    client, _ctx, state = cache_proxy
    assert client.post("/v1/chat/completions", json=RAG_BODY).status_code == 200
    assert state["llm_calls"] == 1

    different_top_k = json.loads(json.dumps(RAG_BODY))
    different_top_k["rag"]["top_k"] = 1
    assert client.post("/v1/chat/completions", json=different_top_k).status_code == 200
    assert state["llm_calls"] == 2

    hybrid = json.loads(json.dumps(RAG_BODY))
    hybrid["rag"]["grounding"] = "hybrid"
    response = client.post("/v1/chat/completions", json=hybrid)
    assert response.status_code == 200
    assert state["llm_calls"] == 3
    assert response.json()["grounding"]["mode"] == "hybrid"

    other_query = json.loads(json.dumps(RAG_BODY))
    other_query["messages"] = [{"role": "user", "content": "otra pregunta distinta"}]
    assert client.post("/v1/chat/completions", json=other_query).status_code == 200
    assert state["llm_calls"] == 4


def test_proxy_cache_streaming_replays_grounding_in_first_chunk(cache_proxy):
    client, _ctx, state = cache_proxy
    body = dict(RAG_BODY)
    body["stream"] = True

    def _collect(payload):
        started = time.perf_counter()
        with client.stream("POST", "/v1/chat/completions", json=payload) as response:
            assert response.status_code == 200
            events = [
                line.removeprefix("data: ")
                for line in response.iter_lines()
                if line.startswith("data: ")
            ]
        elapsed = time.perf_counter() - started
        assert events[-1] == "[DONE]"
        return [json.loads(event) for event in events[:-1]], elapsed

    first_payloads, first_seconds = _collect(body)
    assert state["llm_calls"] == 1
    first_grounding = first_payloads[0]["grounding"]
    assert first_grounding["cached"] is False
    assert first_grounding["sources"]
    first_text = "".join(
        str(chunk["choices"][0]["delta"].get("content") or "") for chunk in first_payloads[1:]
    )

    second_payloads, hit_seconds = _collect(body)
    assert state["llm_calls"] == 1  # served from cache
    cached_first = second_payloads[0]
    assert cached_first["choices"][0]["delta"]["role"] == "assistant"
    assert cached_first["choices"][0]["delta"]["content"] == ""
    assert cached_first["grounding"]["cached"] is True
    assert cached_first["minics"]["cached"] is True
    assert cached_first["grounding"]["sources"] == first_grounding["sources"]
    cached_text = "".join(
        str(chunk["choices"][0]["delta"].get("content") or "") for chunk in second_payloads[1:]
    )
    assert cached_text == first_text and "cuatro años" in cached_text
    print(
        f"\nF2 GATE streaming cache: first={first_seconds * 1000:.2f} ms "
        f"cached hit={hit_seconds * 1000:.2f} ms"
    )
    assert hit_seconds < 0.050


def test_proxy_cache_freshness_after_index_change(cache_proxy):
    client, ctx, state = cache_proxy
    first = client.post("/v1/chat/completions", json=RAG_BODY)
    assert first.status_code == 200
    first_sources = first.json()["grounding"]["sources"]
    assert first_sources and all(source["title"] != "Norma Nueva" for source in first_sources)
    version_before = ctx.index_version()
    assert state["llm_calls"] == 1

    new_document = ctx.documents.add_text(
        "# Norma Nueva\n\nArtículo 1. Prescripción\n\n"
        "La prescripción de la deuda tributaria tiene un plazo de cuatro años "
        "según la norma nueva.",
        title="Norma Nueva",
    )
    ctx.indexer.index_document(new_document.id)
    ctx.graph_indexer.index_document(new_document.id)
    version_after = ctx.index_version()
    assert version_after != version_before

    second = client.post("/v1/chat/completions", json=RAG_BODY)
    assert second.status_code == 200
    body = second.json()
    assert state["llm_calls"] == 2  # cache miss: index changed
    assert body["grounding"]["cached"] is False
    titles = [source["title"] for source in body["grounding"]["sources"]]
    assert "Norma Nueva" in titles  # fresh retrieval sees the new unit
    assert all(source["title"] != "Norma Nueva" for source in first_sources)


def test_proxy_cache_ttl_expiry_with_env_override(ctx, monkeypatch):
    from fastapi.testclient import TestClient

    import minics.proxy.app as proxy_app
    from minics.services.context import set_context

    for var in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "PROXY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MINICS_CACHE_ENABLED", "1")
    monkeypatch.setenv("MINICS_CACHE_TTL", "0.05")
    state = {"calls": 0}

    class _Completions:
        def create(self, **kwargs):
            state["calls"] += 1
            return _Obj(
                {
                    "id": "x",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "respuesta [1]"},
                        }
                    ],
                }
            )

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
            "cache": {"enabled": False, "ttl_seconds": 300.0},  # env overrides to enabled + 50ms
        }
    )
    document = ctx.documents.add_text("# Doc\n\nTexto de prueba sobre la materia.", title="Doc")
    ctx.indexer.index_document(document.id)
    client = TestClient(proxy_app.create_proxy_app(ctx))
    health = client.get("/health").json()
    assert health["cache"]["enabled"] is True

    assert client.post("/v1/chat/completions", json=RAG_BODY).status_code == 200
    assert client.post("/v1/chat/completions", json=RAG_BODY).status_code == 200
    assert state["calls"] == 1  # cached
    time.sleep(0.08)
    response = client.post("/v1/chat/completions", json=RAG_BODY)
    assert response.status_code == 200
    assert state["calls"] == 2  # expired → fresh call
    assert response.json()["grounding"]["cached"] is False


def test_proxy_cache_disabled_by_default_keeps_0_7_0_shape(ctx, monkeypatch):
    from fastapi.testclient import TestClient

    import minics.proxy.app as proxy_app
    from minics.services.context import set_context

    for var in (
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "PROXY_API_KEY",
        "MINICS_CACHE_ENABLED",
        "MINICS_CACHE_TTL",
    ):
        monkeypatch.delenv(var, raising=False)
    state = {"calls": 0}

    class _Completions:
        def create(self, **kwargs):
            state["calls"] += 1
            return _Obj(
                {
                    "id": "x",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "respuesta [1]"},
                        }
                    ],
                }
            )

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
    document = ctx.documents.add_text("# Doc\n\nTexto de prueba sobre la materia.", title="Doc")
    ctx.indexer.index_document(document.id)
    client = TestClient(proxy_app.create_proxy_app(ctx))
    assert client.get("/health").json()["cache"]["enabled"] is False
    first = client.post("/v1/chat/completions", json=RAG_BODY)
    second = client.post("/v1/chat/completions", json=RAG_BODY)
    assert state["calls"] == 2
    for response in (first, second):
        body = response.json()
        assert "cached" not in body["grounding"]
        assert "cached" not in body["minics"]
