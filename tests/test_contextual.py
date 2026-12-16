"""F3 — contextual chunking (Anthropic Contextual Retrieval).

``contextualize_units(doc, llm)`` prepends an identity phrase to every unit
(document — route — precept — topic).  Re-embedding is batched and incremental:
only units whose contextual text changed are re-embedded, in the same collection
with the same model/dimension, never as a full hot re-index.

Gate: eval with F0/F2 — top-20 failure rate (queries whose top-20 has no golden
span) improved vs F2 (target −40% relative; real measurement recorded in JOURNAL).
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest

from minics.eval import EvalSuite, GoldenQuery, GoldenSpan


def bow_embed(texts, config=None, *, dim=64):
    vectors = []
    for text in texts:
        vector = [0.0] * dim
        for token in re.findall(r"[a-záéíóúñ0-9/]+", text.lower()):
            digest = hashlib.md5(token.encode()).digest()
            vector[digest[0] % dim] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        vectors.append([v / norm for v in vector])
    return vectors


def mock_identity_llm(prompt: str) -> str:
    """Deterministic mock LLM: builds the identity phrase from prompt tags."""
    def tag(name: str) -> str:
        match = re.search(rf"<{name}>(.*?)</{name}>", prompt, flags=re.DOTALL)
        return (match.group(1) if match else "").strip().replace("\n", " ")

    document = tag("documento") or "Documento"
    route = tag("ruta")
    unit = tag("unidad")
    parts = [document]
    if route and route != document:
        parts.append(route)
    if unit:
        parts.append(unit)
    return " — ".join(parts)


# ---------------------------------------------------------------------------
# contextualize_units
# ---------------------------------------------------------------------------
def test_contextualize_units_prepends_identity_phrase_per_unit():
    from minics.rag.contextual import contextualize_units

    units = [
        {
            "chunk_id": "doc-1-chunk-0",
            "unit": "art. 68",
            "heading": "Ley 58/2003 › Título II › Artículo 68. Prescripción",
            "text": "La deuda tributaria prescribe a los cuatro años.",
            "start_offset": 0,
            "end_offset": 48,
        },
        {
            "chunk_id": "doc-1-chunk-1",
            "unit": "art. 69",
            "heading": "Ley 58/2003 › Título II › Artículo 69. Cómputo",
            "text": "Los plazos se interrumpen por la reclamación.",
        },
    ]
    prompts: list[str] = []

    def llm(prompt: str) -> str:
        prompts.append(prompt)
        return mock_identity_llm(prompt)

    results = contextualize_units(
        {"title": "Ley 58/2003", "route": "Ley 58/2003 › Título II"}, units, llm
    )
    assert len(results) == 2
    first = results[0]
    assert first.chunk_id == "doc-1-chunk-0"
    assert first.identity.startswith("Ley 58/2003")
    assert "art. 68" in first.identity
    assert first.contextual_text.startswith(first.identity)
    assert first.contextual_text.endswith(units[0]["text"])
    # prompt carries the identity material the LLM needs
    assert "<documento>Ley 58/2003</documento>" in prompts[0]
    assert "art. 68" in prompts[0] and "cuatro años" in prompts[0]


def test_contextualize_units_falls_back_when_llm_fails():
    from minics.llm.client import LLMError
    from minics.rag.contextual import contextualize_units

    def broken_llm(prompt: str) -> str:
        raise LLMError("endpoint down")

    units = [{"chunk_id": "c1", "unit": "art. 5", "heading": "Ley X › Título I", "text": "Texto."}]
    results = contextualize_units({"title": "Ley X"}, units, broken_llm)
    assert results[0].identity
    assert "art. 5" in results[0].identity
    assert results[0].contextual_text.startswith(results[0].identity)

    # No LLM at all -> deterministic identity from metadata.
    fallback = contextualize_units({"title": "Ley X"}, units, None)
    assert fallback[0].identity and "Ley X" in fallback[0].identity


# ---------------------------------------------------------------------------
# env LLM client (OpenAI-compatible, shared with the F5 proxy)
# ---------------------------------------------------------------------------
def test_env_llm_settings_and_client_headers(monkeypatch):
    from minics.llm.env_client import build_env_llm_client, env_llm_settings, has_env_llm

    monkeypatch.setenv("LLM_BASE_URL", "https://cloud.example/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_MODEL", "cloud-model")
    monkeypatch.setenv("LLM_ACCOUNT_ID", "acc-42")
    monkeypatch.setenv("LLM_EXTRA_HEADERS", json.dumps({"X-Custom": "yes"}))
    settings = env_llm_settings()
    assert settings.base_url == "https://cloud.example/v1"
    assert settings.api_key == "sk-test"
    assert settings.model == "cloud-model"
    assert settings.extra_headers["X-Account-Id"] == "acc-42"
    assert settings.extra_headers["X-Custom"] == "yes"
    assert has_env_llm() is True

    client = build_env_llm_client()
    headers = dict(client._custom_headers)
    assert headers.get("X-Account-Id") == "acc-42"
    assert headers.get("X-Custom") == "yes"
    assert str(client.base_url).startswith("https://cloud.example/v1")

    monkeypatch.delenv("LLM_BASE_URL")
    assert has_env_llm() is False
    from minics.llm.client import LLMError

    with pytest.raises(LLMError):
        build_env_llm_client()


def test_complete_with_env_llm_uses_mock_client(monkeypatch):
    from minics.llm.env_client import complete_with_env_llm

    captured = {}

    class _Msg:
        content = "identidad"

    class _Choice:
        message = _Msg()

    class _Resp:
        choices = [_Choice()]

    class _Completions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Resp()

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    monkeypatch.setenv("LLM_BASE_URL", "https://cloud.example/v1")
    monkeypatch.setenv("LLM_MODEL", "cloud-model")
    monkeypatch.setenv("LLM_API_KEY", "sk")
    text = complete_with_env_llm("hola", client=_Client())
    assert text == "identidad"
    assert captured["model"] == "cloud-model"
    assert captured["messages"][-1]["content"] == "hola"


# ---------------------------------------------------------------------------
# indexer: batched, incremental re-embedding in the same collection
# ---------------------------------------------------------------------------
def test_contextualize_document_reembeds_batched_and_incrementally(ctx, monkeypatch):
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module

    calls: list[list[str]] = []

    def counting_embed(texts, config=None, **kwargs):
        calls.append(list(texts))
        return bow_embed(texts, config, dim=64)

    monkeypatch.setattr(indexer_module, "embed_texts", counting_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", counting_embed)
    ctx.update_config({"embedding": {"dimension": 64}})

    markdown = (
        "# Ley 58/2003\n\n## Título II. Deuda tributaria\n\n"
        "Artículo 68. Prescripción\n\nLa deuda prescribe a los cuatro años.\n\n"
        "Artículo 69. Cómputo\n\nLos plazos se interrumpen por la reclamación.\n\n"
        "Artículo 70. Interrupción\n\nLa interrupción requiere notificación.\n"
    )
    document = ctx.documents.add_text(markdown, title="Ley 58/2003")
    ctx.indexer.index_document(document.id)
    initial_calls = len(calls)
    store = ctx.vectorstore
    ids_before = set(store.get(sorted(store.exists(
        [f"doc-{document.id}-chunk-{i}" for i in range(3)]
    )))["ids"])
    count_before = store.count()

    calls.clear()
    stats = ctx.indexer.contextualize_document(
        document.id, llm=mock_identity_llm, batch_size=2
    )
    assert stats["units"] == 3
    assert stats["embedded"] == 3
    assert stats["reused"] == 0
    assert stats["batches"] == 2  # 3 units, batch_size=2 -> 2 batches
    assert len(calls) == 2 and [len(call) for call in calls] == [2, 1]
    assert all(text.startswith("Ley 58/2003") for call in calls for text in call)
    # same collection, same unit ids, count unchanged (no mass re-index/delete)
    assert store.count() == count_before
    assert ids_before == set(
        store.get([f"doc-{document.id}-chunk-{i}" for i in range(3)])["ids"]
    )
    documents = store.get(
        [f"doc-{document.id}-chunk-{i}" for i in range(3)]
    )["documents"]
    assert all(doc.startswith("Ley 58/2003") for doc in documents)

    # Incremental: a second run embeds nothing and reuses every unit.
    calls.clear()
    again = ctx.indexer.contextualize_document(
        document.id, llm=mock_identity_llm, batch_size=2
    )
    assert again["embedded"] == 0
    assert again["reused"] == 3
    assert calls == []

    # Changing one unit's canonical text re-embeds only that unit.
    row = next(
        chunk
        for chunk in ctx.indexer.chunks.list_for_document(document.id)
        if chunk.index == 1
    )
    row.text = "Los plazos se interrumpen por la reclamación expresa."
    ctx.indexer.chunks.update(row)
    calls.clear()
    delta = ctx.indexer.contextualize_document(
        document.id, llm=mock_identity_llm, batch_size=2
    )
    assert delta["embedded"] == 1
    assert delta["reused"] == 2
    assert len(calls) == 1 and len(calls[0]) == 1
    assert stats["units"] == 3
    assert initial_calls >= 1

    # retrieval still resolves the unit and its parent route
    result = ctx.retriever.retrieve("prescripción deuda cuatro años", top_k=2, use_graph=False)
    assert result.chunks
    assert result.chunks[0].unit == "art. 68"


# ---------------------------------------------------------------------------
# Gate: top-20 failure rate — F2 hierarchical vs F3 contextual
# ---------------------------------------------------------------------------
LAWS = [
    ("Ley 58/2003", "General Tributaria"),
    ("Ley 29/1987", "Impuesto sobre Sucesiones"),
    ("Ley 37/1992", "Impuesto sobre el Valor Añadido"),
    ("Ley 27/2014", "Impuesto sobre Sociedades"),
    ("Ley 35/2006", "Impuesto sobre la Renta"),
    ("Ley 38/1992", "Impuestos Especiales"),
]
SECTIONS = [
    ("Título I. Disposiciones generales", "objeto ámbito principios"),
    ("Título II. La deuda tributaria", "deuda tributaria prescripción plazo"),
    ("Título III. La aplicación de los tributos", "aplicación tributos comprobación"),
    ("Título IV. La recaudación", "recaudación apremio embargo voluntario"),
]
#: Context-elided article bodies (no law/section names — that is the point).
BODIES = [
    "El plazo será de cuatro años desde la declaración presentada por el obligado.",
    "El plazo será de cinco años desde la declaración presentada por el obligado.",
    "El órgano competente resolverá en el plazo de seis meses.",
    "La sanción será del diez por ciento de la base imponible.",
    "El ingreso se realizará en el periodo voluntario de dos meses.",
]
ARTICLES_PER_SECTION = 5


def build_contextual_corpus():
    documents: list[tuple[str, str]] = []
    golden: list[GoldenQuery] = []
    body_index = 0
    for _doc_id, (law_number, law_title) in enumerate(LAWS, start=1):
        lines = [f"# {law_number} {law_title}", ""]
        number = 0
        for section_title, _ in SECTIONS:
            lines.append(f"## {section_title}")
            lines.append("")
            for _ in range(ARTICLES_PER_SECTION):
                number += 1
                body = BODIES[body_index % len(BODIES)]
                body_index += 1
                lines.append(f"Artículo {number}. Precepto {number}")
                lines.append("")
                lines.append(body)
                lines.append("")
        markdown = "\n".join(lines)
        documents.append((f"{law_number} {law_title}", markdown))

    # One golden query per (law, section, one article of that section):
    # the query names the law and section (context) + the article body.
    article_id = 0
    for doc_id, (_law_number, _law_title) in enumerate(LAWS, start=1):
        title, markdown = documents[doc_id - 1]
        number = 0
        for section_index, (section_title, _) in enumerate(SECTIONS):
            for position in range(ARTICLES_PER_SECTION):
                number += 1
                article_id += 1
                if position != section_index % ARTICLES_PER_SECTION:
                    continue
                match = re.search(rf"^Artículo {number}\. .+$", markdown, flags=re.MULTILINE)
                assert match is not None
                body = BODIES[article_id % len(BODIES)]
                body_start = markdown.find("\n\n", match.end()) + 2
                body_end = body_start + len(markdown[body_start:].split("\n")[0])
                if body not in markdown[body_start:body_end]:
                    # take the actual body from the markdown for the span
                    body = markdown[body_start:body_end].strip()
                golden.append(
                    GoldenQuery(
                        id=f"d{doc_id}-art{number}",
                        query=f"{title} {section_title} {body}",
                        spans=[
                            GoldenSpan(
                                unit="",
                                doc_id=doc_id,
                                start=match.start(),
                                end=body_end,
                            )
                        ],
                    )
                )
    return documents, golden


def test_gate_top20_failure_rate_improved_by_contextualization(tmp_path, monkeypatch):
    from minics.core.config import Config
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module
    from minics.services.context import AppContext

    monkeypatch.setattr(indexer_module, "embed_texts", bow_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", bow_embed)
    documents, golden = build_contextual_corpus()
    assert len(documents) == len(LAWS) and len(golden) == len(LAWS) * len(SECTIONS)

    config = Config()
    config.embedding.model = "bow"
    config.embedding.dimension = 64
    config.embedding.chunk_size = 1000
    config.embedding.chunk_overlap = 0
    config.vector_store.backend = "sqlite"
    context = AppContext(str(tmp_path / "f3"), config=config)
    context.ensure_ready()
    doc_ids = []
    for title, markdown in documents:
        document = context.documents.add_text(markdown, title=title)
        context.indexer.index_document(document.id)
        doc_ids.append(document.id)
    context.update_config({"embedding": {"dimension": 64}})

    baseline_report = EvalSuite(golden, context.retriever, k=20, suite_name="f3-baseline").run()
    baseline_failure = 1.0 - baseline_report.metrics["recall_at_k"]

    # Contextualize every document (mock LLM), batched + incremental.
    for document_id in doc_ids:
        context.indexer.contextualize_document(
            document_id, llm=mock_identity_llm, batch_size=16
        )

    contextual_report = EvalSuite(golden, context.retriever, k=20, suite_name="f3-contextual").run()
    contextual_failure = 1.0 - contextual_report.metrics["recall_at_k"]

    print(
        f"\nF3 GATE: failure@20 baseline={baseline_failure:.4f} "
        f"contextual={contextual_failure:.4f}"
    )
    assert contextual_failure < baseline_failure, (
        f"contextual failure@20 {contextual_failure:.3f} must improve on F2 "
        f"baseline {baseline_failure:.3f}"
    )
    context.close()
