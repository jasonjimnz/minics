"""Evaluation report, baseline snapshots and the regression gate."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Metrics compared by the regression gate and the delta=0 reproducibility check.
QUALITY_METRICS: tuple[str, ...] = (
    "recall_at_k",
    "precision_at_k",
    "valid_citation_rate",
    "honesty_rate",
    "context_tokens_mean",
)

#: Timing metrics — measured but excluded from reproducibility/baseline deltas.
TIMING_METRICS: tuple[str, ...] = (
    "ttfb_ms_mean",
    "total_ms_mean",
    "ttfb_ms_p95",
    "total_ms_p95",
)


@dataclass
class QueryMetrics:
    """Per-query measurements (all values measured, never estimated)."""

    id: str
    query: str
    k: int
    top_k_hits: int = 0
    golden_spans: int = 0
    covered_spans: int = 0
    recall_at_k: float = 0.0
    precision_at_k: float = 0.0
    citations_total: int = 0
    citations_valid: int = 0
    honest: bool | None = None
    ttfb_ms: float = 0.0
    total_ms: float = 0.0
    context_tokens: int = 0
    out_of_corpus: bool = False
    returned_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "query": self.query,
            "k": self.k,
            "top_k_hits": self.top_k_hits,
            "golden_spans": self.golden_spans,
            "covered_spans": self.covered_spans,
            "recall_at_k": round(float(self.recall_at_k), 6),
            "precision_at_k": round(float(self.precision_at_k), 6),
            "citations_total": self.citations_total,
            "citations_valid": self.citations_valid,
            "honest": self.honest,
            "ttfb_ms": round(float(self.ttfb_ms), 3),
            "total_ms": round(float(self.total_ms), 3),
            "context_tokens": int(self.context_tokens),
            "out_of_corpus": self.out_of_corpus,
            "returned_ids": list(self.returned_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueryMetrics:
        return cls(
            id=str(data.get("id") or ""),
            query=str(data.get("query") or ""),
            k=int(data.get("k") or 0),
            top_k_hits=int(data.get("top_k_hits") or 0),
            golden_spans=int(data.get("golden_spans") or 0),
            covered_spans=int(data.get("covered_spans") or 0),
            recall_at_k=float(data.get("recall_at_k") or 0.0),
            precision_at_k=float(data.get("precision_at_k") or 0.0),
            citations_total=int(data.get("citations_total") or 0),
            citations_valid=int(data.get("citations_valid") or 0),
            honest=data.get("honest"),
            ttfb_ms=float(data.get("ttfb_ms") or 0.0),
            total_ms=float(data.get("total_ms") or 0.0),
            context_tokens=int(data.get("context_tokens") or 0),
            out_of_corpus=bool(data.get("out_of_corpus")),
            returned_ids=list(data.get("returned_ids") or []),
        )


@dataclass
class EvalReport:
    """Result of :meth:`minics.eval.EvalSuite.run`."""

    suite: str = "default"
    k: int = 5
    queries: list[QueryMetrics] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    # -- serialisation --------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "k": self.k,
            "metrics": {key: round(float(value), 6) for key, value in sorted(self.metrics.items())},
            "queries": [query.to_dict() for query in self.queries],
            "metadata": self.metadata,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvalReport:
        return cls(
            suite=str(data.get("suite") or "default"),
            k=int(data.get("k") or 5),
            queries=[QueryMetrics.from_dict(item) for item in data.get("queries") or []],
            metrics={str(k): float(v) for k, v in (data.get("metrics") or {}).items()},
            metadata=dict(data.get("metadata") or {}),
        )

    # -- stable (timing-free) views ------------------------------------
    def stable_metrics(self) -> dict[str, float]:
        """Quality metrics only — deterministic across runs."""
        return {
            key: round(float(self.metrics.get(key, 0.0)), 6)
            for key in QUALITY_METRICS
            if key in self.metrics
        }

    def stable_dict(self) -> dict[str, Any]:
        payload = self.to_dict()
        payload["metrics"] = self.stable_metrics()
        payload["queries"] = [
            {
                key: value
                for key, value in query.to_dict().items()
                if key not in ("ttfb_ms", "total_ms")
            }
            for query in self.queries
        ]
        return payload

    def stable_json(self) -> str:
        return json.dumps(self.stable_dict(), ensure_ascii=False, sort_keys=True)


@dataclass
class CompareResult:
    deltas: dict[str, float]

    def max_abs_delta(self) -> float:
        return max((abs(value) for value in self.deltas.values()), default=0.0)


def compare_reports(
    current: EvalReport, reference: EvalReport | dict | str | Path
) -> CompareResult:
    """Per-metric deltas ``current - reference`` for the quality metrics."""
    baseline = _as_report(reference)
    deltas: dict[str, float] = {}
    for key in QUALITY_METRICS:
        if key in current.metrics or key in baseline.metrics:
            deltas[key] = round(
                float(current.metrics.get(key, 0.0)) - float(baseline.metrics.get(key, 0.0)), 6
            )
    return CompareResult(deltas=deltas)


@dataclass
class GateResult:
    """Outcome of the regression gate against a saved baseline."""

    passed: bool
    regressions: list[str] = field(default_factory=list)
    deltas: dict[str, float] = field(default_factory=dict)
    tolerance: float = 0.0
    baseline_metrics: dict[str, float] = field(default_factory=dict)
    current_metrics: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "regressions": self.regressions,
            "deltas": self.deltas,
            "tolerance": self.tolerance,
        }


def check_regression(
    report: EvalReport,
    baseline: EvalReport | dict | str | Path,
    *,
    tolerance: float = 0.0,
    metrics: tuple[str, ...] | None = None,
) -> GateResult:
    """Fail when any quality metric drops more than ``tolerance`` below baseline."""
    reference = _as_report(baseline)
    compare = compare_reports(report, reference)
    considered = metrics or QUALITY_METRICS
    regressions = [
        key
        for key in considered
        if key in compare.deltas and compare.deltas[key] < -abs(tolerance)
    ]
    return GateResult(
        passed=not regressions,
        regressions=regressions,
        deltas=compare.deltas,
        tolerance=tolerance,
        baseline_metrics=reference.stable_metrics(),
        current_metrics=report.stable_metrics(),
    )


def save_baseline(report: EvalReport, path: str | Path) -> Path:
    """Persist a report (quality metrics + queries) as the regression baseline."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report.to_json(), encoding="utf-8")
    return target


def load_baseline(path: str | Path) -> EvalReport:
    return EvalReport.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _as_report(value: EvalReport | dict | str | Path) -> EvalReport:
    if isinstance(value, EvalReport):
        return value
    if isinstance(value, dict):
        return EvalReport.from_dict(value)
    return load_baseline(value)
