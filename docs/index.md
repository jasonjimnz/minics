# MiniCS documentation

Welcome to the **MiniCS Lite** documentation — *Mini ChatML Studio Lite*, a
local-first studio **and RAG framework** for building high quality LLM
datasets: a ChatML library, a hybrid RAG + graph grounding engine (hierarchical
precept units, multi-store vectors, contextual/incremental indexing), an
evaluation harness, opt-in OpenTelemetry tracing, a semantic cache, an
OpenAI-compatible **grounding proxy**, an **MCP server** with agent
autoconfiguration, LLM authoring tools and a desktop UI — all in one
`~/.minics` folder.

```bash
pip install minichat-studio              # from PyPI (Python ≥3.12)
pip install 'minichat-studio[mcp]'       # + MCP server support (minics mcp)
```

These documents explain **how the application is built, which libraries it uses
and why, and how every feature works**, from the SQLite writer thread to the
theme picker in the browser.

## Reading order

| # | Document | Read it to learn… |
| --- | --- | --- |
| 1 | [Installation](installation.md) | Installing from PyPI or source, requirements, verifying and upgrading. |
| 2 | [Getting started](getting-started.md) | Creating the store, the setup wizard, your first dataset and export. |
| 3 | [Features](features.md) | The full feature tour across library, grounding, retrieval and UI. |
| 4 | [CLI reference](cli.md) | Every `minics` subcommand: setup, `minics scan`, documents, search, export, and the skills installer. |
| 5 | [Agent skills](skills.md) | The bundled MiniCS skillset for Pi, OpenCode and Codex: installation and the full catalogue. |
| 6 | [Skill usage examples](skill-examples.md) | Deep, worked examples for every skill — terminal sessions, Python scripts and multi-skill playbooks. |
| 7 | [Architecture](architecture.md) | How the layers fit together, the request lifecycle, the concurrency model and the reasoning behind each big decision. |
| 7 | [Libraries](libraries.md) | What every dependency in `pyproject.toml` does, where it is used, and why it was chosen. |
| 8 | [Configuration](configuration.md) | Every config key, the setup wizard, `MINICS_HOME`, API-key masking and how config changes propagate. |
| 9 | [Core & backend](backend.md) | The SQLite writer thread, event bus, job manager, generic repository, domain entities, services, CLI and desktop shell. |
| 10 | [LLM layer](llm.md) | The OpenAI-protocol client, embeddings, structured output with fallbacks + truncation handling, the prompt library and the authoring helpers. |
| 11 | [RAG & graph](rag.md) | Document conversion, markdown-aware chunking, entity extraction, the Ladybug graph schema, ChromaDB, the indexing pipeline and RRF hybrid retrieval. |
| 12 | [Serving](serving.md) | `minics serve`, the Flask app factory, reverse proxies and WSGI notes. |
| 13 | [Proxy API](proxy.md) | The OpenAI-compatible `minics proxy`: `rag` grounding contract (strict/hybrid), `grounding.sources`, cloud LLM env, Bearer auth, SSE, legacy `minics` block and clients. |
| 13b | [Eval harness](eval.md) | `minics.eval`: golden spans, Recall@k/Precision@k, honesty, JSON reports, baseline snapshot (delta=0) and regression gate. |
| 13c | [Semantic cache](cache.md) | `minics.cache.SemanticCache`: key = query+collection+top_k+grounding+index_version, TTL/LRU, proxy `cached` hits and streaming replay. |
| 13d | [Observability (OTel)](observability.md) | Opt-in OpenTelemetry spans (retrieval channels, fusion, rerank, generation) → OTLP/Phoenix, off by default. |
| 13e | [MCP server & autoconfig](mcp.md) | `minics mcp` tools over stdio/http/sse and `minics mcp --autoconfig` for Hermes/Codex/Claude/OpenCode/OpenClaw/.agents. |
| 13f | [Public API & semver](public-api.md) | Declared public API (`minics.rag`, `minics.eval`, `minics.proxy`, …), deprecation policy (≥2 minors) and 0.7.0 compatibility checks. |
| 13g | [Vector store migration](migration-stores.md) | ChromaDB, SQLite, Qdrant, pgvector: configuration, parity guarantees and local→prod migration. |
| 14 | [Docker](docker.md) | Running MiniCS as a server container: build, volumes, first-run setup, operations. |
| 15 | [HTTP API](api.md) | Every REST endpoint, the SSE event stream, the background-job workflow and error mapping. |
| 16 | [Frontend](frontend.md) | The no-build SPA: module layout, hash routing, SSE consumption, theming, the markdown renderer, the graph canvas and every screen. |
| 17 | [Data & storage](storage.md) | The `~/.minics` store, the three embedded databases, backups, portability and privacy. |
| 17 | [Development](development.md) | Setting up a dev environment, running tests, fixtures, code style, schema migrations and contribution workflow. |
| 18 | [Colab + vLLM example](colab-example.md) | Running the whole MiniCS library programmatically on a free Google Colab T4 GPU, with vLLM serving the chat + embedding models in the background. |

## Cheat sheet

### Start the app

```bash
pip install minichat-studio               # from PyPI (or minichat-studio[mcp])
minics init && minics setup && minics    # desktop (PyWebView)
minics serve --port 8800                 # browser only — auto-creates the store on first run
docker compose up -d --build             # or as a server container (see docs/docker.md)
```

### Talk to the API

```bash
curl http://127.0.0.1:8765/api/health
curl http://127.0.0.1:8765/api/overview
curl -X POST http://127.0.0.1:8765/api/retrieval/search \
     -H "Content-Type: application/json" -d '{"query": "what is RRF?"}'
```

### Bulk-import a directory + install agent skills

```bash
minics scan ./docs --tags kb          # every compatible document, indexed one by one
minics reindex --incremental          # re-embed only changed documents/units
minics skills install --global        # install the 13 bundled skills for your agents
```

### Grounded API, MCP and tracing

```bash
minics proxy                          # OpenAI-compatible grounding gateway (:8766)
minics mcp --autoconfig --apply       # wire MiniCS into detected agent configs
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006   # opt-in tracing (Phoenix)
```

### Use as a Python library

```python
from minics.services.context import get_context

ctx = get_context()
ctx.datasets.create("Support QA")
ctx.retriever.retrieve("hybrid search").context_text()
```

### Run the tests

```bash
pytest -q
ruff check src tests
```

## Where the code lives

```
src/minics/
├── core/        paths, config, SQLite, events, jobs, repository, utils
├── domain/      pydantic entities (Dataset, Entry, Collection, Document, …)
├── documents/   PDF/DOCX/TXT/MD/TeX → markdown conversion
├── llm/         OpenAI client, embeddings, structured output, prompts
├── rag/         chunking (flat/hierarchical), contextual, entities, graph,
│                vectorstore + stores/ (chroma/sqlite/qdrant/pgvector), indexer,
│                fusion, retriever
├── eval/        EvalSuite, golden spans, metrics, JSON report, baselines, gate
├── proxy/       FastAPI OpenAI-compatible grounding gateway (rag + legacy minics)
├── services/    the library API (datasets, entries, collections, documents,
│                authoring, chat, export, repositories, context)
├── otel/        opt-in OpenTelemetry tracing (off by default, zero import when off)
├── cache.py     SemanticCache (stdlib; TTL/LRU/index-version keys)
├── mcp_server.py  MCP tools + stdio/http/sse server (optional `mcp` extra)
├── autoconfig.py  agent MCP config detection/editing (dry-run default)
├── deprecation.py semver deprecation helpers (≥2 minors window)
├── skills/      bundled agent skills (13)
├── server/      Flask app factory + REST blueprints + SSE + static SPA
│   └── static/  the frontend (api.js, ui.js, views.js, app.js, app.css)
├── desktop.py   PyWebView desktop shell
└── cli.py       the `minics` command
```

## Glossary

| Term | Meaning |
| --- | --- |
| **ChatML** | The `{"messages": [{role, content}, …]}` format used for training samples. |
| **Entry** | One ChatML training sample inside a dataset, with status, tags, notes, quality score and version history. |
| **Collection** | A curated, ordered, exportable set of entries. |
| **Document** | An imported source file plus its cleaned markdown. |
| **Chunk / unit** | A hierarchical piece of a document (section → precept/chunk); the unit of retrieval, expanded to its section parent with its route. |
| **Index version** | Monotonic counter bumped on every index mutation; part of the semantic-cache key. |
| **Grounding** | Injecting retrieved chunks into a prompt so the model answers from your material. |
| **RRF** | Reciprocal Rank Fusion — combining ranked lists from multiple retrievers. |
| **Job** | A background task running on the worker pool with progress events. |
| **Event** | A message on the in-process bus, streamed to the UI over SSE. |
