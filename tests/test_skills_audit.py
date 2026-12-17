"""M1 — audit of the bundled MiniCS skills (12 skills).

Validates the Agent Skills specification limits enforced by Pi/OpenCode/Codex
(name: lowercase letters/digits/hyphens, ≤64 chars, no leading/trailing/double
hyphens; description: present, ≤1024 chars, with a "Use when …" trigger; strict
YAML frontmatter), that every documented CLI command/flag exists in the real
CLI, that documented Python API calls exist, that doc references resolve, and
that the repo's installed `.agents/skills` copy matches the bundled skills.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

from minics.skills_install import bundled_skills, skills_root

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_SKILLS = {
    "minics",
    "minics-authoring",
    "minics-chat",
    "minics-datasets",
    "minics-documents",
    "minics-export",
    "minics-mcp",
    "minics-proxy",
    "minics-python",
    "minics-retrieval",
    "minics-server",
    "minics-setup",
    "minics-skills",
}

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)
ALLOWED_FRONTMATTER_KEYS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
    "disable-model-invocation",
}


def _skill_files() -> dict[str, tuple[Path, str, str, dict]]:
    files: dict[str, tuple[Path, str, str, dict]] = {}
    for skill in bundled_skills():
        text = (skill.source / "SKILL.md").read_text(encoding="utf-8")
        match = FRONTMATTER_RE.match(text)
        assert match, f"{skill.name}: missing --- frontmatter --- block"
        frontmatter = yaml.safe_load(match.group(1))
        files[skill.name] = (skill.source / "SKILL.md", match.group(2), text, frontmatter)
    return files


def test_bundled_skill_set_is_complete_and_frontmatter_valid():
    skills = bundled_skills()
    names = [skill.name for skill in skills]
    assert set(names) == EXPECTED_SKILLS
    assert names == sorted(names)

    for name, (_path, body, _text, frontmatter) in _skill_files().items():
        assert isinstance(frontmatter, dict), f"{name}: frontmatter is not a mapping"
        unknown_keys = sorted(set(frontmatter) - ALLOWED_FRONTMATTER_KEYS)
        assert set(frontmatter) <= ALLOWED_FRONTMATTER_KEYS, (
            f"{name}: unknown frontmatter keys {unknown_keys}"
        )
        declared_name = frontmatter.get("name")
        assert declared_name == name, f"{name}: frontmatter name must equal the directory"
        assert NAME_RE.match(declared_name), f"{name}: invalid name (lowercase, digits, hyphens)"
        assert len(declared_name) <= 64, f"{name}: name exceeds 64 chars"

        description = frontmatter.get("description")
        assert isinstance(description, str) and description.strip(), f"{name}: missing description"
        assert len(description) <= 1024, (
            f"{name}: description is {len(description)} chars (Agent Skills limit: 1024)"
        )
        assert "Use when" in description, (
            f"{name}: description must carry the trigger phrase 'Use when …'"
        )
        assert description == description.strip(), f"{name}: description has outer whitespace"

        # body: markdown with an H1 heading and real instructions
        assert body.strip(), f"{name}: empty body"
        assert re.search(r"^# \S", body, flags=re.MULTILINE), f"{name}: body needs an H1 heading"


def _cli_parser_options():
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


def _command_lines(body: str) -> list[tuple[int, str]]:
    """Join ``minics …`` shell lines (with ``\\`` continuations) from code blocks."""
    lines: list[tuple[int, str]] = []
    in_code = False
    pending = ""
    pending_line = 0
    for number, raw in enumerate(body.splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            pending = ""
            continue
        if not in_code:
            continue
        if stripped.startswith("#") or not stripped:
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
        if stripped.startswith("minics ") or stripped.startswith("minics\t"):
            lines.append((number, stripped))
    return lines


def test_skill_cli_commands_and_flags_exist_in_cli():
    commands, flags, global_flags = _cli_parser_options()
    problems: list[str] = []
    checked = 0
    for name, (_path, body, _text, _frontmatter) in _skill_files().items():
        for line_number, line in _command_lines(body):
            try:
                tokens = shlex.split(line, comments=True)
            except ValueError:
                tokens = line.split()
            if not tokens or tokens[0] != "minics":
                continue
            index = 1
            # skip global flags before the subcommand (e.g. --home PATH)
            while index < len(tokens) and tokens[index].startswith("-"):
                flag = tokens[index]
                if flag not in global_flags:
                    problems.append(f"{name}:{line_number}: unknown global flag {flag}")
                index += 2 if flag == "--home" else 1
            if index >= len(tokens):
                continue
            subcommand = tokens[index]
            if subcommand not in commands:
                problems.append(f"{name}:{line_number}: unknown subcommand 'minics {subcommand}'")
                continue
            checked += 1
            for token in tokens[index + 1 :]:
                if token.startswith("-") and len(token) > 1:
                    flag = token.split("=", 1)[0]
                    if flag not in flags[subcommand]:
                        problems.append(
                            f"{name}:{line_number}: unknown flag {flag} for 'minics {subcommand}'"
                        )
    assert checked >= 20, f"expected the skills to document CLI commands, checked {checked}"
    assert not problems, "\n".join(problems)


def test_skill_doc_and_file_references_resolve():
    problems: list[str] = []
    for name, (_path, body, _text, _frontmatter) in _skill_files().items():
        for ref in re.findall(r"`(docs/[\w./-]+\.md)`", body):
            if not (REPO_ROOT / ref).exists():
                problems.append(f"{name}: broken doc reference {ref}")
        for ref in re.findall(r"\]\(([^)#]+\.md)\)", body):
            if ref.startswith("http"):
                continue
            candidate = (REPO_ROOT / ref) if not ref.startswith("/") else Path(ref)
            if not candidate.exists():
                problems.append(f"{name}: broken markdown link {ref}")
    assert not problems, "\n".join(problems)


def _service_classes():
    from minics.rag.graph import GraphIndexer, GraphStore
    from minics.rag.indexer import DocumentIndexer
    from minics.rag.retriever import HybridRetriever
    from minics.services.authoring import AuthoringService
    from minics.services.chat import ChatService
    from minics.services.collections import CollectionService
    from minics.services.datasets import DatasetService
    from minics.services.documents import DocumentService
    from minics.services.entries import EntryService

    return {
        "datasets": DatasetService,
        "entries": EntryService,
        "documents": DocumentService,
        "indexer": DocumentIndexer,
        "graph_indexer": GraphIndexer,
        "graph": GraphStore,
        "retriever": HybridRetriever,
        "authoring": AuthoringService,
        "collections": CollectionService,
        "chat": ChatService,
    }


def test_skill_python_api_examples_exist_in_services():
    services = _service_classes()
    problems: list[str] = []
    checked = 0
    for name, (_path, body, _text, _frontmatter) in _skill_files().items():
        for service_name, method in re.findall(r"\bctx\.([a-z_]+)\.([a-z_]+)\s*\(", body):
            if service_name == "config" or service_name == "config_manager":
                continue
            if service_name not in services:
                problems.append(f"{name}: unknown service ctx.{service_name}")
                continue
            checked += 1
            if not hasattr(services[service_name], method):
                problems.append(
                    f"{name}: ctx.{service_name}.{method} does not exist on "
                    f"{services[service_name].__name__}"
                )
        for module_name, symbol in re.findall(
            r"from\s+(minics(?:\.\w+)+)\s+import\s+([A-Za-z_][\w]*)", body
        ):
            try:
                module = __import__(module_name, fromlist=[symbol])
            except ImportError as exc:
                problems.append(f"{name}: broken import {module_name}: {exc}")
                continue
            if not hasattr(module, symbol):
                problems.append(f"{name}: {module_name} has no attribute {symbol}")
    assert checked >= 5, f"expected Python examples in skills, checked {checked}"
    assert not problems, "\n".join(problems)


def test_skills_edition_matches_bundled_and_installer_validates(tmp_path):
    from minics.skills_install import install_skills, validate_skill

    root: Path = skills_root()
    for skill in bundled_skills():
        assert validate_skill(skill) == [], f"{skill.name}: {validate_skill(skill)}"
        repo_copy = REPO_ROOT / ".agents" / "skills" / skill.name / "SKILL.md"
        assert repo_copy.is_file(), f"missing installed copy {repo_copy}"
        assert repo_copy.read_text(encoding="utf-8") == (root / skill.name / "SKILL.md").read_text(
            encoding="utf-8"
        ), f".agents/skills/{skill.name} is stale (run `minics skills install --force`)"

    target = tmp_path / "skills"
    installed, skipped = install_skills(target)
    assert set(installed) == EXPECTED_SKILLS and skipped == []
    for skill in bundled_skills():
        destination = target / skill.name / "SKILL.md"
        assert destination.is_file()
        assert destination.read_text(encoding="utf-8") == (
            root / skill.name / "SKILL.md"
        ).read_text(encoding="utf-8")

    # idempotent: second run skips everything, force reinstalls
    installed_again, skipped_again = install_skills(target)
    assert installed_again == [] and set(skipped_again) == EXPECTED_SKILLS
    forced, _ = install_skills(target, force=True)
    assert set(forced) == EXPECTED_SKILLS

    # dry-run writes nothing
    dry_target = tmp_path / "dry"
    planned, _ = install_skills(dry_target, dry_run=True)
    assert set(planned) == EXPECTED_SKILLS and not dry_target.exists()


def test_installer_rejects_malformed_bundled_skill(tmp_path, monkeypatch):
    from minics import skills_install

    source_root = tmp_path / "bundled"
    good = source_root / "minics-good"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text(
        "---\nname: minics-good\ndescription: Good skill. Use when testing.\n---\n\n"
        "# Good\n\nBody.\n",
        encoding="utf-8",
    )
    bad = source_root / "minics-bad"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text(
        "---\nname: wrong-name\ndescription: Covers a workflow: broken yaml\n---\n\n# Bad\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(skills_install, "skills_root", lambda: source_root)
    with pytest.raises(ValueError) as excinfo:
        skills_install.install_skills(tmp_path / "target")
    message = str(excinfo.value)
    assert "minics-bad" in message
    # nothing was written before validation failed
    assert not (tmp_path / "target").exists()
