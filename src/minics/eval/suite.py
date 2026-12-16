"""EvalSuite — run golden queries against any MiniCS-shaped retriever."""

from __future__ import annotations

import re
import time
import types
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from minics.eval.golden import GoldenQuery, GoldenSpan, coerce_golden
from minics.eval.report import (
    EvalReport,
    QueryMetrics,
    compare_reports,
    save_baseline,
)
from minics.rag.chunking import estimate_tokens

_CITATION_MARK = re.compile(r"\[\d+\]")


@dataclass
class BaselineSnapshot:
    """Two (or more) runs whose quality metrics are compared for delta == 0."""

    report: EvalReport
    runs: int
    delta: float


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(0.95 * (len(ordered) - 1))))
    return float(ordered[index])


def _normalise_hit(hit: Any) -> dict[str, Any]:
    if not isinstance(hit, dict):
        if hasattr(hit, "to_dict"):
            hit = hit.to_dict()
        else:  # pragma: no cover - defensive
            hit = vars(hit)
    metadata = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
    out = dict(hit)
    out.setdefault("chunk_id", hit.get("chunk_id") or hit.get("id") or hit.get("ref") or "")
    out.setdefault("document_id", hit.get("document_id", metadata.get("document_id")))
    out.setdefault(
        "document_title",
        hit.get("document_title") or hit.get("title") or metadata.get("title") or "",
    )
    out.setdefault("text", hit.get("text") or hit.get("document") or hit.get("snippet") or "")
    out.setdefault("sources", hit.get("sources") or hit.get("channels") or [])
    for key in ("start_offset", "end_offset"):
        if out.get(key) is None:
            out[key] = metadata.get(key, hit.get(key.removeprefix("start_").removeprefix("end_")))
    if not out.get("unit"):
        out["unit"] = hit.get("unit") or metadata.get("unit") or hit.get("heading") or ""
    return out


def _normalise_citation(citation: Any) -> dict[str, Any]:
    if isinstance(citation, dict):
        return citation
    if hasattr(citation, "model_dump"):
        return citation.model_dump()
    return {
        "ref": getattr(citation, "ref", ""),
        "title": getattr(citation, "title", ""),
        "snippet": getattr(citation, "snippet", ""),
    }


def _split_result(
    raw: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, bool | None]:
    """Normalise the many retrieval result shapes into hits/citations/answer."""
    answer: str | None = None
    grounded: bool | None = None
    citations: list[dict[str, Any]] | None = None
    hits: list[Any]

    if isinstance(raw, (list, tuple)):
        hits = list(raw)
    elif isinstance(raw, dict):
        hits = list(raw.get("chunks") or raw.get("hits") or raw.get("sources") or [])
        if raw.get("citations") is not None:
            citations = [_normalise_citation(c) for c in raw["citations"]]
        answer = raw.get("answer") or raw.get("content")
        if isinstance(raw.get("grounded"), bool):
            grounded = raw["grounded"]
        if answer is None and isinstance(raw.get("choices"), list) and raw["choices"]:
            choice = raw["choices"][0] or {}
            message = choice.get("message") or {}
            answer = message.get("content")
            if isinstance(raw.get("grounding"), dict):
                block = raw["grounding"]
                if isinstance(block.get("applied"), bool):
                    grounded = block["applied"]
                if block.get("sources") is not None and not hits:
                    hits = list(block.get("sources") or [])
        if grounded is None and isinstance(raw.get("grounding"), dict):
            block = raw["grounding"]
            if isinstance(block.get("applied"), bool):
                grounded = block["applied"]
    elif hasattr(raw, "to_dict"):
        return _split_result(raw.to_dict())
    else:  # pragma: no cover - defensive
        hits = []

    normalised = [_normalise_hit(hit) for hit in hits]
    if citations is None:
        citations = [
            {"ref": hit.get("chunk_id"), "title": hit.get("document_title")} for hit in normalised
        ]
    if grounded is None and isinstance(raw, dict) and isinstance(raw.get("grounding"), dict):
        grounded = raw["grounding"].get("applied")
    return normalised, citations, answer, grounded


class EvalSuite:
    """Run golden queries against ``retriever`` and measure retrieval quality.

    ``retriever`` may be:

    * an object with ``retrieve(query, top_k=k)`` returning a
      :class:`~minics.rag.RetrievalResult`, a dict with ``chunks``, or a list of
      hit dicts (a generator yields TTFB per hit),
    * a plain callable ``retriever(query, top_k=k)`` returning the same shapes.
    """

    def __init__(
        self,
        golden: Iterable[GoldenQuery | dict[str, Any]],
        retriever: Any,
        *,
        k: int = 5,
        suite_name: str = "default",
        valid_refs: Iterable[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.golden: list[GoldenQuery] = coerce_golden(golden)
        self.retriever = retriever
        self.k = int(k)
        self.suite_name = suite_name
        self.valid_refs = set(valid_refs or [])
        self.metadata = dict(metadata or {})

    # -- invocation ------------------------------------------------------
    def _invoke(self, query: str) -> Any:
        if hasattr(self.retriever, "retrieve"):
            return self.retriever.retrieve(query, top_k=self.k)
        try:
            return self.retriever(query, top_k=self.k)
        except TypeError:  # retriever without top_k parameter
            return self.retriever(query)

    def _measure(self, query: str) -> tuple[Any, float, float]:
        started = time.perf_counter()
        raw = self._invoke(query)
        if isinstance(raw, types.GeneratorType):
            items = []
            ttfb: float | None = None
            for item in raw:
                if ttfb is None:
                    ttfb = (time.perf_counter() - started) * 1000
                items.append(item)
            total = (time.perf_counter() - started) * 1000
            if items and all(
                isinstance(item, dict)
                and (item.get("chunk_id") or item.get("id")) is not None
                for item in items
            ):
                raw = items
            elif items:
                raw = items[-1]
            else:
                raw = []
            return raw, float(ttfb or 0.0), total
        total = (time.perf_counter() - started) * 1000
        return raw, total, total

    # -- metrics ---------------------------------------------------------
    def _evaluate(self, item: GoldenQuery) -> QueryMetrics:
        raw, ttfb_ms, total_ms = self._measure(item.query)
        hits, citations, answer, grounded = _split_result(raw)
        hits = hits[: self.k]

        covered_spans = sum(
            1 for span in item.spans if any(span.matches(hit) for hit in hits)
        )
        span_total = len(item.spans)
        recall = covered_spans / span_total if span_total else 0.0
        matched_spans = _matched_spans(item.spans, hits)
        precision = matched_spans / len(hits) if hits else 0.0

        returned_ids = {str(hit.get("chunk_id")) for hit in hits if hit.get("chunk_id")}
        known_refs = returned_ids | self.valid_refs
        citations_total = len(citations)
        citations_valid = 0
        if not item.out_of_corpus:
            for citation in citations:
                ref = str(citation.get("ref") or citation.get("id") or "")
                if ref and ref in known_refs:
                    citations_valid += 1

        context_tokens = 0
        for hit in hits:
            text = str(hit.get("text") or "")
            if not text and isinstance(hit.get("snippet"), str):
                text = hit["snippet"]
            context_tokens += estimate_tokens(text) if text else 0

        honest: bool | None = None
        if item.out_of_corpus:
            has_marks = bool(answer and _CITATION_MARK.search(str(answer)))
            honest = (
                citations_total == 0
                and not has_marks
                and grounded is not True
                and covered_spans == 0
            )

        return QueryMetrics(
            id=item.id,
            query=item.query,
            k=self.k,
            top_k_hits=len(hits),
            golden_spans=span_total,
            covered_spans=covered_spans,
            recall_at_k=recall,
            precision_at_k=precision,
            citations_total=citations_total,
            citations_valid=citations_valid,
            honest=honest,
            ttfb_ms=ttfb_ms,
            total_ms=total_ms,
            context_tokens=context_tokens,
            out_of_corpus=item.out_of_corpus,
            returned_ids=[str(hit.get("chunk_id") or "") for hit in hits],
        )

    # -- public API ------------------------------------------------------
    def run(self) -> EvalReport:
        rows = [self._evaluate(item) for item in self.golden]
        rated = [row for row in rows if row.golden_spans > 0]
        honesty_rows = [row for row in rows if row.honest is not None]
        citations_total = sum(row.citations_total for row in rows)
        citations_valid = sum(row.citations_valid for row in rows)
        ttfb = [row.ttfb_ms for row in rows]
        total = [row.total_ms for row in rows]
        context = [row.context_tokens for row in rows]

        metrics: dict[str, float] = {
            "recall_at_k": (
                sum(row.recall_at_k for row in rated) / len(rated) if rated else 0.0
            ),
            "precision_at_k": (
                sum(row.precision_at_k for row in rated) / len(rated) if rated else 0.0
            ),
            "valid_citation_rate": (
                citations_valid / citations_total if citations_total else 1.0
            ),
            "honesty_rate": (
                sum(1 for row in honesty_rows if row.honest) / len(honesty_rows)
                if honesty_rows
                else 1.0
            ),
            "context_tokens_mean": sum(context) / len(context) if context else 0.0,
            "ttfb_ms_mean": sum(ttfb) / len(ttfb) if ttfb else 0.0,
            "total_ms_mean": sum(total) / len(total) if total else 0.0,
            "ttfb_ms_p95": _p95(ttfb),
            "total_ms_p95": _p95(total),
        }
        metadata = dict(self.metadata)
        metadata.setdefault("queries", len(rows))
        return EvalReport(
            suite=self.suite_name,
            k=self.k,
            queries=rows,
            metrics=metrics,
            metadata=metadata,
        )

    def snapshot_baseline(
        self, path: str | Path | None = None, *, runs: int = 2
    ) -> BaselineSnapshot:
        """Run the suite ``runs`` times and verify the quality metrics are stable."""
        reports = [self.run() for _ in range(max(1, runs))]
        report = reports[0]
        delta = 0.0
        for other in reports[1:]:
            compare = compare_reports(other, report)
            delta = max(delta, compare.max_abs_delta())
        if path is not None:
            save_baseline(report, path)
        return BaselineSnapshot(report=report, runs=len(reports), delta=round(delta, 9))


def _matched_spans(spans: Sequence[GoldenSpan], hits: Sequence[dict[str, Any]]) -> int:
    """Number of (span, hit) matches counted once per span."""
    count = 0
    for span in spans:
        if any(span.matches(hit) for hit in hits):
            count += 1
    return count
