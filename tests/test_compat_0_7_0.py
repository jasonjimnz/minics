"""Behavior contract tests fixing the 0.7.0 public surface against current code.

These tests exercise the actual runtime behaviour of the public API that
existed in 0.7.0 (frozen in ``tests/compat/surface_0_7_0.json``): they must stay
green forever within the 0.8.x series (additions only).
"""

from __future__ import annotations

import json

import pytest


# ---------------------------------------------------------------------------
# minics.rag — fusion contract, chunking, stores, retriever
# ---------------------------------------------------------------------------
def test_fuse_hit_lists_public_contract_0_7_0():
    from minics.rag import fuse_hit_lists

    lists = {
        "semantic": [{"chunk_id": "a", "text": "A"}, {"chunk_id": "b", "text": "B"}],
        "text": [{"chunk_id": "b", "heading": "H"}, {"chunk_id": "c", "text": "C"}],
    }
    fused = fuse_hit_lists(lists, key="chunk_id", k=60, weights={"semantic": 1.0, "text": 2.0})
    assert fused[0]["chunk_id"] == "b"
    by_id = {hit["chunk_id"]: hit for hit in fused}
    assert by_id["b"]["fused_score"] == pytest.approx(1 / 62 + 2 / 61)
    assert by_id["b"]["ranks"] == {"semantic": 2, "text": 1}
    assert by_id["b"]["sources"] == ["semantic", "text"]
    assert fuse_hit_lists(lists, weights={"semantic": 0.0, "text": 0.0}) == []


def test_rag_chunking_contract_0_7_0():
    from minics.rag import Chunk, estimate_tokens, split_hierarchical, split_markdown, split_text

    markdown = (
        "# Ley 58/2003\n\n## Título II\n\nArtículo 68. Prescripción\n\n"
        "La deuda prescribe a los cuatro años.\n"
    )
    flat = split_markdown(markdown, chunk_size=400, chunk_overlap=0)
    assert flat and all(isinstance(chunk, Chunk) for chunk in flat)
    assert all(chunk.start <= chunk.end for chunk in flat)
    hierarchy = split_hierarchical(markdown, chunk_size=400, chunk_overlap=0)
    units = hierarchy.units
    assert any(unit.unit == "art. 68" and unit.level == "precept" for unit in units)
    assert hierarchy.parent_for(units[0]) is not None
    plain = split_text("uno dos tres", chunk_size=100, chunk_overlap=0)
    assert plain and estimate_tokens("abcd") >= 1


def test_vectorstore_contract_0_7_0(tmp_path):
    from minics.rag import VectorStore, VectorStoreError

    store = VectorStore(tmp_path / "db", backend="sqlite", dimension=4)
    assert store.backend == "sqlite"
    ids = ["doc-1-chunk-0", "doc-1-chunk-1"]
    vectors = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
    assert store.upsert(ids, vectors, documents=["a", "b"], metadatas=[{"document_id": 1}] * 2) == 2
    hits = store.query([1.0, 0.0, 0.0, 0.0], n_results=2)
    assert hits[0]["id"] == "doc-1-chunk-0"
    for field in ("id", "document", "metadata", "distance", "score"):
        assert field in hits[0]
    assert store.count() == 2 and store.exists(ids) == ids
    assert sorted(store.all_ids()) == sorted(ids)
    assert len(store.embeddings(ids)) == 2
    store.delete_document(1)
    assert store.count() == 0
    store.reset()
    with pytest.raises(VectorStoreError):
        VectorStore(tmp_path / "x", backend="does-not-exist")
    with pytest.raises(VectorStoreError):
        store.upsert(["x"], [[1.0], [2.0]])


def test_retriever_contract_0_7_0(ctx, fake_embed):
    document = ctx.documents.add_text(
        "# Ley 58/2003\n\nArtículo 68. Prescripción\n\n"
        "La deuda tributaria prescribe a los cuatro años.",
        title="Ley 58/2003",
    )
    ctx.indexer.index_document(document.id)
    ctx.graph_indexer.index_document(document.id)
    result = ctx.retriever.retrieve(
        "prescripción de la deuda tributaria", top_k=3, use_rag=True, use_graph=True
    )
    assert result.chunks
    diagnostics = result.diagnostics
    for key in ("vector_hits", "graph_hits", "channels", "rerank", "rerank_reason"):
        assert key in diagnostics
    chunk = result.chunks[0]
    assert chunk.chunk_id and chunk.document_id
    payload = result.to_dict()
    assert "chunks" in payload and "citations" in payload
    assert result.context_text()


def test_contextualize_units_contract_0_7_0():
    from minics.rag.contextual import contextualize_units

    units = [
        {"chunk_id": "c1", "unit": "art. 68", "heading": "Ley X › Título II", "text": "Texto."}
    ]
    results = contextualize_units({"title": "Ley X"}, units, None)
    assert results[0].chunk_id == "c1"
    assert results[0].identity and "Ley X" in results[0].identity
    assert results[0].contextual_text.startswith(results[0].identity)


# ---------------------------------------------------------------------------
# minics.eval — EvalSuite / EvalReport contract
# ---------------------------------------------------------------------------
def test_eval_suite_contract_0_7_0():
    from minics.eval import (
        EvalReport,
        EvalSuite,
        GoldenQuery,
        GoldenSpan,
        check_regression,
        compare_reports,
    )

    class _Retriever:
        def retrieve(self, query: str, *, top_k: int = 5):
            return {
                "chunks": [
                    {
                        "chunk_id": "doc-1-chunk-0",
                        "document_id": 1,
                        "document_title": "Ley",
                        "unit": "art. 68",
                        "text": "La deuda prescribe a los cuatro años.",
                    }
                ],
                "citations": [{"ref": "doc-1-chunk-0", "title": "Ley"}],
            }

    golden = [
        GoldenQuery(
            id="q1",
            query="prescripción",
            spans=[GoldenSpan(unit="art. 68", doc_id=1)],
        )
    ]
    report = EvalSuite(golden, _Retriever(), k=2, suite_name="compat").run()
    payload = json.loads(report.to_json())
    assert payload["suite"] == "compat"
    restored = EvalReport.from_dict(payload)
    assert restored.stable_metrics() == report.stable_metrics()
    assert report.metrics["recall_at_k"] == pytest.approx(1.0)
    assert report.metrics["valid_citation_rate"] == pytest.approx(1.0)
    assert all(value == 0 for value in compare_reports(report, restored).deltas.values())
    assert check_regression(report, restored).passed is True


# ---------------------------------------------------------------------------
# minics.proxy — OpenAI-compatible app contract (legacy `minics` block)
# ---------------------------------------------------------------------------
def test_proxy_legacy_contract_0_7_0(ctx, monkeypatch):
    from fastapi.testclient import TestClient

    import minics.proxy.app as proxy_app
    from minics.proxy import create_proxy_app, run_proxy
    from minics.proxy.schemas import ChatCompletionRequest

    assert callable(create_proxy_app) and callable(run_proxy)
    request = ChatCompletionRequest.model_validate(
        {
            "model": "m",
            "messages": [{"role": "user", "content": "hi"}],
            "frequency_penalty": 0.5,
            "unknown_future_field": {"a": 1},
        }
    )
    assert request.messages[0].content == "hi" and request.minics is None

    captured: list[dict] = []

    class _Obj:
        def __init__(self, data):
            self._data = data

        def model_dump(self, exclude_none=True):
            return self._data

    class _Completions:
        def create(self, **kwargs):
            captured.append(kwargs)
            if kwargs.get("stream"):
                return iter(
                    [
                        _Obj(
                            {
                                "id": "x",
                                "object": "chat.completion.chunk",
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": "hola"},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                        )
                    ]
                )
            return _Obj(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "fake",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "answer to: proxy"},
                        }
                    ],
                }
            )

    class _Client:
        def __init__(self):
            self.chat = type("Chat", (), {})()
            self.chat.completions = _Completions()

    for var in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "PROXY_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(proxy_app, "build_openai_client", lambda config=None, **kw: _Client())
    ctx.update_config(
        {
            "llm": {"base_url": "http://fake.local/v1", "model": "fake", "api_key": "test"},
            "embedding": {"model": "fake-embed", "dimension": 8},
            "vector_store": {"backend": "sqlite"},
        }
    )
    document = ctx.documents.add_text(
        "# Proxy Doc\n\nThe proxy injects retrieved context before calling the LLM.",
        title="Proxy Doc",
    )
    ctx.indexer.index_document(document.id)
    client = TestClient(create_proxy_app(ctx))

    # legacy non-streaming request (no `rag` block): grounded with `minics` block
    response = client.post(
        "/v1/chat/completions",
        json={"model": "fake", "messages": [{"role": "user", "content": "proxy injects?"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["minics"]["grounded"] is True
    assert body["minics"]["retrieval"]["documents"][0]["title"] == "Proxy Doc"
    assert "References:" in captured[0]["messages"][0]["content"]

    # legacy streaming: `minics` rides on the first upstream chunk
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "proxy injects?"}], "stream": True},
    ) as stream_response:
        assert stream_response.status_code == 200
        events = [
            line.removeprefix("data: ")
            for line in stream_response.iter_lines()
            if line.startswith("data: ")
        ]
    assert events[-1] == "[DONE]"
    first = json.loads(events[0])
    assert first["minics"]["grounded"] is True
    assert first["choices"][0]["delta"]["content"] == "hola"
