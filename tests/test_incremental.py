"""F4 — incremental indexing (content-hash upsert/delete, delta re-embedding).

Gate: an incremental index of a 1K-document subset produces vectors identical to
a batch rebuild, and the work is O(delta): only changed/added units are
embedded.  Latencies are measured with ``time.perf_counter`` and printed for
JOURNAL.
"""

from __future__ import annotations

import hashlib
import re
import time

import pytest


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


def mock_identity_llm(prompt: str) -> str:
    def tag(name: str) -> str:
        match = re.search(rf"<{name}>(.*?)</{name}>", prompt, flags=re.DOTALL)
        return (match.group(1) if match else "").strip().replace("\n", " ")

    return " — ".join(
        part
        for part in (tag("documento"), tag("ruta"), tag("unidad"))
        if part
    )


@pytest.fixture()
def counting_embed(monkeypatch):
    """Count embedded texts and batches while keeping deterministic vectors."""
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module

    state = {"calls": 0, "texts": 0, "batches": []}

    def _embed(texts, config=None, **kwargs):
        state["calls"] += 1
        state["texts"] += len(texts)
        state["batches"].append(len(texts))
        return bow_embed(texts, config, dim=32)

    monkeypatch.setattr(indexer_module, "embed_texts", _embed)
    monkeypatch.setattr(retriever_module, "embed_texts", _embed)
    return state


def vectors_by_unit(store) -> dict[tuple, tuple]:
    """Vectors keyed by (title, chunk_index, start_offset) — id-independent."""
    ids = store.all_ids()
    vectors = store.embeddings(ids)
    got = store.get(ids)
    out: dict[tuple, tuple] = {}
    for _identifier, vector, document, metadata in zip(
        ids, vectors, got["documents"], got["metadatas"], strict=True
    ):
        key = (
            metadata.get("title"),
            metadata.get("chunk_index"),
            metadata.get("start_offset"),
        )
        out[key] = (tuple(round(v, 9) for v in vector), document)
    return out


def test_incremental_index_delta_and_full_rebuild_parity(tmp_path, counting_embed):
    from minics.core.config import Config
    from minics.services.context import AppContext

    def build(name: str) -> AppContext:
        config = Config()
        config.embedding.model = "bow"
        config.embedding.dimension = 32
        config.embedding.chunk_size = 1000
        config.embedding.chunk_overlap = 0
        config.vector_store.backend = "sqlite"
        context = AppContext(str(tmp_path / name), config=config)
        context.ensure_ready()
        return context

    def markdown(tag: str) -> str:
        return (
            f"# Norma {tag}\n\n## Título I. Materia\n\n"
            f"Artículo 1. Objeto\n\nContenido del precepto {tag} sobre la materia.\n\n"
            f"Artículo 2. Plazo\n\nEl plazo del precepto {tag} es de cuatro años.\n"
        )

    ctx = build("incr")
    docs = [
        ctx.documents.add_text(markdown(f"d{i}"), title=f"Norma {i}") for i in range(6)
    ]

    first = ctx.indexer.incremental_index()
    assert first["documents"] == 6
    assert first["changed_docs"] == 6 and first["unchanged_docs"] == 0
    assert first["embedded_units"] == first["total_units"] > 0
    assert first["reused_units"] == 0
    assert counting_embed["texts"] == first["embedded_units"]

    # Full batch rebuild in a separate context for parity.
    batch = build("batch")
    for i in range(6):
        document = batch.documents.add_text(markdown(f"d{i}"), title=f"Norma {i}")
        batch.indexer.index_document(document.id)
    ids = sorted(ctx.vectorstore.all_ids())
    assert sorted(batch.vectorstore.all_ids()) == ids
    assert vectors_by_unit(ctx.vectorstore) == vectors_by_unit(batch.vectorstore)

    # Second run: nothing changed -> 0 embeddings.
    counting_embed["texts"] = 0
    counting_embed["calls"] = 0
    second = ctx.indexer.incremental_index()
    assert second["embedded_units"] == 0 and second["changed_docs"] == 0
    assert second["reused_units"] == first["total_units"]
    assert counting_embed["texts"] == 0 and counting_embed["calls"] == 0

    # Delta: edit doc 0, add one doc, delete one doc.
    ctx.documents.write_markdown(
        docs[0].id,
        "# Norma d0-edited\n\n## Título I. Materia\n\n"
        "Artículo 1. Objeto\n\nContenido del precepto d0-editado.\n",
    )
    added = ctx.documents.add_text(markdown("new"), title="Norma nueva")
    removed = docs[5]
    ctx.documents.delete(removed.id)  # must clear its index too
    assert not ctx.vectorstore.exists([f"doc-{removed.id}-chunk-0"])

    counting_embed["texts"] = 0
    counting_embed["calls"] = 0
    delta = ctx.indexer.incremental_index()
    assert delta["documents"] == 6  # 6 - 1 deleted + 1 added
    assert delta["changed_docs"] == 2  # the edited and the added doc
    assert delta["unchanged_docs"] == 4
    # the edited doc had 2 units and now has 1: 1 new unit + 2 added-doc units
    assert delta["embedded_units"] == 3
    assert counting_embed["texts"] == 3
    assert delta["deleted_units"] == 1
    assert delta["reused_units"] == 8

    # Parity against a fresh batch rebuild of the final corpus.
    ctx_close = ctx
    final_docs = [(d.title, ctx.documents.read_markdown(d.id)) for d in ctx.documents.list()]
    final_docs.sort(key=lambda item: item[0])
    rebatch = build("rebatch")
    for title, body in final_docs:
        document = rebatch.documents.add_text(body, title=title)
        rebatch.indexer.index_document(document.id)
    ctx_ids = sorted(ctx.vectorstore.all_ids())
    assert len(ctx_ids) == len(rebatch.vectorstore.all_ids())
    assert vectors_by_unit(ctx.vectorstore) == vectors_by_unit(rebatch.vectorstore)
    assert f"doc-{added.id}-chunk-0" in ctx_ids
    assert f"doc-{removed.id}-chunk-0" not in ctx_ids

    ctx_close.close()
    batch.close()
    rebatch.close()


def test_incremental_with_contextual_reuses_contextualized_units(tmp_path, counting_embed):
    from minics.core.config import Config
    from minics.services.context import AppContext

    config = Config()
    config.embedding.model = "bow"
    config.embedding.dimension = 32
    config.embedding.chunk_size = 1000
    config.embedding.chunk_overlap = 0
    config.vector_store.backend = "sqlite"
    ctx = AppContext(str(tmp_path / "ctx"), config=config)
    ctx.ensure_ready()

    def markdown(tag: str) -> str:
        return f"# Norma {tag}\n\n## Título I\n\nArtículo 1. Objeto\n\nContenido {tag}.\n"

    docs = [ctx.documents.add_text(markdown(f"c{i}"), title=f"Norma {i}") for i in range(3)]
    ctx.indexer.incremental_index()
    counting_embed["texts"] = 0
    first = ctx.indexer.incremental_index(
        contextual=True, llm=mock_identity_llm, batch_size=2
    )
    assert first["embedded_units"] == 3
    assert counting_embed["texts"] == 3

    # Re-run with contextual=True: nothing changed -> no LLM / no embeddings.
    counting_embed["texts"] = 0
    again = ctx.indexer.incremental_index(contextual=True, llm=mock_identity_llm)
    assert again["embedded_units"] == 0 and counting_embed["texts"] == 0

    # Edit one document: only its unit is re-contextualized and re-embedded.
    ctx.documents.write_markdown(docs[1].id, markdown("c1-edited"))
    counting_embed["texts"] = 0
    delta = ctx.indexer.incremental_index(contextual=True, llm=mock_identity_llm)
    assert delta["embedded_units"] == 1
    assert counting_embed["texts"] == 1
    # untouched units keep their contextualized document in the store
    unchanged_id = f"doc-{docs[0].id}-chunk-0"
    got = ctx.vectorstore.get([unchanged_id])
    assert got["documents"][0].startswith("Norma 0")
    ctx.close()


def test_gate_incremental_1k_docs_identical_to_batch_and_o_delta(tmp_path, counting_embed):
    from minics.core.config import Config
    from minics.services.context import AppContext

    def build(name: str) -> AppContext:
        config = Config()
        config.embedding.model = "bow"
        config.embedding.dimension = 32
        config.embedding.chunk_size = 1000
        config.embedding.chunk_overlap = 0
        config.vector_store.backend = "sqlite"
        context = AppContext(str(tmp_path / name), config=config)
        context.ensure_ready()
        return context

    def markdown(number: int, suffix: str = "") -> str:
        return (
            f"# Norma {number}\n\nArtículo {number}. Objeto\n\n"
            f"El precepto {number} regula la materia {number} y su alcance{suffix}.\n"
        )

    total = 1000
    ctx = build("incr-1k")
    docs = [
        ctx.documents.add_text(markdown(number), title=f"Norma {number}")
        for number in range(total)
    ]

    # Batch rebuild of the same corpus (separate context).
    batch = build("batch-1k")
    counting_embed["texts"] = 0
    counting_embed["calls"] = 0
    batch_start = time.perf_counter()
    for number in range(total):
        document = batch.documents.add_text(markdown(number), title=f"Norma {number}")
        batch.indexer.index_document(document.id)
    batch_seconds = time.perf_counter() - batch_start
    batch_embedded = counting_embed["texts"]
    batch_embed_calls = counting_embed["calls"]

    counting_embed["texts"] = 0
    counting_embed["calls"] = 0
    first_start = time.perf_counter()
    first = ctx.indexer.incremental_index()
    first_seconds = time.perf_counter() - first_start
    assert first["documents"] == total
    assert first["embedded_units"] == batch_embedded
    assert counting_embed["texts"] == batch_embedded

    assert sorted(ctx.vectorstore.all_ids()) == sorted(batch.vectorstore.all_ids())
    assert vectors_by_unit(ctx.vectorstore) == vectors_by_unit(batch.vectorstore)

    # Delta: modify 5 docs, add 5 docs, delete 5 docs.
    for number in (10, 20, 30, 40, 50):
        ctx.documents.write_markdown(docs[number].id, markdown(number, " actualizado"))
    for number in range(total, total + 5):
        ctx.documents.add_text(markdown(number), title=f"Norma {number}")
    for number in (60, 70, 80, 90, 100):
        ctx.documents.delete(docs[number].id)

    counting_embed["texts"] = 0
    counting_embed["calls"] = 0
    counting_embed["batches"] = []
    delta_start = time.perf_counter()
    delta = ctx.indexer.incremental_index()
    delta_seconds = time.perf_counter() - delta_start
    delta_embedded = counting_embed["texts"]
    delta_embed_calls = counting_embed["calls"]

    assert delta["documents"] == total
    assert delta["changed_docs"] == 10  # 5 edited + 5 added
    assert delta["unchanged_docs"] == total - 10
    assert delta_embedded == 10  # one unit per touched document
    assert delta_embedded == delta["embedded_units"]
    assert delta_embedded < batch_embedded * 0.02  # O(delta), not O(corpus)

    # Vectors identical to a fresh batch rebuild of the final corpus.
    final_docs = sorted(
        ((d.title, ctx.documents.read_markdown(d.id)) for d in ctx.documents.list()),
        key=lambda item: item[0],
    )
    rebatch = build("rebatch-1k")
    for title, body in final_docs:
        document = rebatch.documents.add_text(body, title=title)
        rebatch.indexer.index_document(document.id)
    ctx_ids = sorted(ctx.vectorstore.all_ids())
    assert len(ctx_ids) == len(rebatch.vectorstore.all_ids()) == total
    assert vectors_by_unit(ctx.vectorstore) == vectors_by_unit(rebatch.vectorstore)

    print(
        f"\nF4 GATE: 1K docs batch={batch_seconds * 1000:.1f} ms "
        f"({batch_embedded} units, {batch_embed_calls} embed calls) | "
        f"incremental first={first_seconds * 1000:.1f} ms | "
        f"delta={delta_seconds * 1000:.1f} ms ({delta_embedded} units, "
        f"{delta_embed_calls} embed call(s))"
    )
    # O(delta): the delta run must be far cheaper than the batch rebuild.
    assert delta_seconds < batch_seconds * 0.5
    assert delta_embedded * 10 < batch_embedded
    ctx.close()
    batch.close()
    rebatch.close()
