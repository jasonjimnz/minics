# MCP server & agent autoconfiguration

MiniCS ships a **Model Context Protocol** server (`minics mcp`) that exposes its
core capabilities as MCP tools, plus an **autoconfigurator**
(`minics mcp --autoconfig`) that wires the server into agent environments
(Hermes, Codex, Claude, OpenCode, OpenClaw, `.agents`, project `.mcp.json`).

The MCP SDK is an **optional dependency** — the core package stays light:

```bash
pip install 'minichat-studio[mcp]'     # installs the official `mcp` SDK
```

Without the extra, `minics mcp` exits with an actionable message; the
autoconfigurator works without it.

---

## 1. Running the server

```bash
minics mcp                                        # stdio (default; agents spawn this)
minics mcp --transport http --host 127.0.0.1 --port 8767   # streamable HTTP → /mcp
minics mcp --transport sse  --host 0.0.0.0  --port 8767    # legacy SSE → /sse
minics --home /data mcp                           # explicit MiniCS store
```

| Transport | Endpoint | Use |
| --- | --- | --- |
| `stdio` (default) | stdin/stdout JSON-RPC | Local agents spawning the server as a child process. |
| `http` | `http://<host>:<port>/mcp` | Remote / container agents (streamable HTTP). |
| `sse` | `http://<host>:<port>/sse` (+ `/messages/`) | Legacy SSE clients. |

The server uses the same `~/.minics` store and config as the studio/proxy
(`--home` or `MINICS_HOME` override). Retrieval, indexing and proxy completions
work out of the box with the configured embedding/LLM endpoints.

## 2. Tools

All tools return JSON (MCP `content` text and structured content).

| Tool | Arguments | Returns / behaviour |
| --- | --- | --- |
| `retrieve` | `query` (required), `top_k`, `use_rag=true`, `use_graph=true`, `collection`, `document_ids`, `rerank` | Hybrid retrieval (vector + graph, optional rerank) → `chunks[]` (unit, route, parent text, scores, channels), `citations[]`, `context_text`, `diagnostics` (`channels`, `vector_hits`, `graph_hits`, `rerank`, `rerank_reason`). |
| `documents_import` | `path` (required), `title`, `tags`, `index=true` | Imports a local file (PDF/TXT/Markdown/DOCX/LaTeX) and indexes it (vector + graph) unless `index=false`; returns the document + `indexed: {chunks, graph}`. |
| `documents_list` | `search`, `status`, `limit` | List/search imported documents. |
| `documents_index` | `ref` (id or public_id), `contextual=false` | Indexes one document (vector + graph). With `contextual=true` prepends identity phrases (`minics.rag.contextual`), using the env cloud LLM when configured and the deterministic fallback otherwise. |
| `datasets_list` | — | All datasets with stats. |
| `datasets_create` | `name`, `description` | Creates a dataset and returns it. |
| `entries_list` | `dataset`, `status`, `search`, `limit=20` | Lists ChatML entries (`draft` / `in_review` / `approved` / `rejected`). |
| `proxy_chat_completions` | `messages` (required), `model`, `rag`, `minics` | Runs a non-streaming completion through the proxy app (`minics.proxy.create_proxy_app`) in-process. Use `rag: {"grounding": "strict", "top_k": 8}` for the grounding contract (`grounding.sources[]`, honesty) or `minics: {...}` for the legacy options block. Errors return the proxy error message. |
| `eval_run` | `golden` (required: `[{id, query, spans:[{unit, doc_id} | {unit_id} | {start, end}]}]`), `k=5`, `suite_name="mcp-eval"` | Runs `minics.eval.EvalSuite` against the store retriever → report JSON (`metrics`, `queries`, `to_json`-equivalent dict). |
| `skills_list` | — | The bundled agent skills (name, description, source path, local install status). |

Example `eval_run` arguments:

```json
{
  "golden": [
    {"id": "q-prescripcion", "query": "prescripción de la deuda tributaria",
     "spans": [{"unit": "art. 68", "doc_id": 1}]}
  ],
  "k": 3
}
```

## 3. Autoconfiguration

```bash
minics mcp --autoconfig                    # DRY-RUN (default): prints the plan
minics mcp --autoconfig --apply            # write the entries
minics mcp --autoconfig --apply --json     # single-line JSON result
minics --home /data mcp --autoconfig --apply   # entries get `--home /data`
```

Detected environments and formats:

| Target | Config path (env override) | Format written |
| --- | --- | --- |
| `hermes` | `~/.hermes/config.yaml` (`HERMES_HOME`) | YAML `mcp_servers.minics: {command, args}` — text-preserving edit (comments and other servers kept) |
| `codex` | `~/.codex/config.toml` (`CODEX_HOME`) | TOML `[mcp_servers.minics] command = "…" args = ["mcp"]` |
| `claude` | `~/.claude.json` or `~/.claude/settings.json` | JSON `mcpServers.minics: {command, args}` |
| `opencode` | `~/.config/opencode/opencode.json` (`XDG_CONFIG_HOME`) | JSON `mcp.minics: {type: "local", command: [exe, "mcp", …], enabled: true}` |
| `openclaw` | `~/.openclaw/mcp.json` (`OPENCLAW_HOME`) | JSON `mcpServers.minics: {command, args}` |
| `agents-global` | `~/.agents/mcp.json` | JSON `mcpServers.minics` |
| `project-mcp` | `<cwd>/.mcp.json` | JSON `mcpServers.minics` |
| `project-agents` | `<cwd>/.agents/mcp.json` | JSON `mcpServers.minics` |

An environment is *detected* when its config file exists, or (for `hermes`,
`codex`, `claude`, `openclaw`, `agents-global`, `project-agents`) when its
directory exists — a missing config file is then created with only the `minics`
entry. `project-mcp` is only touched when `<cwd>/.mcp.json` already exists.

Command resolution: the `minics` console script next to the running interpreter
(works for venv/uv installs even when the agent PATH differs) → `minics` on
PATH → `python -m minics`.

### Safety guarantees

- **Dry-run by default.** `--apply` writes; `--dry-run` (accepted together)
  always wins and never writes.
- **Idempotent.** A second `--apply` reports `noop` for every target and leaves
  files byte-identical.
- **Only the `minics` entry.** Other servers/keys/comments are preserved; YAML
  (Hermes) and TOML (Codex) are edited in place (line-based, comments kept) and
  JSON keeps its indentation.
- **Refuse on mismatch.** After every edit the file is re-parsed and compared
  against the original: if anything besides `mcp_servers.minics` changed, the
  target is `skip` and the file is left untouched. Malformed JSON/TOML/YAML,
  non-object containers (`mcp_servers: "…"`), or flow-style Hermes
  `mcp_servers` are reported as `skip` — never clobbered.
- Writes are atomic (temp file + `os.replace`) and preserve the file mode.

### Remote agents / containers

For remote or containerised agents, run `minics mcp --transport http --host
0.0.0.0 --port 8767` (or `--transport sse`) and configure the agent manually
with the URL `http://<host>:8767/mcp` (or `/sse`). Autoconfig entries use local
stdio.

## 4. Agent examples

**Hermes** (`~/.hermes/config.yaml`, produced by `--autoconfig --apply`):

```yaml
mcp_servers:
  social-tyness:
    url: http://127.0.0.1:8092/mcp
  minics:
    command: "/path/to/venv/bin/minics"
    args: ["mcp"]
```

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.minics]
command = "/path/to/venv/bin/minics"
args = ["mcp"]
```

**Claude / generic JSON** (`~/.claude.json`, `.mcp.json`, `~/.agents/mcp.json`):

```json
{
  "mcpServers": {
    "minics": {
      "command": "/path/to/venv/bin/minics",
      "args": ["mcp"]
    }
  }
}
```

**OpenCode** (`~/.config/opencode/opencode.json`):

```json
{
  "mcp": {
    "minics": {
      "type": "local",
      "command": ["/path/to/venv/bin/minics", "mcp"],
      "enabled": true
    }
  }
}
```

## 5. Client example (Python MCP SDK)

```python
import asyncio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

async def main():
    params = StdioServerParameters(command="minics", args=["mcp"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print([tool.name for tool in tools.tools])
            result = await session.call_tool(
                "retrieve", {"query": "prescripción de la deuda tributaria", "top_k": 5}
            )
            print(result.content[0].text)

asyncio.run(main())
```

The repository's committed test client (`tests/mcp_test_client.py`) uses this
same stdio/HTTP/SSE flow against the real `minics mcp` server.

## 6. Tests & verification

```bash
env -u PYTHONPATH .venv/bin/python -m pytest tests/test_mcp_server.py tests/test_autoconfig.py -q
```

- `tests/test_mcp_server.py`: optional-dependency guard (importing the module
  does not import `mcp`; missing extra → actionable error), **real handshake**
  (`initialize` + `list_tools` + `call_tool` for `retrieve`, `documents_*`,
  `datasets_*`, `entries_list`, `proxy_chat_completions`, `eval_run`,
  `skills_list`) over **stdio**, **streamable HTTP** and **SSE**.
- `tests/test_autoconfig.py`: isolated sandbox (`HOME`/`XDG_CONFIG_HOME`
  redirected) covering dry-run, apply (only `minics` entries written, other
  servers/comments preserved), idempotent re-run, stale-entry update,
  invalid-config `skip`, directory-without-config creation and the CLI
  (`--autoconfig`, `--apply`, `--dry-run`, `--json`).

## 7. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `The MiniCS MCP server requires the optional 'mcp' dependency` | `pip install 'minichat-studio[mcp]'` (or `pip install mcp`). |
| Agent does not list `minics` tools | Run `minics mcp --autoconfig --apply`, check the reported paths, restart the agent; for Claude/Codex use `~/.claude.json` / `~/.codex/config.toml`. |
| `retrieve` returns chunks but `diagnostics.vector_hits` is 0 | Embedding endpoint/model not configured; run `minics setup --test` (the graph channel still answers). |
| `proxy_chat_completions` fails | The proxy needs an LLM endpoint: configure `llm` (studio config) or the `LLM_*` env vars; the error message carries the upstream reason. |
| `hermes` target is `skip` | `mcp_servers` in `config.yaml` uses flow/compact YAML or is not a mapping — add the `minics` entry manually (see example above). |
