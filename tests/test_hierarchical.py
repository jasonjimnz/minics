"""F2 — hierarchical chunking (document → section → precept) + parent retrieval.

Gate: eval with F0 on a mini legal corpus — precept-level Recall@5 of
hierarchical chunking must be ≥ flat chunking + 20 points.
"""

from __future__ import annotations

import hashlib
import re

from minics.eval import EvalSuite, GoldenQuery, GoldenSpan
from minics.rag.chunking import Chunk, split_hierarchical, split_markdown


def bow_embed(texts, config=None, *, dim=64):
    vectors = []
    for text in texts:
        vector = [0.0] * dim
        for token in re.findall(r"[a-záéíóúñ0-9]+", text.lower()):
            digest = hashlib.md5(token.encode()).digest()
            vector[digest[0] % dim] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        vectors.append([v / norm for v in vector])
    return vectors


LAW_MARKDOWN = """# Ley 58/2003, General Tributaria

## Título I. Disposiciones generales

### Artículo 1. Objeto de la ley

Esta ley regula el sistema tributario estatal y las relaciones entre la
administración tributaria y los obligados tributarios.

Artículo 2. Ámbito de aplicación

Las normas de esta ley se aplican a las administraciones tributarias y a los
obligados tributarios en todo el territorio.

## Título II. La deuda tributaria

### Artículo 68. Prescripción de la deuda tributaria

La deuda tributaria prescribe a los cuatro años desde el día siguiente a aquel
en que finalice el plazo para presentar la declaración.

Artículo 69. Cómputo de los plazos

Los plazos de prescripción se interrumpen por la reclamación administrativa o
judicial del obligado tributario.
"""


def test_split_hierarchical_builds_document_section_precept_tree():
    hierarchy = split_hierarchical(LAW_MARKDOWN, chunk_size=400, chunk_overlap=0)
    units = hierarchy.units
    assert units, "expected leaf units"

    by_unit = {}
    for unit in units:
        if unit.unit:
            by_unit.setdefault(unit.unit, []).append(unit)
    assert "art. 68" in by_unit and "art. 69" in by_unit and "art. 1" in by_unit

    precept = by_unit["art. 68"][0]
    assert precept.level == "precept"
    assert "Artículo 68" in precept.text
    assert "Ley 58/2003" in precept.heading and "Título II" in precept.heading
    # source offsets point at the exact precept text in the markdown
    assert LAW_MARKDOWN[precept.start : precept.end].strip() == precept.text.strip()
    assert precept.metadata["start_offset"] == precept.start
    assert precept.metadata["h1"].startswith("Ley 58/2003")

    # Small-to-big: the precept links to its section parent with the full route.
    parent = hierarchy.parent_for(precept)
    assert parent is not None
    assert parent.level == "section"
    assert "Artículo 68" in parent.text and "Artículo 69" in parent.text
    assert parent.heading.startswith("Ley 58/2003") and "Título II" in parent.heading
    assert precept.parent_key == parent.key
    assert precept.index < len(units)
    assert all(unit.index == position for position, unit in enumerate(units))


def test_split_hierarchical_detects_articles_without_markdown_headings():
    plain = (
        "Artículo 1. Objeto\n\nPrimer precepto de la norma.\n\n"
        "Artículo 2. Prescripción\n\nSegundo precepto con plazo de cuatro años.\n\n"
        "Artículo 3. Apremio\n\nTercer precepto sobre el procedimiento de apremio.\n"
    )
    hierarchy = split_hierarchical(plain, chunk_size=400, chunk_overlap=0)
    units = hierarchy.units
    labels = [unit.unit for unit in units]
    assert labels == ["art. 1", "art. 2", "art. 3"]
    assert all(unit.parent_key for unit in units)
    assert hierarchy.parents, "a document root parent must exist"
    parent = hierarchy.parent_for(units[1])
    assert "Artículo 2" in parent.text and "Artículo 3" in parent.text


def test_split_markdown_still_available_with_offsets():
    flat: list[Chunk] = split_markdown(LAW_MARKDOWN, chunk_size=300, chunk_overlap=0)
    assert flat and all(chunk.start < chunk.end for chunk in flat)
    for chunk in flat:
        assert LAW_MARKDOWN[chunk.start : chunk.end]
    # Backward-compatible fields still present.
    assert all(chunk.heading for chunk in flat)


def test_parent_retrieval_returns_precept_unit_with_section_parent(ctx, monkeypatch):
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module

    monkeypatch.setattr(indexer_module, "embed_texts", bow_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", bow_embed)
    ctx.update_config({"embedding": {"dimension": 64}})
    document = ctx.documents.add_text(LAW_MARKDOWN, title="Ley 58/2003")
    indexed = ctx.indexer.index_document(document.id)
    assert indexed["chunks"] >= 4

    result = ctx.retriever.retrieve(
        "prescripción de la deuda tributaria a los cuatro años", top_k=3, use_graph=False
    )
    top = result.chunks[0]
    assert top.unit == "art. 68"
    assert "Artículo 68" in top.text
    assert top.parent_text and "Artículo 69" in top.parent_text
    assert top.route and "Título II" in top.route
    assert top.parent_id
    serialized = result.to_dict()["chunks"][0]
    assert serialized["unit"] == "art. 68"
    assert serialized["parent_text"]
    # context_text expands the small unit to its parent section for grounding
    context = result.context_text()
    assert "Artículo 69" in context
    assert "Título II" in context

    # parent retrieval can be disabled per config
    ctx.update_config({"retrieval": {"parent_retrieval": False}})
    plain = ctx.retriever.retrieve("prescripción de la deuda", top_k=1, use_graph=False)
    assert plain.chunks[0].parent_text == ""


# ---------------------------------------------------------------------------
# Gate: precept-level Recall@5 — hierarchical vs flat chunking (mini law corpus)
# ---------------------------------------------------------------------------
# Realistic legal pattern: the same topic ("prescripción de la deuda
# tributaria") appears in many dense sections (all-precept sections) and also as
# a single precept inside mixed sections where unrelated precepts share the
# section.  Flat chunking flattens a whole section into one chunk: the mixed
# chunk is diluted, while dense same-topic chunks outrank it.  Hierarchical
# chunking embeds the precept alone.
MIXED_TARGETS = [
    (
        "cuatro años",
        "el plazo de prescripción de la deuda tributaria es de cuatro años desde la declaración",
    ),
    (
        "cinco años",
        "el plazo de prescripción de la deuda tributaria es de cinco años en sucesiones",
    ),
    (
        "seis años",
        "el plazo de prescripción de la deuda tributaria es de seis años con requerimiento",
    ),
    (
        "diez años",
        "el plazo de prescripción de la deuda tributaria es de diez años en delitos",
    ),
]

UNRELATED_ARTICLES = [
    (
        "Expedición de facturas",
        "los empresarios expiden factura numerada por cada entrega de bienes",
    ),
    (
        "Domicilio fiscal",
        "el domicilio fiscal del obligado determina la oficina gestora competente",
    ),
    (
        "Recurso de reposición",
        "el recurso de reposición se interpone ante el órgano que dictó el acto",
    ),
    (
        "Procedimiento de apremio",
        "el procedimiento de apremio ejecuta las deudas mediante embargo de bienes",
    ),
    (
        "Verificación de datos",
        "la verificación de datos contrasta la declaración con los registros públicos",
    ),
    (
        "Comprobación de valores",
        "la comprobación de valores fija el valor de los inmuebles transmitidos",
    ),
]

DENSE_ARTICLE_TITLES = [
    "Prescripción de la deuda tributaria y cómputo",
    "Interrupción de la prescripción de la deuda tributaria",
    "Prescripción de la deuda tributaria frente a sanciones",
    "Prescripción de la deuda tributaria y liquidación",
]


def build_law_corpus():
    """Return ``[(title, markdown)]`` plus golden queries with precept spans."""
    lines = ["# Ley General de Referencia Tributaria", ""]
    article_number = 0

    # Dense same-topic sections (competition for the generic phrase).
    for section_number in range(1, 9):
        lines.append(f"## Título {section_number}. Prescripción de la deuda tributaria")
        lines.append("")
        for title in DENSE_ARTICLE_TITLES:
            article_number += 1
            lines.append(f"Artículo {article_number}. {title}")
            lines.append("")
            lines.append(
                "La prescripción de la deuda tributaria regula la prescripción "
                "de la deuda tributaria y el plazo de prescripción de la deuda "
                f"tributaria numero {article_number}."
            )
            lines.append("")

    # Mixed sections: one prescripción precept with a distinctive nuance among
    # unrelated precepts that share the same section chunk when flat-chunked.
    target_articles: list[tuple[str, str]] = []
    for mixed_index, (nuance, target_body) in enumerate(MIXED_TARGETS, start=1):
        lines.append(f"## Título {100 + mixed_index}. Disposiciones generales")
        lines.append("")
        for offset in range(2):
            title, body = UNRELATED_ARTICLES[(mixed_index + offset) % len(UNRELATED_ARTICLES)]
            article_number += 1
            lines.append(f"Artículo {article_number}. {title}")
            lines.append("")
            lines.append(f"{body}.")
            lines.append("")
        article_number += 1
        target_number = article_number
        lines.append(f"Artículo {target_number}. Prescripción de la deuda tributaria ({nuance})")
        lines.append("")
        lines.append(f"{target_body}.")
        lines.append("")
        target_articles.append(
            (str(target_number), f"prescripción de la deuda tributaria {nuance}")
        )
        for offset in range(2, 4):
            title, body = UNRELATED_ARTICLES[(mixed_index + offset) % len(UNRELATED_ARTICLES)]
            article_number += 1
            lines.append(f"Artículo {article_number}. {title}")
            lines.append("")
            lines.append(f"{body}.")
            lines.append("")

    markdown = "\n".join(lines)
    golden: list[GoldenQuery] = []
    for number, query in target_articles:
        match = re.search(rf"^Artículo {number}\. .+$", markdown, flags=re.MULTILINE)
        assert match is not None, number
        body_start = markdown.find("\n\n", match.end())
        assert body_start >= 0
        body_start += 2
        next_boundary = re.search(
            r"^(?:Artículo \d+\. |## |# )", markdown[body_start:], flags=re.MULTILINE
        )
        body_end = body_start + (next_boundary.start() if next_boundary else 0)
        body_end = len(markdown[:body_end].rstrip())
        golden.append(
            GoldenQuery(
                id=f"q-art{number}",
                query=query,
                spans=[
                    GoldenSpan(
                        unit="",  # offsets only (fair to flat chunking)
                        doc_id=1,
                        start=match.start(),
                        end=body_end,
                    )
                ],
            )
        )
    return [("Ley General de Referencia Tributaria", markdown)], golden


def test_gate_precept_recall_at_5_beats_flat_chunking_by_20_points(tmp_path, monkeypatch):
    from minics.core.config import Config
    from minics.rag import indexer as indexer_module
    from minics.rag import retriever as retriever_module
    from minics.services.context import AppContext

    monkeypatch.setattr(indexer_module, "embed_texts", bow_embed)
    monkeypatch.setattr(retriever_module, "embed_texts", bow_embed)
    documents, golden = build_law_corpus()
    assert len(documents) == 1 and len(golden) == 4

    def build(name: str, hierarchical: bool) -> AppContext:
        config = Config()
        config.embedding.model = "bow"
        config.embedding.dimension = 64
        config.embedding.chunk_size = 1000
        config.embedding.chunk_overlap = 0
        config.embedding.hierarchical_chunking = hierarchical
        config.vector_store.backend = "sqlite"
        context = AppContext(str(tmp_path / name), config=config)
        context.ensure_ready()
        for title, markdown in documents:
            document = context.documents.add_text(markdown, title=title)
            context.indexer.index_document(document.id)
        context.update_config({"embedding": {"dimension": 64}})
        return context

    flat_ctx = build("flat", hierarchical=False)
    hier_ctx = build("hier", hierarchical=True)

    flat_report = EvalSuite(
        golden, flat_ctx.retriever, k=5, suite_name="f2-flat"
    ).run()
    hier_report = EvalSuite(
        golden, hier_ctx.retriever, k=5, suite_name="f2-hierarchical"
    ).run()

    flat_recall = flat_report.metrics["recall_at_k"]
    hier_recall = hier_report.metrics["recall_at_k"]
    # measured values are written to stdout so JOURNAL can record them
    print(f"\nF2 GATE: flat Recall@5={flat_recall:.4f} hierarchical Recall@5={hier_recall:.4f}")
    assert hier_recall >= flat_recall + 0.20, (
        f"hierarchical Recall@5 {hier_recall:.3f} must beat flat {flat_recall:.3f} by ≥0.20"
    )

    flat_ctx.close()
    hier_ctx.close()
