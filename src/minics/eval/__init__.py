"""Embedded evaluation harness — **public API** (semver from 0.8.0).

Everything listed in ``__all__`` below is the declared public evaluation contract
(golden spans, metrics, JSON report, baseline snapshot and regression gate).

    from minics.eval import EvalSuite, GoldenQuery, GoldenSpan

    suite = EvalSuite(golden, retriever, k=5)
    report = suite.run()
    print(report.to_json())

Baseline snapshot + regression gate:

    snapshot = suite.snapshot_baseline("baseline.json", runs=2)   # delta == 0
    gate = check_regression(suite.run(), "baseline.json", tolerance=0.0)
"""

from __future__ import annotations

from minics.eval.golden import (
    GoldenQuery,
    GoldenSpan,
    coerce_golden,
    hit_unit_label,
    normalize_unit,
    units_match,
)
from minics.eval.report import (
    QUALITY_METRICS,
    TIMING_METRICS,
    CompareResult,
    EvalReport,
    GateResult,
    QueryMetrics,
    check_regression,
    compare_reports,
    load_baseline,
    save_baseline,
)
from minics.eval.suite import BaselineSnapshot, EvalSuite

__all__ = [
    "BaselineSnapshot",
    "CompareResult",
    "EvalReport",
    "EvalSuite",
    "GateResult",
    "GoldenQuery",
    "GoldenSpan",
    "QUALITY_METRICS",
    "QueryMetrics",
    "TIMING_METRICS",
    "check_regression",
    "coerce_golden",
    "compare_reports",
    "hit_unit_label",
    "load_baseline",
    "normalize_unit",
    "save_baseline",
    "units_match",
]
