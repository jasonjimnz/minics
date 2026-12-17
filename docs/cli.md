# CLI reference

`minics` is the single entry point to the whole framework. Run
`minics --help` or `minics <command> --help` for the live reference. Almost
every command prints JSON, so output composes with `jq`; long operations report
progress in the terminal.

Global options (accepted before or after the command): `--home PATH` (override
`~/.minics` / `MINICS_HOME`), `--version`, `-h/--help`.

## At a glance

| Command | Purpose |
| --- | --- |
| `minics` / `minics app` | Launch the desktop app (PyWebView; falls back to the browser). |
| `minics serve` | Run the Flask web studio headless (`--host`, `--port`, `--no-browser`, `--debug`). |
| `minics proxy` | Run the OpenAI-compatible grounding proxy (FastAPI). |
| `minics mcp` | Run the MCP server (stdio/http/sse) or autoconfigure agent clients. |
| `minics init` | Create the `~/.minics` structure and run migrations. |
| `minics setup` | Configure LLM + embedding endpoints (wizard or flags). |
| `minics models` | List chat / embedding models from the endpoint. |
| `minics scan` | **Bulk-import every compatible document in a directory tree.** |
| `minics documents` | Import, list or index single documents. |
| `minics reindex` | Rebuild the vector index + graph (full or `--incremental`). |
| `minics search` | Hybrid retrieval (vector + graph, RRF fusion). |
| `minics datasets` | List or create datasets. |
| `minics entries` | List entries (filter by dataset, status, text). |
| `minics export` | Export a collection (ChatML / JSONL / Alpaca / ShareGPT / Markdown). |
| `minics skills` | Install / list the bundled MiniCS agent skillset. |
| `minics config` | Show or patch the configuration (secrets masked). |
| `minics info` | Show resolved paths and initialisation state. |
| `minics version` | Print the installed version. |

## `minics setup`

Wizard (no flags) or non-interactive flags; lists models, detects the embedding
dimension and runs a connection test with `--test`:

```bash
minics setup                                  # wizard
minics setup \
  --base-url http://localhost:8000/v1 --api-key sk-... --model qwen3-8b \
  --embedding-base-url http://localhost:11434/v1 --embedding-model bge-m3 --test
minics setup --rerank-model bge-reranker-v2-m3 --rerank-base-url http://localhost:7002 --test
minics setup --no-rerank                      # disable reranking
```

Flags: `--base-url`, `--api-key`, `--model`, `--embedding-base-url`,
`--embedding-api-key`, `--embedding-model`, `--embedding-dimension`,
`--rerank-base-url`, `--rerank-api-key`, `--rerank-model`, `--rerank-endpoint`,
`--rerank-pool`, `--no-rerank`, `--temperature`, `--max-tokens`, `--test`.

## `minics models`

```bash
minics models                                  # configured endpoints
minics models --base-url http://localhost:8000/v1 --api-key sk-...
```

Prints `{"chat": [...], "embedding": [...]}`.

## `minics scan` — bulk document import

Scans a directory (absolute, or relative to the current working directory),
converts every compatible document to markdown, and adds them **one by one**
to the store with live terminal progress (import → vector index → graph):

```bash
minics scan ./docs                     # every compatible format, recursive
minics scan /data/papers --pdf         # only PDFs
minics scan ./notes --markdown --txt   # only Markdown and plain text
minics scan ./docs --tags manuals,v2   # tag every imported document
minics scan ./docs --dry-run           # preview what would be imported
minics scan ./docs --no-index          # import only; index later via reindex
```

- **Format flags** `--markdown`, `--txt`, `--pdf`, `--docx`, `--latex` — with
  *no* format flag, **all compatible formats** are used.
- Supported extensions: `.pdf`, `.txt`/`.text`, `.md`/`.markdown`, `.docx`,
  `.tex`/`.latex`/`.ltx`.
- Hidden folders and vendor directories (`node_modules`, `.venv`, `__pycache__`,
  `dist`, …) are skipped automatically.
- **Duplicates are skipped** (same SHA-256), so re-running a scan is safe;
  per-file failures are reported and the scan continues.

## `minics documents`

```bash
minics documents --import paper.pdf handbook.md   # import + index (default)
minics documents --import notes.md --no-index     # import only
minics documents --index-ref 3                    # index one existing document
minics documents                                  # list documents
minics documents --search "fusion"                # filter by title/source
```

Imports are indexed (vector + graph) **by default**; `--no-index` skips
indexing (run `minics reindex` later), `--index-ref <id|public_id>` indexes one
document. Chunking is hierarchical (document → section → precept) with
parent retrieval; see [rag.md](rag.md).

## `minics reindex`

```bash
minics reindex                        # full rebuild (vector + graph) for ALL documents
minics reindex --incremental          # only re-embed documents/units whose hash changed
```

`--incremental` hashes each document (markdown + chunking config), reuses
stored vectors for unchanged units and deletes stale ones — the resulting
vectors are identical to a full rebuild, at O(delta) cost.

## `minics search`

```bash
minics search "how does RRF fusion work?"
minics search "sorting" --top-k 10 --no-graph
minics search "raw similarity" --no-rag
```

Prints JSON with the fused chunks, scores and ready-to-inject context text.
When a reranker is configured, chunks carry `rerank_score` and the
`diagnostics` report whether re-ranking was applied (and why not).

## `minics datasets` / `minics entries`

```bash
minics datasets --create "Support QA" --description "Ticket answers"
minics datasets
minics entries --dataset 1 --status approved --limit 20
minics entries --status in_review
```

Entry statuses: `draft`, `in_review`, `approved`, `rejected`.

## `minics export`

```bash
minics export my-collection -o train.jsonl --format jsonl --approved
```

Formats: `chatml` (default), `jsonl`, `alpaca`, `sharegpt`, `markdown`.
`--approved` restricts the export to approved entries; `--include-metadata`
adds entry metadata. Output is byte-identical to the UI and Python exports.

## `minics proxy` — OpenAI-compatible grounding gateway

Second server (FastAPI + uvicorn) exposing the index over the OpenAI protocol:
legacy `minics` grounding block and the `rag` grounding contract
(`strict`/`hybrid`, parsed `grounding.sources`, SSE grounding in the first
chunk, cloud LLM via env, optional Bearer auth, semantic cache). Full contract:
[proxy.md](proxy.md).

```bash
minics proxy                            # http://127.0.0.1:8766/v1
minics proxy --host 0.0.0.0 --port 9000

curl http://127.0.0.1:8766/v1/models
curl http://127.0.0.1:8766/health
curl -X POST http://127.0.0.1:8766/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"llm-base","messages":[{"role":"user","content":"How does Tyness score replies?"}]}'
```

## `minics mcp` — MCP server & agent autoconfiguration

Exposes retrieval, document import/list/index, datasets, grounded proxy
completions, eval and skills as **MCP tools**; `--autoconfig` wires the server
into detected agent environments. Full reference: [mcp.md](mcp.md).

```bash
minics mcp                                  # stdio (default; agents spawn this)
minics mcp --transport http --host 127.0.0.1 --port 8767
minics mcp --transport sse --host 0.0.0.0 --port 8767
minics mcp --autoconfig                    # DRY-RUN: show planned changes
minics mcp --autoconfig --apply            # write the minics entry only
minics mcp --autoconfig --apply --json     # single-line JSON result
```

Requires the optional extra: `pip install 'minichat-studio[mcp]'`
(autoconfig works without it).

## `minics skills` — install the agent skillset

Copies the MiniCS skillset **bundled inside the package** (never fetched from
GitHub) into an agent skills directory readable by Pi, OpenCode, Codex and any
skill-compatible agent (13 skills, including `minics-mcp` for the MCP server).
Every skill is validated before and after copying
(strict YAML frontmatter, `name` = directory ≤64 chars, `description` with
`"Use when …"` ≤1024 chars); a malformed skill aborts the install. Catalogue:
[skills.md](skills.md).

```bash
minics skills install                # project-local: ./.agents/skills/
minics skills install --global       # user-wide:     ~/.agents/skills/
minics skills install --interactive  # choose which skills to install
minics skills install --force        # overwrite existing skills
minics skills install --dir PATH     # custom target directory
minics skills install --pi-trust     # save the Pi project-trust decision
minics skills list                   # show bundled skills + install status
```

> **Pi note.** Pi loads project `.agents/skills/` only after the project
> directory is granted *project trust*. The installer saves that decision
> automatically when Pi is detected (or pass `--pi-trust` explicitly); inside
> Pi you can also run `/trust`, or start with `pi --approve`. Global installs
> (`~/.agents/skills/`) need no trust.

## `minics serve` / `minics app`

```bash
minics serve --port 8800
minics serve --host 0.0.0.0 --port 8765 --no-browser
minics app --port 8800
```

`minics serve` runs the Flask studio (browser); `minics app` (or plain
`minics`) launches the PyWebView desktop shell. See [serving.md](serving.md)
and [docker.md](docker.md).

## `minics config` / `minics info` / `minics init` / `minics version`

```bash
minics config                                  # show (secrets masked)
minics config --set '{"llm": {"temperature": 0.2}}'
minics info                                    # paths + initialised state
minics init                                    # create ~/.minics (idempotent)
minics version                                 # minics <version>
```

Configuration keys (including `vector_store` backends and the `cache` settings)
are documented in [configuration.md](configuration.md); environment variables
(`MINICS_HOME`, `LLM_*`, `PROXY_API_KEY`, `MINICS_CACHE_*`, `OTEL_*`,
`PHOENIX_*`) too.
