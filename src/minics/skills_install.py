"""Install the MiniCS agent skillset bundled inside the package.

The skills live as package data under ``minics/skills/`` — each skill is a
directory with a ``SKILL.md`` (YAML frontmatter with ``name`` and
``description``), the format understood by Pi, OpenCode, Codex and any other
agent that reads ``.agents/skills/``.  Installing never touches the network:
everything is copied straight from the installed ``minichat-studio`` package.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

#: Fallback list of bundled skill directory names, used for ordering.
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)

#: Agent Skills specification limits enforced by Pi/OpenCode/Codex.
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024
ALLOWED_FRONTMATTER_KEYS = frozenset(
    {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
        "disable-model-invocation",
    }
)


@dataclass(frozen=True)
class BundledSkill:
    """One skill bundled with the package."""

    name: str
    description: str
    source: Path
    description_quoted: bool = False

    @property
    def files(self) -> list[Path]:
        return sorted(p for p in self.source.rglob("*") if p.is_file())


def skills_root() -> Path:
    """Directory holding the bundled skills (inside the installed package)."""
    return Path(__file__).resolve().parent / "skills"


def bundled_skills() -> list[BundledSkill]:
    """Parse every bundled ``SKILL.md`` frontmatter, sorted by name."""
    skills: list[BundledSkill] = []
    root = skills_root()
    if not root.is_dir():
        return skills
    for skill_dir in sorted(root.iterdir()):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        match = FRONTMATTER_RE.match(skill_md.read_text(encoding="utf-8"))
        name, description = skill_dir.name, ""
        description_quoted = False
        if match:
            for line in match.group(1).splitlines():
                if line.startswith("description:"):
                    raw = line.split(":", 1)[1].strip()
                    description_quoted = len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'"
                    description = raw.strip("\"'")
        skills.append(
            BundledSkill(
                name=name,
                description=description,
                source=skill_dir,
                description_quoted=description_quoted,
            )
        )
    return skills


def description_yaml_issue(skill: BundledSkill) -> str | None:
    """Return a problem string when a description breaks strict YAML parsing.

    An unquoted plain scalar may not contain ``: `` (colon + space) — Pi's
    frontmatter parser rejects the whole skill in that case, so the skill is
    silently dropped from the agent's catalog. Detect it before shipping.
    """
    if skill.description_quoted:
        return None
    if ": " in skill.description or skill.description.rstrip().endswith(":"):
        return 'unquoted description contains ": " — wrap the value in double quotes'
    return None


def skill_frontmatter(skill: BundledSkill) -> dict | None:
    """Parse the skill's YAML frontmatter strictly (``None`` when malformed)."""
    skill_md = skill.source / "SKILL.md"
    if not skill_md.is_file():
        return None
    match = FRONTMATTER_RE.match(skill_md.read_text(encoding="utf-8"))
    if not match:
        return None
    try:
        import yaml
    except ImportError:  # pragma: no cover - PyYAML is a transitive dependency
        return None
    try:
        data = yaml.safe_load(match.group(1))
    except Exception:  # noqa: BLE001 - malformed YAML is reported as invalid
        return None
    return data if isinstance(data, dict) else None


def validate_skill(skill: BundledSkill) -> list[str]:
    """Return the list of problems that would make a skill invalid for agents."""
    issues: list[str] = []
    skill_md = skill.source / "SKILL.md"
    if not skill_md.is_file():
        return [f"missing SKILL.md in {skill.source.name}"]
    text = skill_md.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        return ["missing or malformed YAML frontmatter (--- ... ---)"]
    try:
        import yaml
    except ImportError:  # pragma: no cover - PyYAML is a transitive dependency
        yaml = None  # type: ignore[assignment]
    if yaml is not None:
        try:
            frontmatter = yaml.safe_load(match.group(1))
        except Exception as exc:  # noqa: BLE001 - strict YAML validation
            return [f"frontmatter is not valid YAML: {exc}"]
        if not isinstance(frontmatter, dict):
            return ["frontmatter is not a YAML mapping"]
    else:  # pragma: no cover - fallback without PyYAML
        frontmatter = {}
        for line in match.group(1).splitlines():
            if ":" in line and not line.startswith(" "):
                key, value = line.split(":", 1)
                frontmatter[key.strip()] = value.strip().strip("\"'")

    unknown = sorted(set(frontmatter) - ALLOWED_FRONTMATTER_KEYS)
    if unknown:
        issues.append(f"unknown frontmatter keys: {', '.join(unknown)}")

    declared_name = frontmatter.get("name")
    if not isinstance(declared_name, str) or not declared_name.strip():
        issues.append("frontmatter is missing 'name'")
    else:
        if declared_name != skill.source.name:
            issues.append(
                f"name {declared_name!r} does not match the skill directory "
                f"{skill.source.name!r}"
            )
        if not NAME_RE.match(declared_name):
            issues.append("name must be lowercase letters, digits and single hyphens")
        if len(declared_name) > MAX_NAME_LENGTH:
            issues.append(f"name exceeds {MAX_NAME_LENGTH} characters")

    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        issues.append("frontmatter is missing 'description'")
    else:
        if len(description) > MAX_DESCRIPTION_LENGTH:
            issues.append(
                f"description is {len(description)} chars (max {MAX_DESCRIPTION_LENGTH})"
            )
        if "Use when" not in description:
            issues.append("description must include the trigger phrase 'Use when …'")
        if description != description.strip():
            issues.append("description has leading/trailing whitespace")
        yaml_issue = description_yaml_issue(
            BundledSkill(
                name=str(declared_name or skill.name),
                description=description,
                source=skill.source,
                description_quoted=(
                    "description:" in match.group(1)
                    and bool(
                        re.search(r"^description:\s*[\"']", match.group(1), flags=re.MULTILINE)
                    )
                ),
            )
        )
        if yaml_issue:
            issues.append(yaml_issue)

    body = text[match.end() :].strip()
    if not body:
        issues.append("empty skill body")
    elif not re.search(r"^# \S", body, flags=re.MULTILINE):
        issues.append("skill body needs an H1 heading")
    return issues


def default_target(global_install: bool) -> Path:
    """Local default is ``./.agents/skills``; global is ``~/.agents/skills``."""
    if global_install:
        return Path.home() / ".agents" / "skills"
    return Path.cwd() / ".agents" / "skills"


def installed_version(target: Path, name: str) -> bool:
    return (target / name / "SKILL.md").is_file()


# --- Pi (pi.dev) project-trust integration ---------------------------------
#
# Pi discovers project-level ``.agents/skills`` only after the working
# directory has been granted *project trust* (a saved decision in
# ``~/.pi/agent/trust.json`` mapping a canonical directory to ``true``).
# Without it, Pi silently skips every installed skill — the most common
# reason skills "do not work" with Pi.  Registering a trust decision for the
# project directory fixes discovery on the next Pi start.

TRUST_TRUE = True


def pi_agent_dir() -> Path:
    """Pi's agent configuration directory (honours PI_CONFIG_DIR when set)."""
    override = os.environ.get("PI_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".pi" / "agent"


def pi_installed() -> bool:
    """Heuristic: Pi is present when its agent directory exists."""
    return pi_agent_dir().is_dir()


def trust_file() -> Path:
    return pi_agent_dir() / "trust.json"


def read_pi_trust() -> dict[str, bool]:
    """Read Pi's saved project-trust decisions (empty when absent)."""
    path = trust_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, bool)} if isinstance(data, dict) else {}


def register_pi_trust(project_dir: Path, *, trusted: bool = True) -> bool:
    """Save a project-trust decision for ``project_dir`` in Pi's trust store.

    Returns ``True`` when the decision was written (or already existed).
    """
    canonical = str(project_dir.resolve())
    decisions = read_pi_trust()
    if decisions.get(canonical) is trusted:
        return True
    decisions[canonical] = trusted
    path = trust_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(decisions, indent=2) + "\n", encoding="utf-8")
    return True


def pi_trust_decision(project_dir: Path) -> bool | None:
    """Return Pi's saved decision for ``project_dir`` (None = not decided)."""
    return read_pi_trust().get(str(project_dir.resolve()))


def install_skills(
    target: Path,
    *,
    names: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[list[str], list[str]]:
    """Copy bundled skills into ``target``.

    Returns ``(installed, skipped)`` skill names.  A skill is skipped when it
    already exists and ``force`` is false, or when it is not in ``names``.
    """
    wanted = {n.strip() for n in (names or []) if n and n.strip()}
    bundled = bundled_skills()
    unknown = wanted - {s.name for s in bundled}
    if unknown:
        raise KeyError(f"Unknown skill(s): {', '.join(sorted(unknown))}")
    # Validate every skill that would be installed BEFORE writing anything, so
    # a malformed bundled skill can never reach an agent's skills directory.
    for skill in bundled:
        if wanted and skill.name not in wanted:
            continue
        issues = validate_skill(skill)
        if issues:
            raise ValueError(
                f"Invalid bundled skill '{skill.name}': {'; '.join(issues)}"
            )
    installed: list[str] = []
    skipped: list[str] = []
    for skill in bundled:
        if wanted and skill.name not in wanted:
            skipped.append(skill.name)
            continue
        destination = target / skill.name
        if destination.exists() and not force:
            skipped.append(skill.name)
            continue
        if not dry_run:
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(skill.source, destination)
            installed_skill = BundledSkill(
                name=skill.name,
                description=skill.description,
                source=destination,
                description_quoted=skill.description_quoted,
            )
            written_issues = validate_skill(installed_skill)
            if written_issues:
                shutil.rmtree(destination, ignore_errors=True)
                raise ValueError(
                    f"Installed skill '{skill.name}' failed validation: "
                    f"{'; '.join(written_issues)}"
                )
        installed.append(skill.name)
    return installed, skipped
