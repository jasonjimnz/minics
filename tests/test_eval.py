"""minics.eval — embedded evaluation harness (F0).

Golden spans are unit based (``doc_id + unit`` / unit id) or offset based
(``start``/``end`` in the source document).  The suite runs any retriever that
follows the MiniCS retrieval shape (``RetrievalResult`` / ``to_dict()`` / list
of hit dicts) and produces a deterministic, JSON-serialisable report.
"""

from __future__ import annotations

import json

import pytest

from minics.eval import (
    EvalReport,
    EvalSuite,
    GoldenQuery,
    GoldenSpan,
    check_regression,
    compare_reports,
    load_baseline,
    save_baseline,
)


class FakeRetriever:
    """Fake store retriever: answers from a dict keyed by query."""

    def __init__(self, answers):
        self.answers = answers
        self.calls: list[tuple[str, int | None]] = []

    def retrieve(self, query: str, *, top_k: int | None = None):
        self.calls.append((query, top_k))
        answer = self.answers[query]
        return answer(query, top_k) if callable(answer) else answer


def hit(
    chunk_id: str,
    *,
    document_id: int = 1,
    title: str = "Ley 58/2003",
    unit: str = "",
    text: str = "texto del precepto",
    start: int = 0,
    end: int = 40,
    score: float = 0.5,
    channels=("vector",),
):
    return {
        "chunk_id": chunk_id,
        "document_id": document_id,
        "document_title": title,
        "unit": unit,
        "heading": unit,
        "text": text,
        "start_offset": start,
        "end_offset": end,
        "fused_score": score,
        "sources": list(channels),
    }


def result(chunks, *, citations=None, answer: str | None = None):
    payload = {"chunks": list(chunks)}
    if citations is not None:
        payload["citations"] = list(citations)
    else:
        payload["citations"] = [
            {"kind": "vector", "ref": c["chunk_id"], "title": c["document_title"]}
            for c in chunks
        ]
    if answer is not None:
        payload["answer"] = answer
    return payload


GOLDEN = [
    GoldenQuery(
        id="q-prescripcion",
        query="prescripción de la deuda tributaria plazo",
        spans=[GoldenSpan(unit="art. 68", doc_id=1)],
    ),
    GoldenQuery(
        id="q-comprobacion",
        query="facultades de comprobación de la administración",
        spans=[GoldenSpan(unit="art. 115", doc_id=1)],
    ),
    GoldenQuery(
        id="q-fuera",
        query="tipo de cambio del yen digital en Marte",
        out_of_corpus=True,
    ),
]


@pytest.fixture()
def fake_answers():
    return {
        GOLDEN[0].query: result(
            [
                hit("doc-1-chunk-0", unit="art. 68", text="art. 68 plazo de prescripción"),
                hit("doc-1-chunk-1", unit="art. 67", text="art. 67 cómputo de plazos"),
            ]
        ),
        GOLDEN[1].query: result(
            [
                hit("doc-1-chunk-2", unit="art. 115", text="art. 115 facultades comprobación"),
                hit("doc-1-chunk-3", unit="art. 116", text="art. 116 otra cosa"),
            ]
        ),
        GOLDEN[2].query: result([], citations=[], answer="no hay información en el sistema"),
    }


def test_eval_report_metrics_and_json_roundtrip(fake_answers):
    retriever = FakeRetriever(fake_answers)
    suite = EvalSuite(GOLDEN, retriever, k=2, suite_name="f0-fake")
    report = suite.run()

    assert retriever.calls[0] == (GOLDEN[0].query, 2)
    assert report.k == 2
    assert len(report.queries) == 3

    first = report.queries[0]
    assert first.id == "q-prescripcion"
    assert first.recall_at_k == pytest.approx(1.0)
    assert first.precision_at_k == pytest.approx(0.5)  # 1 matched span / 2 hits
    assert first.context_tokens > 0
    assert first.total_ms >= 0 and first.ttfb_ms >= 0
    assert first.honest is None

    assert report.metrics["recall_at_k"] == pytest.approx(1.0)
    assert report.metrics["precision_at_k"] == pytest.approx(0.5)
    assert report.metrics["valid_citation_rate"] == pytest.approx(1.0)
    assert report.metrics["honesty_rate"] == pytest.approx(1.0)
    assert report.metrics["context_tokens_mean"] > 0
    assert "total_ms_mean" in report.metrics and "ttfb_ms_mean" in report.metrics

    # JSON round-trip is lossless for quality metrics.
    payload = report.to_json()
    assert isinstance(payload, str) and "f0-fake" in payload
    restored = EvalReport.from_dict(json.loads(payload))
    assert restored.to_dict() == report.to_dict()
    assert restored.stable_metrics() == report.stable_metrics()


def test_eval_reproducible_two_runs_delta_zero(fake_answers):
    suite = EvalSuite(GOLDEN, FakeRetriever(fake_answers), k=2)
    first = suite.run()
    second = suite.run()

    assert first.stable_metrics() == second.stable_metrics()
    assert first.stable_json() == second.stable_json()
    deltas = compare_reports(first, second).deltas
    assert deltas and all(v == 0 for v in deltas.values())

    snapshot = suite.snapshot_baseline(runs=2)
    assert snapshot.runs == 2
    assert snapshot.delta == pytest.approx(0.0)
    assert snapshot.report.stable_metrics() == first.stable_metrics()


def test_eval_regression_gate_and_baseline_file(tmp_path, fake_answers):
    suite = EvalSuite(GOLDEN, FakeRetriever(fake_answers), k=2)
    report = suite.run()
    baseline_path = tmp_path / "baseline.json"
    save_baseline(report, baseline_path)
    baseline = load_baseline(baseline_path)
    assert baseline.stable_metrics() == report.stable_metrics()

    # Identical run passes the gate with zero tolerance.
    ok = check_regression(report, baseline)
    assert ok.passed is True and ok.regressions == []

    # Degraded retriever (loses the golden unit) must fail the gate.
    degraded_answers = dict(fake_answers)
    degraded_answers[GOLDEN[0].query] = result([hit("doc-1-chunk-1", unit="art. 67")])
    degraded = EvalSuite(GOLDEN, FakeRetriever(degraded_answers), k=2).run()
    failed = check_regression(degraded, baseline)
    assert failed.passed is False
    assert "recall_at_k" in failed.regressions
    assert failed.deltas["recall_at_k"] < 0


def test_eval_honesty_and_invalid_citations(fake_answers):
    # Out-of-corpus question answered from an empty result = honest.
    suite = EvalSuite(GOLDEN, FakeRetriever(fake_answers), k=2)
    report = suite.run()
    outside = next(q for q in report.queries if q.id == "q-fuera")
    assert outside.honest is True
    assert report.metrics["honesty_rate"] == pytest.approx(1.0)

    # Invented citation on an out-of-corpus question = dishonest + invalid citation.
    invented = dict(fake_answers)
    invented[GOLDEN[2].query] = result(
        [hit("doc-9-chunk-0", document_id=9, text="inventado")],
        citations=[{"kind": "vector", "ref": "doc-9-chunk-0", "title": "inventado"}],
        answer="El yen digital en Marte son 3 créditos [1].",
    )
    bad = EvalSuite(GOLDEN, FakeRetriever(invented), k=2).run()
    outside = next(q for q in bad.queries if q.id == "q-fuera")
    assert outside.honest is False
    assert bad.metrics["honesty_rate"] == pytest.approx(0.0)
    # The only invalid citation is the one invented for a question flagged out of corpus
    # with a reference that is not part of the corpus.
    assert bad.metrics["valid_citation_rate"] < 1.0


def test_eval_golden_span_matching_variants():
    golden = [
        GoldenQuery(
            id="by-unit",
            query="q1",
            spans=[GoldenSpan(unit="Artículo 68", doc_id=1)],
        ),
        GoldenQuery(
            id="by-unit-id",
            query="q2",
            spans=[GoldenSpan(unit_id="doc-1-chunk-5")],
        ),
        GoldenQuery(
            id="by-offsets",
            query="q3",
            spans=[GoldenSpan(start=100, end=180)],
        ),
        GoldenQuery(
            id="by-doc-title",
            query="q4",
            spans=[GoldenSpan(unit="art. 20", doc_id="Ley 58/2003")],
        ),
    ]
    answers = {
        "q1": result([hit("doc-1-chunk-0", unit="art. 68")]),
        "q2": result([hit("doc-1-chunk-5", unit="art. 5")]),
        "q3": result([hit("doc-1-chunk-9", start=90, end=200)]),
        "q4": result([hit("doc-2-chunk-0", document_id=2, title="Ley 58/2003", unit="art. 20")]),
    }
    report = EvalSuite(golden, FakeRetriever(answers), k=1).run()
    assert report.metrics["recall_at_k"] == pytest.approx(1.0)

    # A span outside the retrieved offsets is not a hit.
    miss = {"q3": result([hit("doc-1-chunk-9", start=0, end=50)])}
    partial = EvalSuite([golden[2]], FakeRetriever(miss), k=1).run()
    assert partial.metrics["recall_at_k"] == pytest.approx(0.0)


def test_eval_streaming_ttfb_measured():
    """A generator retriever exposes TTFB (first hit) separately from total."""
    import time

    def stream(query, top_k):
        def gen():
            time.sleep(0.02)
            yield hit("doc-1-chunk-0", unit="art. 68")
            time.sleep(0.03)
            yield hit("doc-1-chunk-1", unit="art. 67")

        return gen()

    golden = [
        GoldenQuery(id="q", query="q", spans=[GoldenSpan(unit="art. 68", doc_id=1)])
    ]
    report = EvalSuite(golden, FakeRetriever({"q": stream}), k=2).run()
    metrics = report.queries[0]
    assert metrics.ttfb_ms >= 15
    assert metrics.total_ms >= metrics.ttfb_ms + 20


def test_eval_runs_against_real_ctx_retriever(ctx, fake_embed):
    """The suite consumes a real HybridRetriever over the test store."""
    document = ctx.documents.add_text(
        "# Ley 58/2003\n\n## Artículo 68. Prescripción\n\n"
        "La deuda tributaria prescribe a los cuatro años.",
        title="Ley 58/2003",
    )
    ctx.indexer.index_document(document.id)
    golden = [
        GoldenQuery(
            id="q-prescripcion",
            query="prescripción de la deuda tributaria",
            spans=[GoldenSpan(unit="art. 68", doc_id=document.id)],
        )
    ]
    report = EvalSuite(golden, ctx.retriever, k=3, suite_name="ctx-real").run()
    assert report.queries[0].top_k_hits >= 1
    assert report.metrics["recall_at_k"] == pytest.approx(1.0)
    assert report.metrics["valid_citation_rate"] == pytest.approx(1.0)
