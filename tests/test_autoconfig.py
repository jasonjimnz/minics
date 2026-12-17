"""M2 — MCP autoconfiguration in an isolated sandbox.

Detects agent environments (Hermes YAML, Codex TOML, Claude/generic JSON
``mcpServers``, OpenCode JSON ``mcp``, OpenClaw JSON, ``.agents/mcp.json`` and
project ``.mcp.json``), creates/updates **only** the ``minics`` entry, preserves
every other service/config/comments, is idempotent and defaults to dry-run
(``--apply`` writes).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import tomllib
import yaml

from tests.mcp_test_client import clean_env

HERMES_YAML = """# Hermes sandbox config
model: qwen-test
mcp_servers:
  social-tyness:
    url: http://127.0.0.1:8092/mcp

# trailing comment
tts:
  provider: edge
"""

CODEX_TOML = """# Codex sandbox
model = "gpt-test"

[mcp_servers.node_repl]
command = "/usr/bin/node_repl"
args = []
startup_timeout_sec = 120
"""

CLAUDE_JSON = {
    "theme": "dark",
    "mcpServers": {"other": {"command": "other-bin", "args": ["serve"]}},
}

OPENCODE_JSON = {
    "$schema": "https://opencode.ai/config.json",
    "mcp": {"other": {"type": "local", "command": ["other-bin"], "enabled": True}},
}

OPENCLAW_JSON = {"mcpServers": {"other-claw": {"command": "claw", "args": []}}}


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    (home / ".hermes").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".openclaw").mkdir(parents=True)
    (home / ".agents").mkdir(parents=True)
    (project / ".agents").mkdir(parents=True)
    (home / ".hermes" / "config.yaml").write_text(HERMES_YAML, encoding="utf-8")
    (home / ".codex" / "config.toml").write_text(CODEX_TOML, encoding="utf-8")
    (home / ".claude.json").write_text(json.dumps(CLAUDE_JSON, indent=2), encoding="utf-8")
    (home / ".config" / "opencode" / "opencode.json").write_text(
        json.dumps(OPENCODE_JSON, indent=2), encoding="utf-8"
    )
    (home / ".openclaw" / "mcp.json").write_text(
        json.dumps(OPENCLAW_JSON, indent=2), encoding="utf-8"
    )
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {}}, indent=2), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    for var in ("HERMES_HOME", "CODEX_HOME", "OPENCLAW_HOME", "MINICS_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(project)
    return {"home": home, "project": project, "minics_home": tmp_path / "minics-store"}


def _snapshot(*roots: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                files[str(path)] = path.read_bytes()
    return files


COMMAND = ["/opt/minics/bin/minics"]


# ---------------------------------------------------------------------------
# dry-run / apply / idempotency
# ---------------------------------------------------------------------------
def test_autoconfig_dry_run_plans_without_writing(sandbox):
    from minics.autoconfig import autoconfig

    before = _snapshot(sandbox["home"], sandbox["project"])
    changes = autoconfig(apply=False, command=COMMAND, home=str(sandbox["minics_home"]))
    after = _snapshot(sandbox["home"], sandbox["project"])
    assert before == after, "dry-run must not modify any file"

    by_target = {change.target: change for change in changes}
    for target in (
        "hermes",
        "codex",
        "claude",
        "opencode",
        "openclaw",
        "agents-global",
        "project-mcp",
        "project-agents",
    ):
        assert target in by_target, f"missing detected target {target}"
        assert by_target[target].action in ("create", "update")
    assert by_target["hermes"].path == sandbox["home"] / ".hermes" / "config.yaml"
    assert by_target["codex"].path == sandbox["home"] / ".codex" / "config.toml"
    assert by_target["agents-global"].action == "create"
    assert by_target["project-agents"].action == "create"


def test_autoconfig_apply_writes_only_minics_entries(sandbox):
    from minics.autoconfig import autoconfig

    changes = autoconfig(apply=True, command=COMMAND, home=str(sandbox["minics_home"]))
    assert all(change.action in ("create", "update") for change in changes)

    # Hermes YAML: entry added, other servers + comments + keys preserved
    hermes_text = (sandbox["home"] / ".hermes" / "config.yaml").read_text(encoding="utf-8")
    hermes = yaml.safe_load(hermes_text)
    assert hermes["mcp_servers"]["social-tyness"] == {"url": "http://127.0.0.1:8092/mcp"}
    assert hermes["mcp_servers"]["minics"] == {
        "command": COMMAND[0],
        "args": ["mcp", "--home", str(sandbox["minics_home"])],
    }
    assert hermes["model"] == "qwen-test"
    assert hermes["tts"] == {"provider": "edge"}
    assert "# Hermes sandbox config" in hermes_text and "# trailing comment" in hermes_text

    # Codex TOML: existing server untouched, minics appended
    codex_text = (sandbox["home"] / ".codex" / "config.toml").read_text(encoding="utf-8")
    codex = tomllib.loads(codex_text)
    assert codex["mcp_servers"]["node_repl"]["command"] == "/usr/bin/node_repl"
    assert codex["mcp_servers"]["node_repl"]["startup_timeout_sec"] == 120
    assert codex["mcp_servers"]["minics"] == {
        "command": COMMAND[0],
        "args": ["mcp", "--home", str(sandbox["minics_home"])],
    }
    assert codex["model"] == "gpt-test"

    # Claude JSON
    claude = json.loads((sandbox["home"] / ".claude.json").read_text(encoding="utf-8"))
    assert claude["theme"] == "dark"
    assert claude["mcpServers"]["other"] == {"command": "other-bin", "args": ["serve"]}
    assert claude["mcpServers"]["minics"]["command"] == COMMAND[0]
    assert claude["mcpServers"]["minics"]["args"][0] == "mcp"

    # OpenCode JSON: local command array
    opencode = json.loads(
        (sandbox["home"] / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert opencode["$schema"] == "https://opencode.ai/config.json"
    assert opencode["mcp"]["other"] == {"type": "local", "command": ["other-bin"], "enabled": True}
    assert opencode["mcp"]["minics"] == {
        "type": "local",
        "command": [COMMAND[0], "mcp", "--home", str(sandbox["minics_home"])],
        "enabled": True,
    }

    # OpenClaw + .agents + project files
    openclaw = json.loads((sandbox["home"] / ".openclaw" / "mcp.json").read_text(encoding="utf-8"))
    assert openclaw["mcpServers"]["other-claw"] == {"command": "claw", "args": []}
    assert openclaw["mcpServers"]["minics"]["command"] == COMMAND[0]

    agents_global = json.loads(
        (sandbox["home"] / ".agents" / "mcp.json").read_text(encoding="utf-8")
    )
    assert agents_global["mcpServers"]["minics"]["args"][0] == "mcp"
    project_mcp = json.loads((sandbox["project"] / ".mcp.json").read_text(encoding="utf-8"))
    assert project_mcp["mcpServers"]["minics"]["command"] == COMMAND[0]
    project_agents = json.loads(
        (sandbox["project"] / ".agents" / "mcp.json").read_text(encoding="utf-8")
    )
    assert project_agents["mcpServers"]["minics"]["command"] == COMMAND[0]


def test_autoconfig_is_idempotent_and_updates_stale_entry(sandbox):
    from minics.autoconfig import autoconfig

    autoconfig(apply=True, command=COMMAND, home=str(sandbox["minics_home"]))
    after_first = _snapshot(sandbox["home"], sandbox["project"])

    second = autoconfig(apply=True, command=COMMAND, home=str(sandbox["minics_home"]))
    after_second = _snapshot(sandbox["home"], sandbox["project"])
    assert [change.action for change in second] == ["noop"] * len(second)
    assert after_first == after_second, "second run must be a byte-identical no-op"

    # stale entry (wrong command) is updated in place, everything else untouched
    hermes_path = sandbox["home"] / ".hermes" / "config.yaml"
    text = hermes_path.read_text(encoding="utf-8").replace(
        f"command: {json.dumps(COMMAND[0])}", 'command: "/old/minics"'
    )
    hermes_path.write_text(text, encoding="utf-8")
    claude_path = sandbox["home"] / ".claude.json"
    claude = json.loads(claude_path.read_text(encoding="utf-8"))
    claude["mcpServers"]["minics"] = {"command": "/old/minics", "args": ["mcp"]}
    claude_path.write_text(json.dumps(claude, indent=2), encoding="utf-8")

    updated = autoconfig(apply=True, command=COMMAND, home=str(sandbox["minics_home"]))
    by_target = {change.target: change for change in updated}
    assert by_target["hermes"].action == "update"
    assert by_target["claude"].action == "update"
    assert yaml.safe_load(hermes_path.read_text(encoding="utf-8"))["mcp_servers"]["minics"][
        "command"
    ] == COMMAND[0]
    claude_after = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_after["mcpServers"]["minics"]["command"] == COMMAND[0]
    assert claude_after["mcpServers"]["other"] == {"command": "other-bin", "args": ["serve"]}


def test_autoconfig_never_clobbers_invalid_configs(sandbox):
    from minics.autoconfig import autoconfig

    broken_hermes = sandbox["home"] / ".hermes" / "config.yaml"
    broken_text = "model: qwen\nmcp_servers: broken-string\n"
    broken_hermes.write_text(broken_text, encoding="utf-8")
    broken_project = sandbox["project"] / ".mcp.json"
    broken_project.write_text("{not json", encoding="utf-8")

    changes = autoconfig(apply=True, command=COMMAND, home=str(sandbox["minics_home"]))
    by_target = {change.target: change for change in changes}
    assert by_target["hermes"].action == "skip"
    assert "mcp_servers" in by_target["hermes"].detail
    assert broken_hermes.read_text(encoding="utf-8") == broken_text
    assert by_target["project-mcp"].action == "skip"
    assert "JSON" in by_target["project-mcp"].detail or "json" in by_target["project-mcp"].detail
    assert broken_project.read_text(encoding="utf-8") == "{not json"
    # other targets still configured
    assert json.loads((sandbox["home"] / ".claude.json").read_text())["mcpServers"]["minics"]


def test_autoconfig_creates_config_when_agent_dir_detected_without_file(tmp_path, monkeypatch):
    from minics.autoconfig import autoconfig

    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    for var in ("HERMES_HOME", "CODEX_HOME", "OPENCLAW_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(project)

    changes = autoconfig(apply=True, command=COMMAND)
    by_target = {change.target: change for change in changes}
    assert by_target["hermes"].action == "create"
    assert by_target["codex"].action == "create"
    hermes = yaml.safe_load((home / ".hermes" / "config.yaml").read_text(encoding="utf-8"))
    assert hermes["mcp_servers"]["minics"] == {"command": COMMAND[0], "args": ["mcp"]}
    codex = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert codex["mcp_servers"]["minics"] == {"command": COMMAND[0], "args": ["mcp"]}
    # no agent environment for claude/opencode/openclaw/project → nothing invented
    assert not (home / ".claude.json").exists()
    assert not (home / ".openclaw").exists()
    assert not (project / ".mcp.json").exists()


def test_resolve_minics_command_shape():
    from minics.autoconfig import resolve_minics_command

    command = resolve_minics_command()
    assert isinstance(command, list) and command
    assert all(isinstance(part, str) and part for part in command)


# ---------------------------------------------------------------------------
# CLI: --autoconfig dry-run by default, --apply writes, idempotent, --json
# ---------------------------------------------------------------------------
def _run_cli(args: list[str], sandbox) -> subprocess.CompletedProcess:
    env = clean_env(
        {
            "HOME": str(sandbox["home"]),
            "XDG_CONFIG_HOME": str(sandbox["home"] / ".config"),
        }
    )
    return subprocess.run(
        [sys.executable, "-m", "minics", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(sandbox["project"]),
        timeout=90,
    )


def test_cli_mcp_autoconfig_dry_run_default_and_apply(sandbox):
    before = _snapshot(sandbox["home"], sandbox["project"])
    dry = _run_cli(
        ["--home", str(sandbox["minics_home"]), "mcp", "--autoconfig"], sandbox
    )
    assert dry.returncode == 0, dry.stderr
    assert "dry-run" in dry.stdout.lower()
    assert "minics" in dry.stdout and "hermes" in dry.stdout
    assert _snapshot(sandbox["home"], sandbox["project"]) == before

    applied = _run_cli(
        ["--home", str(sandbox["minics_home"]), "mcp", "--autoconfig", "--apply"], sandbox
    )
    assert applied.returncode == 0, applied.stderr
    claude = json.loads((sandbox["home"] / ".claude.json").read_text(encoding="utf-8"))
    assert claude["mcpServers"]["minics"]["command"] == (
        json.loads(
            (sandbox["project"] / ".mcp.json").read_text(encoding="utf-8")
        )["mcpServers"]["minics"]["command"]
    )
    assert claude["mcpServers"]["minics"]["args"] == [
        "mcp",
        "--home",
        str(sandbox["minics_home"]),
    ]

    again = _run_cli(
        ["--home", str(sandbox["minics_home"]), "mcp", "--autoconfig", "--apply", "--json"],
        sandbox,
    )
    assert again.returncode == 0, again.stderr
    payload = json.loads(again.stdout.strip().splitlines()[-1])
    assert payload["applied"] is True
    assert payload["dry_run"] is False
    assert all(change["action"] == "noop" for change in payload["changes"])
    assert payload["command"]

    # explicit --dry-run wins over --apply
    dry_again = _run_cli(
        [
            "--home",
            str(sandbox["minics_home"]),
            "mcp",
            "--autoconfig",
            "--apply",
            "--dry-run",
        ],
        sandbox,
    )
    assert dry_again.returncode == 0
    assert "dry-run" in dry_again.stdout.lower()
