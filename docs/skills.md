# Agent skills

MiniCS ships a complete **agent skillset** — precise, task-focused
instructions that teach coding agents (Pi, OpenCode, Codex and any other
skill-compatible agent) how to drive MiniCS from the CLI and the Python
library. The skills are **bundled inside the PyPI package**: installation is a
local file copy, no GitHub access needed.

## Installing

```bash
minics skills install                # project-local: ./.agents/skills/
minics skills install --global       # user-wide:     ~/.agents/skills/
minics skills install --interactive  # pick individual skills
minics skills install --force        # overwrite an existing installation
minics skills install --pi-trust     # save the Pi project-trust decision
minics skills list                   # see what is bundled / installed
```

- **Local (default)** — installs into `./.agents/skills/` relative to the
  current working directory. Commit the folder to your repository so the whole
  team (and their agents) get the same skillset.
- **Global** — installs into `~/.agents/skills/`, available in every project.
- `--interactive` lets you install only the sub-skills you need.
- Skills are skipped when already present; use `--force` to update them after
  upgrading MiniCS.

Each skill is a directory containing a `SKILL.md` with YAML frontmatter
(`name` + `description`) — the format agents use to decide when to load a
skill. Your agent will pick them up on its next session. For worked sessions
per skill, see [Skill usage examples](skill-examples.md).

## The skillset

13 bundled skills: one parent skill plus twelve focused sub-skills.

### Validation & format limits

Every bundled skill is validated by the installer **before** and **after**
copying into the target directory (`minics.skills_install.validate_skill`):

- strict **YAML frontmatter** (`--- … ---`); an unquoted `: ` in a description
  breaks parsing and silently drops the skill, so it is rejected;
- `name` equals the skill directory, lowercase letters/digits with single
  hyphens, **≤ 64 characters**;
- `description` present with the trigger phrase **"Use when …"**, **≤ 1024
  characters** (the Agent Skills specification limit enforced by Pi, OpenCode
  and Codex — there is no 60-char limit);
- non-empty body with an H1 heading.

A malformed bundled skill aborts the install without writing anything; the
installer is idempotent (existing skills are skipped unless `--force`).
`tests/test_skills_audit.py` runs the same validation plus checks that every
documented CLI flag and Python API call exists.

### `minics` — the parent skill

The map of everything: what MiniCS is, the core concepts (datasets, entries,
documents, collections, grounding), the standard workflow
(`init → setup → scan → app`), the quick CLI reference, the `~/.minics` store
layout and the project principles. It links to every sub-skill, so agents
start here and drill down as needed.

### `minics-setup` — endpoint configuration

Wiring the LLM and embedding endpoints: the interactive wizard, the
non-interactive flags, model discovery (`minics models`), config patching
(`minics config --set`) and a troubleshooting table (missing `/v1`, embedding
dimension changes, empty model lists, `MINICS_HOME`).

### `minics-documents` — ingestion and indexing

The document pipeline: supported formats, **`minics scan`** for bulk directory
import (format flags, `--tags`, `--dry-run`, `--no-index`, duplicate skipping,
failure tolerance), single-file imports (`minics documents --import`), and
indexing/reindexing — plus what to do when scan skips a file or the graph
stays empty.

### `minics-datasets` — datasets and entries

Datasets as containers, the ChatML entry shape (system/user/assistant), the
draft → review → approved lifecycle, automatic versioning on message edits,
real-time ChatML validation, and the recommended order: import knowledge
*before* generating entries.

### `minics-authoring` — LLM-assisted authoring

The four structured-output helpers: **enhance assistant**
(`enhance_entry_fields`), **suggest tags** (`suggest_tags`), **evaluate**
(`evaluate_entry` — six dimensions: clarity, correctness, completeness,
instruction_following, format, safety) and **generate grounded**
(`generate_entry`) — plus `clean_document` / `enrich_graph`, with the
recommended evaluate-then-enhance loop.

### `minics-retrieval` — hybrid search

Vector search (ChromaDB/SQLite/Qdrant/pgvector) + Ladybug graph topology fused
with Reciprocal Rank Fusion: `minics search`, hierarchical precept units with
small-to-big parent retrieval, contextual/incremental indexing, tuning knobs
(`top_k`, `rrf_k`, weights, `parent_retrieval`, graph hops), graceful
degradation, `minics.eval` and OTel tracing.

### `minics-chat` — grounded chat

Per-conversation **RAG / Graph / Grounding** toggles, previewing what
retrieval *would* inject without forcing it into the prompt, `[n]` citation
references, and a validation loop that separates retrieval problems from
model problems.

### `minics-export` — collections and formats

Curating approved entries into collections and exporting to **ChatML, JSONL,
Alpaca, ShareGPT and Markdown** — byte-identical from UI, CLI or Python, with
per-format guidance (multi-turn data, `--approved`, export versioning).

### `minics-python` — library usage

The `AppContext` service API for scripting and automation: `get_context()`,
`ensure_ready()`, an end-to-end example (dataset → import → incremental index
→ retrieve → export), the full service map, `minics.eval`, `minics.cache`,
`minics.otel`, `minics.proxy` snippets and the local-first caveats (single
SQLite writer, isolated homes via `MINICS_HOME`).

### `minics-server` — headless serving

`minics serve` vs `minics app`, the prebuilt **GHCR** server image
(`ghcr.io/jasonjimnz/minics`), volumes and first-run behaviour, health
endpoints, and reverse-proxy notes (SSE buffering).

### `minics-skills` — the installer itself

How to install/update the skillset: local vs global targets, `--interactive`,
`--force`, `--dir`, `--pi-trust`, the validation rules and format limits
(name/directory ≤64, description ≤1024 with `"Use when …"`, strict YAML), the
list of bundled skills and when to reinstall (after upgrading
`minichat-studio`).

### `minics-proxy` — the OpenAI-compatible grounding proxy

`minics proxy` (FastAPI): the `rag` grounding contract (strict/hybrid,
numbered full-text context, parsed `grounding.sources`, honesty), cloud LLM via
env (`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL` + extra headers), optional
`PROXY_API_KEY` Bearer auth, SSE streaming with grounding in the first chunk,
semantic cache (`MINICS_CACHE_*`, `cached: true`), `minics.trace_id`, `/health`
and the legacy `minics` options block — with OpenAI SDK examples.

### `minics-mcp` — MCP server & agent autoconfiguration

`minics mcp` exposes `retrieve`, `documents_import`, `documents_list`,
`documents_index`, `datasets_list`, `datasets_create`, `entries_list`,
`proxy_chat_completions`, `eval_run` and `skills_list` over stdio (default),
streamable HTTP (`/mcp`) and SSE (`/sse`). `minics mcp --autoconfig` detects
Hermes, Codex, Claude, OpenCode, OpenClaw, `.agents` and project `.mcp.json`
configs and adds/updates only the `minics` entry (dry-run by default,
`--apply`, idempotent). See [mcp.md](mcp.md).

## Agent compatibility

The `SKILL.md` + frontmatter format is the emerging cross-agent standard:

| Agent | Where it looks |
| --- | --- |
| **Pi** | `.agents/skills/` in the project or home directory. |
| **OpenCode** | `.agents/skills/` (project) / `~/.agents/skills/` (global). |
| **Codex** | `.agents/skills/` (project) / `~/.agents/skills/` (global). |
| Others | Any agent that reads the agent-skills format. |

That is exactly the layout `minics skills install` writes — install once and
every compatible agent in the project benefits.

### Pi project trust

The SKILL.md files themselves are fully Pi-compatible; the one Pi-specific
behaviour is **project trust**: Pi treats project-level `.agents/skills/` as a
trust-protected resource and silently skips it until the project directory has
been approved. `minics skills install` saves that decision automatically when
a Pi installation is detected (or pass `--pi-trust` explicitly). Alternatives:

- run `/trust` inside Pi and approve the project, or
- start Pi once with `pi --approve`, or
- use `minics skills install --global` — `~/.agents/skills/` is user scope and
  loads without any trust decision.

Decisions are stored in `~/.pi/agent/trust.json` (`{"<dir>": true}`); the
closest parent directory decision applies. Restart Pi or run `/reload` after
installing.
