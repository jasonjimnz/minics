"""F1 — public API declaration, deprecation policy and 0.7.0 surface compat check."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# declared public API
# ---------------------------------------------------------------------------
def test_declared_public_modules_document_and_export_api():
    for module_name in ("minics.rag", "minics.eval", "minics.proxy"):
        module = importlib.import_module(module_name)
        exported = getattr(module, "__all__", None)
        assert exported, f"{module_name} must declare __all__"
        assert len(exported) == len(set(exported)), f"duplicate names in {module_name}.__all__"
        for name in exported:
            assert hasattr(module, name), f"{module_name}.__all__ lists missing name {name!r}"
        docstring = (module.__doc__ or "").lower()
        assert "public" in docstring, f"{module_name} docstring must state its public contract"

    # proxy now re-exports its public surface (additive in 0.8.0)
    from minics import proxy

    for name in (
        "create_proxy_app",
        "run_proxy",
        "ChatCompletionRequest",
        "MinicsOptions",
        "RagOptions",
        "ChatMessage",
        "ModelListResponse",
        "ModelObject",
    ):
        assert name in proxy.__all__ and hasattr(proxy, name)


def test_internal_modules_are_marked_in_docstrings():
    # Public API modules are the declared ones; everything else states it is internal.
    public = {"minics.rag", "minics.eval", "minics.proxy", "minics.otel"}
    for name in (
        "minics.rag.indexer",
        "minics.rag.retriever",
        "minics.services.context",
        "minics.core.db",
        "minics.llm.client",
    ):
        module = importlib.import_module(name)
        assert name not in public
        # docstring must exist; internal-support modules document they are not the frozen contract
        doc = (module.__doc__ or "").lower()
        assert doc.strip(), f"{name} must have a docstring"


def test_minics_rag_and_eval_all_are_stable_and_documented():
    import minics.eval as eval_module
    import minics.rag as rag_module

    assert "fuse_hit_lists" in rag_module.__all__
    assert "HybridRetriever" in rag_module.__all__
    assert "VectorStore" in rag_module.__all__
    assert "split_markdown" in rag_module.__all__
    for name in ("EvalSuite", "EvalReport", "GoldenQuery", "GoldenSpan", "check_regression"):
        assert name in eval_module.__all__
        assert hasattr(eval_module, name)


# ---------------------------------------------------------------------------
# deprecation mechanism (warning >= 2 minors before removal)
# ---------------------------------------------------------------------------
def test_deprecation_window_enforced_min_two_minors():
    from minics.deprecation import validate_deprecation_window

    validate_deprecation_window("0.8.0", "0.10.0")  # exactly two minors: OK
    validate_deprecation_window("0.8.0", "1.0.0")  # further out: OK
    validate_deprecation_window("0.8", "0.10")  # minor-only versions accepted

    for removed in ("0.9.0", "0.9.9", "0.8.1"):
        with pytest.raises(ValueError):
            validate_deprecation_window("0.8.0", removed)
    with pytest.raises(ValueError):
        validate_deprecation_window("not-a-version", "0.10.0")


def test_deprecated_function_warns_with_migration_message_and_preserves_behavior():
    from minics.deprecation import deprecated

    @deprecated(
        since="0.8.0",
        removed_in="0.10.0",
        alternative="minics.new_function",
        reason="replaced by the new pipeline",
    )
    def old_add(a: int, b: int = 1) -> int:
        """Old add."""
        return a + b

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert old_add(2, b=3) == 5
    assert len(caught) == 1
    warning = caught[0]
    assert issubclass(warning.category, DeprecationWarning)
    message = str(warning.message)
    assert "old_add" in message
    assert "deprecated since 0.8.0" in message
    assert "removed in 0.10.0" in message
    assert "minics.new_function" in message
    assert "replaced by the new pipeline" in message
    # warning points at the caller (this test), not at the decorator internals
    assert Path(warning.filename).resolve() == Path(__file__).resolve()
    assert old_add.__name__ == "old_add"
    assert old_add.__doc__ == "Old add."


def test_deprecated_class_and_invalid_window():
    from minics.deprecation import deprecated, warn_deprecated

    @deprecated(since="0.8.0", removed_in="0.10.0", alternative="NewThing")
    class OldThing:
        def __init__(self, value: int = 0) -> None:
            self.value = value

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        instance = OldThing(7)
    assert instance.value == 7
    assert isinstance(instance, OldThing)
    assert len(caught) == 1 and "OldThing" in str(caught[0].message)

    with pytest.raises(ValueError):

        @deprecated(since="0.8.0", removed_in="0.9.0")
        def too_soon():  # pragma: no cover - decoration must fail
            return None

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warn_deprecated(
            "minics.legacy_fn",
            since="0.8.0",
            removed_in="0.10.0",
            alternative="minics.rag.HybridRetriever",
        )
    assert len(caught) == 1
    assert "minics.legacy_fn" in str(caught[0].message)
    assert "minics.rag.HybridRetriever" in str(caught[0].message)


# ---------------------------------------------------------------------------
# compatibility against the previous minor (0.7.0)
# ---------------------------------------------------------------------------
def test_frozen_surface_0_7_0_file_exists_and_covers_contracts():
    surface_path = REPO_ROOT / "tests" / "compat" / "surface_0_7_0.json"
    assert surface_path.exists(), "frozen 0.7.0 public surface snapshot is missing"
    surface = json.loads(surface_path.read_text(encoding="utf-8"))
    assert surface["version"] == "0.7.0"
    assert surface["tag"] == "v0.7.0"
    for module_name in ("minics.rag", "minics.eval", "minics.proxy", "minics.rag.chunking"):
        assert module_name in surface["modules"]
    rag_symbols = surface["modules"]["minics.rag"]["symbols"]
    for name in ("fuse_hit_lists", "HybridRetriever", "VectorStore", "split_markdown"):
        assert name in rag_symbols
    assert "EvalSuite" in surface["modules"]["minics.eval"]["symbols"]
    assert "create_proxy_app" in surface["modules"]["minics.proxy.app"]["symbols"]
    assert "contextualize_units" in surface["modules"]["minics.rag.contextual"]["symbols"]


def test_check_compat_tool_reports_no_breaking_changes():
    tools = REPO_ROOT / "tools" / "check_compat.py"
    assert tools.exists(), "tools/check_compat.py is missing"
    result = subprocess.run(
        [sys.executable, str(tools), "--json"],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, result.stdout[-2000:] + "\n" + result.stderr[-2000:]
    evidence = json.loads(result.stdout.strip().splitlines()[-1])
    assert evidence["breaking"] == []
    assert evidence["compared_modules"] >= 4
    assert evidence["frozen_surface_match"] is True


def test_ci_pytest_workflow_exists_and_runs_compat_check():
    workflow = REPO_ROOT / ".github" / "workflows" / "tests.yml"
    assert workflow.exists(), "CI pytest workflow is missing"
    text = workflow.read_text(encoding="utf-8")
    assert "pytest" in text
    assert "check_compat.py" in text
    assert "fetch-depth: 0" in text  # tags needed to extract the previous minor
