#!/usr/bin/env python
"""Compatibility check of the current MiniCS public surface against the previous minor.

Two sources of truth are compared against the working tree:

1. **The previous minor's real code** — extracted from git tag ``v0.7.0`` into a
   temporary directory and imported in an isolated subprocess
   (``PYTHONPATH=<tmp>/src``).  No virtualenv is created; the tree is imported
   with the current interpreter, so dependencies resolve from the active venv.
   If the tag is not available (shallow clone) this step is skipped with a note.
2. **The frozen surface snapshot** — ``tests/compat/surface_0_7_0.json``, written
   with ``--write`` from the tag.  Always compared; works offline and in CI.

Rule (semver, additions only): every 0.7.0 module/symbol/method/field/parameter
must still exist with the same kind and compatible signature; new parameters
must be optional; new symbols/modules are reported as additions (allowed).

Usage::

    python tools/check_compat.py            # human summary, exit 1 on breaking
    python tools/check_compat.py --json     # last stdout line is evidence JSON
    python tools/check_compat.py --write    # (re)generate the frozen surface from v0.7.0
    python tools/check_compat.py --frozen-only   # skip the git-tag extraction
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
FROZEN_PATH = REPO_ROOT / "tests" / "compat" / "surface_0_7_0.json"
DEFAULT_REF = "v0.7.0"
PREVIOUS_VERSION = "0.7.0"

#: Modules whose public surface is frozen by the compatibility contract.
MODULES: list[str] = [
    "minics.rag",
    "minics.eval",
    "minics.proxy",
    "minics.rag.chunking",
    "minics.rag.fusion",
    "minics.rag.retriever",
    "minics.rag.vectorstore",
    "minics.rag.contextual",
    "minics.rag.indexer",
    "minics.rag.stores",
    "minics.eval.golden",
    "minics.eval.report",
    "minics.eval.suite",
    "minics.proxy.app",
    "minics.proxy.schemas",
    "minics.proxy.grounding",
]

INTROSPECT_SCRIPT = r"""
import importlib
import inspect
import json
import sys

modules = json.loads(sys.argv[1])

def default_repr(value):
    if isinstance(value, (type(None), bool, int, float, str)):
        return repr(value)
    if isinstance(value, (tuple, list)) and all(
        isinstance(v, (type(None), bool, int, float, str)) for v in value
    ):
        return repr(value)
    return "<" + type(value).__module__ + "." + type(value).__qualname__ + ">"

def sig_info(obj):
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    params = []
    for param in sig.parameters.values():
        has_default = param.default is not inspect.Parameter.empty
        params.append(
            {
                "name": param.name,
                "kind": param.kind.name,
                "has_default": has_default,
                "default": default_repr(param.default) if has_default else None,
            }
        )
    return params

def class_methods(cls):
    methods = {}
    for name, member in cls.__dict__.items():
        if name.startswith("_"):
            continue
        func = None
        if isinstance(member, (classmethod, staticmethod)):
            func = member.__func__
        elif inspect.isfunction(member):
            func = member
        if func is not None:
            methods[name] = sig_info(func)
    return methods

def model_fields(cls):
    fields = getattr(cls, "model_fields", None)
    if not isinstance(fields, dict):
        return None
    out = {}
    for name, info in fields.items():
        out[name] = {
            "required": bool(info.is_required()),
            "annotation": str(info.annotation),
        }
    return out

out = {"modules": {}}
for modname in modules:
    entry = {"exists": False}
    try:
        mod = importlib.import_module(modname)
    except Exception as exc:
        entry["error"] = f"{type(exc).__name__}: {exc}"
        out["modules"][modname] = entry
        continue
    entry["exists"] = True
    entry["file"] = getattr(mod, "__file__", "") or ""
    all_names = getattr(mod, "__all__", None)
    entry["__all__"] = list(all_names) if isinstance(all_names, (list, tuple)) else None
    if entry["__all__"] is not None:
        names = list(entry["__all__"])
    else:
        names = []
        for name, value in vars(mod).items():
            if name.startswith("_"):
                continue
            defined = getattr(value, "__module__", None) == modname
            const = name.isupper() and isinstance(value, (str, int, float, bool, tuple))
            if defined or const:
                names.append(name)
    symbols = {}
    for name in sorted(set(names)):
        if not hasattr(mod, name):
            symbols[name] = {"kind": "missing"}
            continue
        obj = getattr(mod, name)
        if inspect.ismodule(obj):
            symbols[name] = {"kind": "module"}
        elif inspect.isclass(obj):
            symbols[name] = {
                "kind": "class",
                "params": sig_info(obj),
                "methods": class_methods(obj),
                "fields": model_fields(obj),
            }
        elif inspect.isfunction(obj) or inspect.isbuiltin(obj):
            symbols[name] = {"kind": "function", "params": sig_info(obj)}
        elif callable(obj):
            symbols[name] = {"kind": "function", "params": sig_info(obj)}
        else:
            value = (
                repr(obj)
                if isinstance(obj, (str, int, float, bool, tuple, list, dict))
                else "<opaque>"
            )
            symbols[name] = {
                "kind": "constant",
                "value_type": type(obj).__name__,
                "value": value,
            }
    entry["symbols"] = symbols
    out["modules"][modname] = entry
print(json.dumps(out, sort_keys=True))
"""


def _clean_env(pythonpath: str | None = None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    return env


def introspect_source(source_root: Path | None, cwd: Path) -> dict[str, Any]:
    """Run the surface introspection in an isolated subprocess."""
    env = _clean_env(str(source_root) if source_root is not None else None)
    result = subprocess.run(
        [sys.executable, "-c", INTROSPECT_SCRIPT, json.dumps(MODULES)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"introspection failed: {result.stderr[-2000:]}")
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    if source_root is not None:
        rag = payload["modules"].get("minics.rag", {})
        file = str(rag.get("file") or "")
        if rag.get("exists") and not file.startswith(str(source_root)):
            raise RuntimeError(
                f"previous-version source did not take precedence: minics.rag loaded from {file}"
            )
    return payload


def extract_ref(ref: str) -> tuple[Path, Path] | None:
    """Extract ``src/`` from a git ref into a temp dir; ``None`` if unavailable."""
    try:
        archive = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "archive", ref, "src"],
            capture_output=True,
            timeout=60,
        )
    except Exception:  # noqa: BLE001 - git missing
        return None
    if archive.returncode != 0 or not archive.stdout:
        return None
    tmpdir = Path(tempfile.mkdtemp(prefix=f"minics-compat-{ref.replace('/', '-')}-"))
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
        tar.extractall(tmpdir, filter="data")
    source_root = tmpdir / "src"
    if not (source_root / "minics").is_dir():
        return None
    return tmpdir, source_root


def _compare_params(
    old_params: list[dict[str, Any]] | None,
    new_params: list[dict[str, Any]] | None,
    path: str,
    breaking: list[str],
    additions: list[str],
) -> None:
    if old_params is None:
        return
    if new_params is None:
        breaking.append(f"{path}: signature is no longer introspectable")
        return
    old_by_name = {param["name"]: param for param in old_params}
    new_by_name = {param["name"]: param for param in new_params}
    for name, old_param in old_by_name.items():
        new_param = new_by_name.get(name)
        if new_param is None:
            breaking.append(f"{path}: parameter '{name}' removed")
            continue
        if old_param["kind"] != new_param["kind"]:
            breaking.append(
                f"{path}: parameter '{name}' kind changed "
                f"{old_param['kind']} -> {new_param['kind']}"
            )
        if old_param["has_default"] and not new_param["has_default"]:
            breaking.append(f"{path}: parameter '{name}' lost its default value")
        elif (
            old_param["has_default"]
            and new_param["has_default"]
            and old_param["default"] != new_param["default"]
        ):
            breaking.append(
                f"{path}: default of '{name}' changed "
                f"{old_param['default']!r} -> {new_param['default']!r}"
            )
        elif not old_param["has_default"] and new_param["has_default"]:
            additions.append(f"{path}({name} default added)")
    for name, new_param in new_by_name.items():
        if name in old_by_name:
            continue
        optional = new_param["has_default"] or new_param["kind"] in (
            "VAR_POSITIONAL",
            "VAR_KEYWORD",
        )
        if not optional:
            breaking.append(f"{path}: new required parameter '{name}'")
        else:
            additions.append(f"{path}({name})")


def compare_surfaces(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Compare two introspected surfaces; returns ``(breaking, additions)``."""
    breaking: list[str] = []
    additions: list[str] = []
    for modname, old_mod in old.get("modules", {}).items():
        if not old_mod.get("exists"):
            continue
        new_mod = new.get("modules", {}).get(modname)
        if not new_mod or not new_mod.get("exists"):
            breaking.append(f"module removed or not importable: {modname}")
            continue
        old_all = old_mod.get("__all__")
        new_all = new_mod.get("__all__")
        if old_all is not None:
            if new_all is None:
                breaking.append(f"{modname}: __all__ removed")
            else:
                for name in old_all:
                    if name not in new_all:
                        breaking.append(f"{modname}: '{name}' dropped from __all__")
                for name in new_all:
                    if name not in old_all:
                        additions.append(f"{modname}.{name} (in __all__)")
        old_symbols = old_mod.get("symbols", {})
        new_symbols = new_mod.get("symbols", {})
        for sym in old_symbols:
            if sym not in new_symbols:
                breaking.append(f"{modname}.{sym}: symbol removed")
        for sym in new_symbols:
            if sym not in old_symbols:
                additions.append(f"{modname}.{sym}")
        for sym, old_sym in old_symbols.items():
            new_sym = new_symbols.get(sym)
            if new_sym is None:
                continue
            if old_sym.get("kind") != new_sym.get("kind"):
                breaking.append(
                    f"{modname}.{sym}: kind changed {old_sym.get('kind')} -> {new_sym.get('kind')}"
                )
                continue
            kind = old_sym.get("kind")
            if kind in ("function", "class"):
                _compare_params(
                    old_sym.get("params"),
                    new_sym.get("params"),
                    f"{modname}.{sym}",
                    breaking,
                    additions,
                )
            if kind == "class":
                old_methods = old_sym.get("methods") or {}
                new_methods = new_sym.get("methods") or {}
                for method, old_sig in old_methods.items():
                    if method not in new_methods:
                        breaking.append(f"{modname}.{sym}.{method}: method removed")
                        continue
                    _compare_params(
                        old_sig,
                        new_methods[method],
                        f"{modname}.{sym}.{method}",
                        breaking,
                        additions,
                    )
                for method in new_methods:
                    if method not in old_methods:
                        additions.append(f"{modname}.{sym}.{method} (method)")
                old_fields = old_sym.get("fields") or {}
                new_fields = new_sym.get("fields") or {}
                for field, old_field in old_fields.items():
                    if field not in new_fields:
                        breaking.append(f"{modname}.{sym}.{field}: field removed")
                        continue
                    if not old_field.get("required") and new_fields[field].get("required"):
                        breaking.append(f"{modname}.{sym}.{field}: optional field became required")
                for field in new_fields:
                    if field not in old_fields:
                        additions.append(f"{modname}.{sym}.{field} (field)")
            if kind == "constant":
                if old_sym.get("value_type") != new_sym.get("value_type"):
                    breaking.append(
                        f"{modname}.{sym}: constant type changed "
                        f"{old_sym.get('value_type')} -> {new_sym.get('value_type')}"
                    )
                elif old_sym.get("value") != new_sym.get("value"):
                    breaking.append(f"{modname}.{sym}: constant value changed")
    return breaking, additions


def _canonical_modules(surface: dict[str, Any]) -> dict[str, Any]:
    """Module map without machine-specific fields (loader file paths)."""
    canonical: dict[str, Any] = {}
    for name, module in surface.get("modules", {}).items():
        canonical[name] = {key: value for key, value in module.items() if key not in ("file",)}
    return canonical


def load_frozen() -> dict[str, Any] | None:
    if not FROZEN_PATH.exists():
        return None
    return json.loads(FROZEN_PATH.read_text(encoding="utf-8"))


def run(ref: str = DEFAULT_REF, *, frozen_only: bool = False) -> dict[str, Any]:
    current = introspect_source(None, REPO_ROOT)
    tag_surface: dict[str, Any] | None = None
    tag_note = ""
    extracted = None if frozen_only else extract_ref(ref)
    if extracted is not None:
        tmpdir, source_root = extracted
        try:
            tag_surface = introspect_source(source_root, tmpdir)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        tag_note = (
            "frozen-only mode"
            if frozen_only
            else f"git ref {ref} not available; using frozen surface"
        )

    frozen = load_frozen()
    primary = tag_surface or frozen
    if primary is None:
        raise RuntimeError(
            f"No reference surface: git ref {ref!r} unavailable and {FROZEN_PATH} missing. "
            "Run with --write on a clone that has the tag."
        )
    breaking, additions = compare_surfaces(primary, current)
    frozen_breaking: list[str] = []
    frozen_surface_match = False
    frozen_matches_tag: bool | None = None
    if frozen is not None:
        frozen_breaking, _frozen_additions = compare_surfaces(frozen, current)
        frozen_surface_match = not frozen_breaking
        for problem in frozen_breaking:
            if problem not in breaking:
                breaking.append(problem)
        if tag_surface is not None:
            frozen_matches_tag = _canonical_modules(frozen) == _canonical_modules(tag_surface)
            if frozen_matches_tag is False:
                breaking.append(
                    "frozen surface tests/compat/surface_0_7_0.json does not match tag "
                    f"{ref} (regenerate with --write)"
                )
    compared = len([m for m in primary.get("modules", {}).values() if m.get("exists")])
    return {
        "ok": not breaking,
        "source": f"tag {ref}" if tag_surface is not None else ("frozen" if frozen else "none"),
        "note": tag_note,
        "compared_modules": compared,
        "breaking": sorted(set(breaking)),
        "additions": sorted(set(additions)),
        "additions_count": len(set(additions)),
        "frozen_surface_match": frozen_surface_match,
        "frozen_matches_tag": frozen_matches_tag,
        "current_modules": sorted(
            name for name, mod in current.get("modules", {}).items() if mod.get("exists")
        ),
    }


def write_frozen(ref: str = DEFAULT_REF) -> dict[str, Any]:
    extracted = extract_ref(ref)
    if extracted is None:
        raise RuntimeError(f"git ref {ref!r} is not available to freeze the surface")
    tmpdir, source_root = extracted
    try:
        surface = introspect_source(source_root, tmpdir)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    FROZEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": PREVIOUS_VERSION,
        "tag": ref,
        "modules": surface["modules"],
    }
    FROZEN_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "written": str(FROZEN_PATH),
        "version": PREVIOUS_VERSION,
        "tag": ref,
        "modules": len(surface["modules"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print evidence JSON as last line.")
    parser.add_argument("--write", action="store_true", help="Write the frozen surface file.")
    parser.add_argument(
        "--frozen-only", action="store_true", help="Skip extracting the previous tag from git."
    )
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git ref of the previous minor.")
    args = parser.parse_args()

    try:
        if args.write:
            evidence = write_frozen(args.ref)
            print(json.dumps(evidence, sort_keys=True) if args.json else f"wrote {evidence}")
            return 0
        evidence = run(args.ref, frozen_only=args.frozen_only)
    except Exception as exc:  # noqa: BLE001
        print(f"COMPAT CHECK ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
    else:
        status = "OK" if evidence["ok"] else "BREAKING"
        print(
            f"compat check {status}: source={evidence['source']} "
            f"modules={evidence['compared_modules']} additions={evidence['additions_count']} "
            f"frozen_surface_match={evidence['frozen_surface_match']} "
            f"frozen_matches_tag={evidence['frozen_matches_tag']}"
        )
        if evidence["note"]:
            print(f"note: {evidence['note']}")
        for problem in evidence["breaking"]:
            print(f"  BREAKING: {problem}")
        for addition in evidence["additions"][:20]:
            print(f"  + {addition}")
    return 0 if evidence["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
