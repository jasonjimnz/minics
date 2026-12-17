"""M3 — documentation coverage gate.

Every CLI subcommand and every public capability must be documented, the docs
site navigation must include every page, documented CLI commands/flags must
exist in the real parser, and the docs site must build cleanly.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"


def _pages() -> list[str]:
    source = (REPO_ROOT / "tools" / "build_docs.py").read_text(encoding="utf-8")
    return re.findall(r'^\s*\("([a-z0-9-]+)"', source, flags=re.MULTILINE)


def _cli_parser():
    from minics.cli import build_parser

    parser = build_parser()
    sub = next(
        action
        for action in parser._actions
        if getattr(action, "choices", None) and isinstance(action.choices, dict)
    )
    global_flags = {option for action in parser._actions for option in action.option_strings}
    commands: dict[str, set[str]] = {}
    for name, subparser in sub.choices.items():
        flags = {option for action in subparser._actions for option in action.option_strings}
        commands[name] = flags | global_flags
    return set(commands), commands, global_flags


# ---------------------------------------------------------------------------
# navigation + CLI coverage
# ---------------------------------------------------------------------------
def test_every_docs_page_is_in_the_site_navigation():
    slugs = _pages()
    assert len(slugs) == len(set(slugs)), "duplicate slugs in PAGES"
    for path in sorted(DOCS.glob("*.md")):
        assert path.stem in slugs, f"docs/{path.name} missing from tools/build_docs.py PAGES"
    for slug in slugs:
        assert (DOCS / f"{slug}.md").is_file(), f"PAGES slug {slug!r} has no docs/{slug}.md"


def test_every_cli_subcommand_is_documented_in_cli_md():
    commands, _flags, _global = _cli_parser()
    cli_text = (DOCS / "cli.md").read_text(encoding="utf-8")
    missing = [
        name
        for name in sorted(commands)
        if not re.search(rf"`?minics {re.escape(name)}\b", cli_text)
    ]
    assert not missing, f"CLI subcommands not documented in docs/cli.md: {missing}"


def _shell_segments(text: str):
    """Yield ``(line_number, segment)`` for `minics …` shell code-block segments."""
    in_code = False
    pending = ""
    pending_line = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            pending = ""
            continue
        if not in_code or not stripped or stripped.startswith("#"):
            pending = ""
            continue
        if pending:
            stripped = pending + " " + stripped.lstrip()
            number = pending_line
            pending = ""
        if stripped.endswith("\\"):
            pending = stripped[:-1].rstrip()
            pending_line = number
            continue
        for segment in re.split(r"&&|\|\||;", stripped):
            segment = segment.strip()
            if segment.startswith("minics ") or segment.startswith("minics\t"):
                yield number, segment


def test_documented_cli_commands_and_flags_are_real():
    commands, flags, global_flags = _cli_parser()
    problems: list[str] = []
    checked = 0
    for doc in ("cli.md", "getting-started.md", "index.md", "mcp.md"):
        text = (DOCS / doc).read_text(encoding="utf-8")
        for line_number, segment in _shell_segments(text):
            if "<" in segment or "$(" in segment:
                continue
            try:
                tokens = shlex.split(segment, comments=True)
            except ValueError:
                tokens = segment.split()
            # drop pipes/comments artefacts (e.g. `| head`)
            pipe_index = next((i for i, t in enumerate(tokens) if t == "|"), None)
            if pipe_index is not None:
                tokens = tokens[:pipe_index]
            if not tokens or tokens[0] != "minics":
                continue
            index = 1
            while index < len(tokens) and tokens[index].startswith("-"):
                flag = tokens[index]
                if flag not in global_flags:
                    problems.append(f"{doc}:{line_number}: unknown global flag {flag}")
                index += 2 if flag == "--home" else 1
            if index >= len(tokens):
                continue
            subcommand = tokens[index]
            if subcommand not in commands:
                problems.append(f"{doc}:{line_number}: unknown subcommand 'minics {subcommand}'")
                continue
            checked += 1
            for token in tokens[index + 1 :]:
                if token == "-":
                    continue
                if token.startswith("-") and len(token) > 1:
                    flag = token.split("=", 1)[0]
                    if flag not in flags[subcommand]:
                        problems.append(
                            f"{doc}:{line_number}: unknown flag {flag} for 'minics {subcommand}'"
                        )
    assert checked >= 30, f"expected many documented CLI invocations, checked {checked}"
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# capability → page coverage matrix
# ---------------------------------------------------------------------------
CAPABILITY_MATRIX: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "RAG + RRF fusion": (
        ("rag.md",),
        ("fuse_hit_lists", "RRF", "HybridRetriever", "retrieve", "top_k"),
    ),
    "hierarchical + parent retrieval": (
        ("rag.md",),
        ("split_hierarchical", "parent_retrieval", "precept"),
    ),
    "contextual chunking": (("rag.md",), ("contextualize_units", "contextualize_document")),
    "incremental indexing": (("rag.md",), ("incremental_index", "reindex --incremental")),
    "multi-store backends": (
        ("rag.md", "migration-stores.md"),
        ("chroma", "sqlite", "qdrant", "pgvector"),
    ),
    "eval harness": (
        ("eval.md",),
        ("EvalSuite", "EvalReport", "recall_at_k", "check_regression", "snapshot_baseline"),
    ),
    "semantic cache": (
        ("cache.md", "proxy.md"),
        ("SemanticCache", "index_version", "MINICS_CACHE_TTL", "cached"),
    ),
    "OTel observability": (
        ("observability.md",),
        (
            "attach_tracing",
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "minics.retrieval.retrieve",
            "Phoenix",
        ),
    ),
    "grounding proxy": (
        ("proxy.md",),
        (
            "/v1/chat/completions",
            '"rag"',
            "grounding",
            "strict",
            "hybrid",
            "PROXY_API_KEY",
            "LLM_BASE_URL",
        ),
    ),
    "datasets + entries": (
        ("features.md", "api.md", "cli.md"),
        ("datasets", "entries", "ChatML"),
    ),
    "documents + ingest": (
        ("features.md", "cli.md", "rag.md"),
        ("scan", "documents", "reindex", "PDF", "DOCX"),
    ),
    "export formats": (
        ("features.md", "cli.md"),
        ("export", "ChatML", "JSONL", "Alpaca", "ShareGPT"),
    ),
    "skills installer": (
        ("skills.md", "cli.md"),
        ("minics skills install", "minics-mcp", "1024", "Use when"),
    ),
    "MCP server": (
        ("mcp.md",),
        (
            "minics mcp",
            "--autoconfig",
            "stdio",
            "sse",
            "http",
            "retrieve",
            "documents_import",
            "documents_index",
            "datasets_create",
            "eval_run",
            "proxy_chat_completions",
            "skills_list",
        ),
    ),
    "Docker / GHCR": (("docker.md",), ("ghcr.io/jasonjimnz/minics", "docker run")),
    "Colab + vLLM": (("colab-example.md",), ("Colab", "vLLM")),
    "PyPI install (installation)": (
        ("installation.md",),
        ("pip install minichat-studio", "pipx install minichat-studio", "[mcp]"),
    ),
    "PyPI install (getting started)": (
        ("getting-started.md",),
        ("pip install minichat-studio",),
    ),
    "PyPI install (overview)": (("index.md",), ("pip install minichat-studio",)),
    "public API + semver": (
        ("public-api.md",),
        ("minics.rag", "minics.eval", "minics.proxy", "DeprecationWarning", "check_compat.py"),
    ),
    "configuration knobs": (
        ("configuration.md",),
        ("cache", "vector_store", "MINICS_CACHE_TTL", "OTEL_EXPORTER_OTLP_ENDPOINT"),
    ),
    "development workflow": (
        ("development.md",),
        ("pytest", "check_compat.py", "skills", "mcp"),
    ),
}


def test_capability_matrix_every_feature_has_a_documenting_page():
    problems: list[str] = []
    for capability, (pages, markers) in CAPABILITY_MATRIX.items():
        corpus = ""
        for page in pages:
            path = DOCS / page
            if not path.is_file():
                problems.append(f"{capability}: missing page docs/{page}")
                continue
            corpus += "\n" + path.read_text(encoding="utf-8")
        lowered = corpus.lower()
        for marker in markers:
            if marker.lower() not in lowered:
                problems.append(f"{capability}: docs {list(pages)} do not mention {marker!r}")
    assert not problems, "\n".join(problems)


def test_skills_page_lists_every_bundled_skill_and_limits():
    from minics.skills_install import bundled_skills

    text = (DOCS / "skills.md").read_text(encoding="utf-8")
    missing = [skill.name for skill in bundled_skills() if skill.name not in text]
    assert not missing, f"docs/skills.md does not describe: {missing}"
    for token in ("1024", "64", "frontmatter"):
        assert token.lower() in text.lower(), f"docs/skills.md should document {token!r}"


# ---------------------------------------------------------------------------
# docs site build
# ---------------------------------------------------------------------------
def test_docs_site_builds_with_all_pages(tmp_path):
    pytest.importorskip("markdown", reason="docs build dependencies not installed")
    pytest.importorskip("pygments", reason="docs build dependencies not installed")
    out = tmp_path / "site"
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "build_docs.py"), "--out", str(out)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    for slug in (
        "index",
        "mcp",
        "eval",
        "cache",
        "observability",
        "public-api",
        "migration-stores",
    ):
        assert (out / f"{slug}.html").is_file(), f"missing built page {slug}.html"
    index_html = (out / "index.html").read_text(encoding="utf-8")
    for title in ("MCP server", "Eval harness", "Semantic cache", "Observability", "Public API"):
        assert title in index_html, f"navigation of index.html should list {title!r}"
