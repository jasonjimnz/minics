"""MCP autoconfiguration for agent clients (``minics mcp --autoconfig``).

Detects agent environments and makes sure their MCP configuration carries a
``minics`` server entry (stdio: ``minics mcp``).  **Dry-run by default**
(``--apply`` writes).  Only the ``minics`` entry is ever added or updated —
other services and every other key/comment are preserved, and the result is
re-parsed and compared before writing (refuse-on-mismatch).

Recognised targets (detected by environment variables / config presence):

=============  ==============================================  ==============================
target         config file                                     format
=============  ==============================================  ==============================
``hermes``     ``~/.hermes/config.yaml`` (``HERMES_HOME``)      YAML ``mcp_servers.minics``
``codex``      ``~/.codex/config.toml`` (``CODEX_HOME``)        TOML ``[mcp_servers.minics]``
``claude``     ``~/.claude.json`` or ``~/.claude/settings.json`` JSON ``mcpServers.minics``
``opencode``   ``~/.config/opencode/opencode.json`` (XDG)       JSON ``mcp.minics`` (local)
``openclaw``   ``~/.openclaw/mcp.json`` (``OPENCLAW_HOME``)     JSON ``mcpServers.minics``
``agents-global``  ``~/.agents/mcp.json``                      JSON ``mcpServers.minics``
``project-mcp``    ``<cwd>/.mcp.json``                          JSON ``mcpServers.minics``
``project-agents`` ``<cwd>/.agents/mcp.json``                  JSON ``mcpServers.minics``
=============  ==============================================  ==============================
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENTRY_NAME = "minics"


@dataclass
class AutoconfigChange:
    """Planned or applied change for one detected agent environment."""

    target: str
    path: Path
    format: str
    action: str  # create | update | noop | skip
    entry: dict[str, Any] | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "path": str(self.path),
            "format": self.format,
            "action": self.action,
            "detail": self.detail,
            "entry": self.entry,
        }


class _SkipConfig(Exception):
    """Raised by an editor when a config cannot be edited safely."""


# ---------------------------------------------------------------------------
# command resolution
# ---------------------------------------------------------------------------
def resolve_minics_command() -> list[str]:
    """Best command to run MiniCS from an agent environment.

    Prefers the ``minics`` console script next to the current interpreter (works
    for venv/uv installs even when the agent's PATH differs), then ``minics`` on
    PATH, then ``python -m minics``.
    """
    candidate = Path(sys.executable).parent / "minics"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return [str(candidate)]
    found = shutil.which("minics")
    if found:
        return [found]
    return [sys.executable, "-m", "minics"]


def build_mcp_entry(
    *, command: list[str] | None = None, home: str | None = None
) -> tuple[str, list[str]]:
    """Return ``(executable, args)`` for ``minics mcp`` (+ optional ``--home``)."""
    base = list(command) if command else resolve_minics_command()
    exe, prefix = base[0], base[1:]
    args = [*prefix, "mcp"]
    if home:
        args.extend(["--home", str(home)])
    return exe, args


# ---------------------------------------------------------------------------
# atomic write
# ---------------------------------------------------------------------------
def _atomic_write(path: Path, content: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.minics-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:  # pragma: no cover - best effort
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _file_mode(path: Path) -> int | None:
    try:
        return path.stat().st_mode & 0o777
    except OSError:
        return None


# ---------------------------------------------------------------------------
# JSON editors (Claude/generic mcpServers, OpenCode, OpenClaw, .agents/.mcp)
# ---------------------------------------------------------------------------
def _json_indent(text: str) -> int | str:
    match = re.search(r"\n([ \t]+)\S", text or "")
    if match:
        indent = match.group(1)
        return indent if "\t" in indent else len(indent)
    return 2


def _edit_json_config(
    target: str,
    path: Path,
    *,
    container_key: str,
    desired: dict[str, Any],
    entry: dict[str, Any],
    create_if_missing: bool,
    apply: bool,
) -> AutoconfigChange:
    existed = path.exists()
    if not existed and not create_if_missing:
        return AutoconfigChange(target, path, "json", "skip", entry, "config file not found")
    if existed:
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text or "{}")
        except Exception as exc:  # noqa: BLE001 - malformed JSON is never overwritten
            return AutoconfigChange(
                target, path, "json", "skip", entry, f"invalid JSON ({exc})"
            )
        if not isinstance(data, dict):
            return AutoconfigChange(
                target, path, "json", "skip", entry, "JSON root is not an object"
            )
    else:
        text = ""
        data = {}
    container = data.get(container_key)
    if container is None:
        container = {}
    elif not isinstance(container, dict):
        return AutoconfigChange(
            target,
            path,
            "json",
            "skip",
            entry,
            f"'{container_key}' in {path.name} is not an object",
        )
    existing = container.get(ENTRY_NAME)
    if existing == desired:
        return AutoconfigChange(target, path, "json", "noop", desired, "already configured")
    action = "update" if existed else "create"
    if not apply:
        return AutoconfigChange(
            target, path, "json", action, desired, f"would set {container_key}.{ENTRY_NAME}"
        )
    new_container = dict(container)
    new_container[ENTRY_NAME] = desired
    new_data = dict(data)
    new_data[container_key] = new_container
    new_text = json.dumps(new_data, indent=_json_indent(text), ensure_ascii=False) + "\n"
    # defensive round-trip: only the minics entry may differ
    reparsed = json.loads(new_text)
    expected = copy.deepcopy(data)
    expected.setdefault(container_key, {})[ENTRY_NAME] = desired
    if reparsed != expected:  # pragma: no cover - safety net
        return AutoconfigChange(target, path, "json", "skip", entry, "validation failed")
    _atomic_write(path, new_text, mode=_file_mode(path))
    return AutoconfigChange(
        target, path, "json", action, desired, f"set {container_key}.{ENTRY_NAME}"
    )


# ---------------------------------------------------------------------------
# Hermes YAML (text-preserving edit + round-trip validation)
# ---------------------------------------------------------------------------
def _import_yaml():
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - PyYAML is a transitive dependency
        raise _SkipConfig("PyYAML is required to edit Hermes config.yaml") from exc
    return yaml


def _yaml_entry_lines(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    exe = json.dumps(entry["command"], ensure_ascii=False)
    args = json.dumps(list(entry["args"]), ensure_ascii=False)
    return [f"{indent}{ENTRY_NAME}:", f"{indent}  command: {exe}", f"{indent}  args: {args}"]


def _hermes_new_text(text: str, entry: dict[str, Any]) -> str:
    yaml = _import_yaml()
    original = yaml.safe_load(text) if text.strip() else {}
    if original is None:
        original = {}
    if not isinstance(original, dict):
        raise _SkipConfig("YAML root is not a mapping")
    servers = original.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        raise _SkipConfig("'mcp_servers' is not a mapping")
    if servers and servers.get(ENTRY_NAME) == entry_expected(entry):
        raise _SkipConfig("already configured")
    lines = text.splitlines()
    header_idx = None
    for index, line in enumerate(lines):
        if re.match(r"^mcp_servers\s*:\s*(#.*)?$", line):
            header_idx = index
            break
    if header_idx is not None:
        block_end = len(lines)
        for index in range(header_idx + 1, len(lines)):
            stripped = lines[index].strip()
            if stripped and not stripped.startswith("#") and not lines[index][0].isspace():
                block_end = index
                break
        # existing minics sub-block?
        minics_idx = None
        minics_indent = "  "
        for index in range(header_idx + 1, block_end):
            match = re.match(r"^(\s+)minics\s*:\s*(#.*)?$", lines[index])
            if match and len(match.group(1)) <= 4:
                minics_idx = index
                minics_indent = match.group(1)
                break
        if minics_idx is not None:
            indent_len = len(minics_indent)
            end = block_end
            for index in range(minics_idx + 1, block_end):
                stripped = lines[index].strip()
                if not stripped or stripped.startswith("#"):
                    continue
                indent = len(lines[index]) - len(lines[index].lstrip(" "))
                if indent <= indent_len:
                    end = index
                    break
            new_lines = (
                lines[:minics_idx]
                + _yaml_entry_lines(entry, minics_indent)
                + lines[end:]
            )
        else:
            # insert right after the last real (non-comment, indented) child line
            # so trailing comment banners stay where they were.
            last_child = header_idx
            for index in range(header_idx + 1, block_end):
                stripped = lines[index].strip()
                if stripped and not stripped.startswith("#") and lines[index][0].isspace():
                    last_child = index
            insert_at = last_child + 1
            new_lines = (
                lines[:insert_at] + _yaml_entry_lines(entry, "  ") + lines[insert_at:]
            )
        new_text = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")
    else:
        inline_empty = None
        for index, line in enumerate(lines):
            if re.match(r"^mcp_servers\s*:\s*\{\s*\}\s*(#.*)?$", line):
                inline_empty = index
                break
        if inline_empty is not None:
            new_lines = (
                lines[:inline_empty]
                + ["mcp_servers:"]
                + _yaml_entry_lines(entry, "  ")
                + lines[inline_empty + 1 :]
            )
            new_text = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")
        elif servers is None:
            base = text.rstrip("\n")
            section = "\n".join(
                ["mcp_servers:", *_yaml_entry_lines(entry, "  ")]
            )
            new_text = f"{base}\n\n{section}\n" if base else f"{section}\n"
        else:
            raise _SkipConfig(
                "mcp_servers uses flow/compact YAML; add the minics entry manually"
            )
    # round-trip validation: only mcp_servers.minics may differ
    try:
        new_doc = yaml.safe_load(new_text)
    except Exception as exc:  # noqa: BLE001 - refuse invalid YAML
        raise _SkipConfig(f"refusing to write: edited YAML is invalid ({exc})") from exc
    expected = copy.deepcopy(original)
    expected.setdefault("mcp_servers", {})
    expected["mcp_servers"] = {**(expected["mcp_servers"] or {}), ENTRY_NAME: entry_expected(entry)}
    if new_doc != expected:
        raise _SkipConfig("refusing to write: round-trip validation changed other content")
    return new_text


def entry_expected(entry: dict[str, Any]) -> dict[str, Any]:
    return {"command": entry["command"], "args": list(entry["args"])}


def _edit_yaml_config(
    target: str,
    path: Path,
    *,
    entry: dict[str, Any],
    create_if_missing: bool,
    apply: bool,
) -> AutoconfigChange:
    existed = path.exists()
    if not existed and not create_if_missing:
        return AutoconfigChange(target, path, "yaml", "skip", entry, "config file not found")
    if not existed:
        text = (
            "# MiniCS MCP server (created by `minics mcp --autoconfig`)\n"
            + "\n".join(["mcp_servers:", *_yaml_entry_lines(entry, "  ")])
            + "\n"
        )
        action = "create"
        detail = "create config.yaml with the minics entry"
    else:
        text = path.read_text(encoding="utf-8")
        try:
            yaml = _import_yaml()
        except _SkipConfig as exc:
            return AutoconfigChange(target, path, "yaml", "skip", entry, str(exc))
        try:
            loaded = yaml.safe_load(text) if text.strip() else {}
        except Exception as exc:  # noqa: BLE001 - malformed YAML untouched
            return AutoconfigChange(
                target, path, "yaml", "skip", entry, f"invalid YAML ({exc})"
            )
        if isinstance(loaded, dict):
            servers = loaded.get("mcp_servers")
            if isinstance(servers, dict) and servers.get(ENTRY_NAME) == entry_expected(entry):
                return AutoconfigChange(
                    target, path, "yaml", "noop", entry, "already configured"
                )
        try:
            text = _hermes_new_text(text, entry)
        except _SkipConfig as exc:
            message = str(exc)
            if message == "already configured":
                return AutoconfigChange(
                    target, path, "yaml", "noop", entry, "already configured"
                )
            return AutoconfigChange(target, path, "yaml", "skip", entry, message)
        action = "update"
        detail = "set mcp_servers.minics"
    if not apply:
        return AutoconfigChange(
            target, path, "yaml", action, entry, f"would {detail}"
        )
    _atomic_write(path, text, mode=_file_mode(path))
    return AutoconfigChange(target, path, "yaml", action, entry, detail)


# ---------------------------------------------------------------------------
# Codex TOML (text-preserving edit + tomllib validation)
# ---------------------------------------------------------------------------
def _toml_section(entry: dict[str, Any]) -> list[str]:
    args = ", ".join(json.dumps(arg, ensure_ascii=False) for arg in entry["args"])
    return [
        "[mcp_servers.minics]",
        f'command = {json.dumps(entry["command"], ensure_ascii=False)}',
        f"args = [{args}]",
    ]


def _codex_new_text(text: str, entry: dict[str, Any]) -> str:
    import tomllib

    original = tomllib.loads(text) if text.strip() else {}
    servers = original.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        raise _SkipConfig("'mcp_servers' is not a table")
    lines = text.splitlines()
    header_idx = None
    for index, line in enumerate(lines):
        if re.match(r'^\[\s*mcp_servers\.(?:"minics"|minics)\s*\]\s*(#.*)?$', line):
            header_idx = index
            break
    if header_idx is not None:
        end = len(lines)
        for index in range(header_idx + 1, len(lines)):
            if lines[index].lstrip().startswith("["):
                end = index
                break
        while end > header_idx + 1 and lines[end - 1].strip() == "":
            end -= 1
        new_lines = (
            lines[:header_idx] + _toml_section(entry) + [""] + lines[end:]
        )
        new_text = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")
    else:
        base = text.rstrip("\n")
        section = "\n".join(_toml_section(entry))
        new_text = f"{base}\n\n{section}\n" if base else f"{section}\n"
    try:
        new_doc = tomllib.loads(new_text)
    except Exception as exc:  # noqa: BLE001 - refuse invalid TOML
        raise _SkipConfig(f"refusing to write: edited TOML is invalid ({exc})") from exc
    expected = copy.deepcopy(original)
    expected_servers = dict(expected.get("mcp_servers") or {})
    expected_servers[ENTRY_NAME] = entry_expected(entry)
    expected["mcp_servers"] = expected_servers
    if new_doc != expected:
        raise _SkipConfig("refusing to write: round-trip validation changed other content")
    return new_text


def _edit_toml_config(
    target: str,
    path: Path,
    *,
    entry: dict[str, Any],
    create_if_missing: bool,
    apply: bool,
) -> AutoconfigChange:
    import tomllib

    existed = path.exists()
    if not existed and not create_if_missing:
        return AutoconfigChange(target, path, "toml", "skip", entry, "config file not found")
    if not existed:
        text = (
            "# MiniCS MCP server (created by `minics mcp --autoconfig`)\n"
            + "\n".join(_toml_section(entry))
            + "\n"
        )
        action = "create"
        detail = "create config.toml with the minics entry"
    else:
        text = path.read_text(encoding="utf-8")
        try:
            loaded = tomllib.loads(text) if text.strip() else {}
        except Exception as exc:  # noqa: BLE001 - malformed TOML untouched
            return AutoconfigChange(
                target, path, "toml", "skip", entry, f"invalid TOML ({exc})"
            )
        servers = loaded.get("mcp_servers")
        if isinstance(servers, dict) and servers.get(ENTRY_NAME) == entry_expected(entry):
            return AutoconfigChange(
                target, path, "toml", "noop", entry, "already configured"
            )
        try:
            text = _codex_new_text(text, entry)
        except _SkipConfig as exc:
            return AutoconfigChange(target, path, "toml", "skip", entry, str(exc))
        action = "update"
        detail = "set mcp_servers.minics"
    if not apply:
        return AutoconfigChange(target, path, "toml", action, entry, f"would {detail}")
    _atomic_write(path, text, mode=_file_mode(path))
    return AutoconfigChange(target, path, "toml", action, entry, detail)


# ---------------------------------------------------------------------------
# detection + entry point
# ---------------------------------------------------------------------------
def autoconfig(
    *,
    apply: bool = False,
    command: list[str] | None = None,
    home: str | None = None,
    env: dict[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> list[AutoconfigChange]:
    """Detect agent environments and add/update the ``minics`` MCP entry.

    Dry-run by default (``apply=False``); nothing is written unless ``apply`` is
    true.  Returns one :class:`AutoconfigChange` per detected target.
    """
    values = dict(os.environ if env is None else env)
    base = Path(values.get("HOME") or str(Path.home()))
    workdir = Path(cwd) if cwd is not None else Path.cwd()
    exe, args = build_mcp_entry(command=command, home=home)
    entry = {"command": exe, "args": args}
    changes: list[AutoconfigChange] = []

    hermes_dir = Path(values.get("HERMES_HOME") or (base / ".hermes"))
    if hermes_dir.exists():
        changes.append(
            _edit_yaml_config(
                "hermes",
                hermes_dir / "config.yaml",
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    codex_dir = Path(values.get("CODEX_HOME") or (base / ".codex"))
    if codex_dir.exists():
        changes.append(
            _edit_toml_config(
                "codex",
                codex_dir / "config.toml",
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    claude_json = base / ".claude.json"
    claude_settings = base / ".claude" / "settings.json"
    if claude_json.exists():
        changes.append(
            _edit_json_config(
                "claude",
                claude_json,
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=False,
                apply=apply,
            )
        )
    elif claude_settings.exists() or (base / ".claude").is_dir():
        changes.append(
            _edit_json_config(
                "claude",
                claude_settings,
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    xdg = Path(values.get("XDG_CONFIG_HOME") or (base / ".config"))
    opencode_path = xdg / "opencode" / "opencode.json"
    if opencode_path.exists():
        opencode_desired = {
            "type": "local",
            "command": [entry["command"], *entry["args"]],
            "enabled": True,
        }
        changes.append(
            _edit_json_config(
                "opencode",
                opencode_path,
                container_key="mcp",
                desired=opencode_desired,
                entry=entry,
                create_if_missing=False,
                apply=apply,
            )
        )

    openclaw_dir = Path(values.get("OPENCLAW_HOME") or (base / ".openclaw"))
    if openclaw_dir.exists():
        changes.append(
            _edit_json_config(
                "openclaw",
                openclaw_dir / "mcp.json",
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    agents_global = base / ".agents"
    if agents_global.is_dir():
        changes.append(
            _edit_json_config(
                "agents-global",
                agents_global / "mcp.json",
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    project_mcp = workdir / ".mcp.json"
    if project_mcp.exists():
        changes.append(
            _edit_json_config(
                "project-mcp",
                project_mcp,
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=False,
                apply=apply,
            )
        )

    project_agents = workdir / ".agents"
    if project_agents.is_dir():
        changes.append(
            _edit_json_config(
                "project-agents",
                project_agents / "mcp.json",
                container_key="mcpServers",
                desired=entry,
                entry=entry,
                create_if_missing=True,
                apply=apply,
            )
        )

    return changes


__all__ = [
    "AutoconfigChange",
    "ENTRY_NAME",
    "autoconfig",
    "build_mcp_entry",
    "resolve_minics_command",
]
