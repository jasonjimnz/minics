"""MiniCS MCP server — core capabilities as Model Context Protocol tools.

Optional dependency: the official ``mcp`` SDK (extras ``minichat-studio[mcp]``).
Nothing here imports ``mcp`` at module import time — the SDK is loaded lazily by
:func:`import_server_class` when the server is built, so the core package stays
dependency-light and ``import minics.mcp_server`` works without the extra.

Tools exposed (see ``docs/mcp.md``):

=====================  ==========================================================
tool                   purpose
=====================  ==========================================================
``retrieve``           hybrid retrieval (vector + graph + optional rerank)
``documents_import``   import a local file (+ index by default)
``documents_list``     list/search documents
``documents_index``    index one document (vector + graph)
``datasets_list``      list datasets
``datasets_create``    create a dataset
``entries_list``       list ChatML entries (filters)
``proxy_chat_completions``  grounded completions through the proxy app
``eval_run``           run the eval harness (``minics.eval``) on golden queries
``skills_list``        list bundled MiniCS agent skills
=====================  ==========================================================

Transports: ``stdio`` (default), ``http`` (streamable HTTP, endpoint ``/mcp``)
and ``sse`` (legacy SSE, endpoint ``/sse``).
"""

from __future__ import annotations

import inspect
from typing import Any

#: Names of the MCP tools registered by :func:`build_mcp_server`.
MCP_TOOL_NAMES = (
    "retrieve",
    "documents_import",
    "documents_list",
    "documents_index",
    "datasets_list",
    "datasets_create",
    "entries_list",
    "proxy_chat_completions",
    "eval_run",
    "skills_list",
)


class McpUnavailableError(RuntimeError):
    """Raised when the optional ``mcp`` SDK is not installed."""


def import_server_class():
    """Return the MCP server class (``MCPServer`` in mcp 2.x, ``FastMCP`` in 1.x)."""
    try:
        from mcp.server.mcpserver import MCPServer as server_class

        return server_class
    except ImportError:
        pass
    try:
        from mcp.server.fastmcp import FastMCP as server_class

        return server_class
    except ImportError as exc:
        raise McpUnavailableError(
            "The MiniCS MCP server requires the optional 'mcp' dependency. "
            "Install it with: pip install 'minichat-studio[mcp]' (or: pip install mcp)."
        ) from exc


# ---------------------------------------------------------------------------
# tool implementations (pure functions over an AppContext — easy to test)
# ---------------------------------------------------------------------------
def tool_retrieve(
    ctx,
    query: str,
    *,
    top_k: int | None = None,
    use_rag: bool = True,
    use_graph: bool = True,
    collection: str | None = None,
    document_ids: list[int] | None = None,
    rerank: bool | None = None,
) -> dict[str, Any]:
    if not str(query or "").strip():
        raise ValueError("query is required")
    result = ctx.retriever.retrieve(
        query,
        top_k=top_k,
        use_rag=use_rag,
        use_graph=use_graph,
        document_ids=document_ids or None,
        use_rerank=rerank,
        collection=collection,
    )
    return {
        "query": result.query,
        "chunks": [chunk.to_dict() for chunk in result.chunks],
        "citations": [citation.model_dump() for citation in result.citations()],
        "context_text": result.context_text(),
        "diagnostics": result.diagnostics,
    }


def tool_documents_list(
    ctx, *, search: str | None = None, status: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    documents = ctx.documents.list(search=search, status=status, limit=limit)
    return {"documents": [document.to_dict() for document in documents]}


def tool_documents_import(
    ctx,
    path: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    index: bool = True,
) -> dict[str, Any]:
    document = ctx.documents.import_file(path, title=title, tags=tags or None)
    indexed: dict[str, Any] = {"chunks": 0, "graph": False}
    if index:
        result = ctx.indexer.index_document(document.id)
        indexed["chunks"] = int(result.get("chunks", 0))
        try:
            if ctx.graph.is_available():
                ctx.graph_indexer.index_document(document.id)
                indexed["graph"] = True
        except Exception:  # noqa: BLE001 - graph is optional
            indexed["graph"] = False
    refreshed = ctx.documents.get(document.id)
    return {"document": refreshed.to_dict(), "indexed": indexed}


def tool_documents_index(
    ctx,
    ref: int | str,
    *,
    contextual: bool = False,
    progress: Any = None,
) -> dict[str, Any]:
    document = ctx.documents.get(ref)
    result = ctx.indexer.index_document(document.id)
    graph_indexed = False
    try:
        if ctx.graph.is_available():
            ctx.graph_indexer.index_document(document.id)
            graph_indexed = True
    except Exception:  # noqa: BLE001 - graph is optional
        graph_indexed = False
    payload: dict[str, Any] = {
        "document_id": int(document.id),
        "public_id": document.public_id,
        "chunks": int(result.get("chunks", 0)),
        "graph": graph_indexed,
    }
    if contextual:
        llm = None
        try:
            from minics.llm.env_client import has_env_llm

            if has_env_llm():
                from minics.rag.contextual import create_env_contextualizer

                llm = create_env_contextualizer()
        except Exception:  # noqa: BLE001 - fallback identity when env LLM missing
            llm = None
        payload["contextual"] = ctx.indexer.contextualize_document(document.id, llm=llm)
    return payload


def tool_datasets_list(ctx) -> dict[str, Any]:
    return {"datasets": [dataset.to_dict() for dataset in ctx.datasets.list()]}


def tool_datasets_create(ctx, name: str, *, description: str = "") -> dict[str, Any]:
    dataset = ctx.datasets.create(name, description=description)
    return {"dataset": dataset.to_dict()}


def tool_entries_list(
    ctx,
    *,
    dataset: int | str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int | None = 20,
) -> dict[str, Any]:
    entries = ctx.entries.list(dataset=dataset, status=status, search=search, limit=limit)
    return {"entries": [entry.to_dict() for entry in entries]}


def tool_proxy_chat_completions(
    ctx,
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    rag: dict[str, Any] | None = None,
    minics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from minics.proxy import create_proxy_app

    body: dict[str, Any] = {
        "model": model or "minics",
        "messages": list(messages or []),
        "stream": False,
    }
    if rag is not None:
        body["rag"] = rag
    if minics is not None:
        body["minics"] = minics
    client = TestClient(create_proxy_app(ctx))
    response = client.post("/v1/chat/completions", json=body)
    payload = response.json()
    if response.status_code != 200:
        message = ""
        if isinstance(payload, dict):
            message = str((payload.get("error") or {}).get("message") or payload)
        raise RuntimeError(f"proxy returned HTTP {response.status_code}: {message}")
    return payload


def tool_eval_run(
    ctx,
    golden: list[dict[str, Any]],
    *,
    k: int = 5,
    suite_name: str = "mcp-eval",
) -> dict[str, Any]:
    from minics.eval import EvalSuite

    if not golden:
        raise ValueError("golden must contain at least one query")
    report = EvalSuite(golden, ctx.retriever, k=int(k), suite_name=suite_name).run()
    return report.to_dict()


def tool_skills_list(ctx=None) -> dict[str, Any]:
    from minics.skills_install import (
        bundled_skills,
        default_target,
        installed_version,
    )

    local_target = default_target(False)
    skills = []
    for skill in bundled_skills():
        skills.append(
            {
                "name": skill.name,
                "description": skill.description,
                "source": str(skill.source),
                "installed_local": installed_version(local_target, skill.name),
            }
        )
    return {"skills": skills, "count": len(skills)}


# ---------------------------------------------------------------------------
# server construction
# ---------------------------------------------------------------------------
def build_mcp_server(ctx=None, *, name: str = "minics"):
    """Build the MCP server with all MiniCS tools registered (lazy `mcp` import)."""
    server_class = import_server_class()
    if ctx is None:
        from minics.services.context import get_context

        ctx = get_context()
    instructions = (
        "MiniCS local RAG framework. Use `retrieve` for hybrid retrieval over the "
        "document index, `documents_*` to ingest and index files, `datasets_*` / "
        "`entries_list` for the dataset library, `proxy_chat_completions` for "
        "grounded OpenAI-style completions, `eval_run` for retrieval evaluation "
        "and `skills_list` for the bundled agent skills."
    )
    try:
        server = server_class(name, instructions=instructions)
    except TypeError:  # pragma: no cover - older FastMCP signature
        server = server_class(name)

    @server.tool(
        name="retrieve",
        description="Hybrid retrieval (vector + graph, optional rerank) over the MiniCS index.",
    )
    def retrieve(
        query: str,
        top_k: int | None = None,
        use_rag: bool = True,
        use_graph: bool = True,
        collection: str | None = None,
        document_ids: list[int] | None = None,
        rerank: bool | None = None,
    ) -> dict[str, Any]:
        """Run hybrid retrieval and return chunks, citations, context text and diagnostics."""
        return tool_retrieve(
            ctx,
            query,
            top_k=top_k,
            use_rag=use_rag,
            use_graph=use_graph,
            collection=collection,
            document_ids=document_ids,
            rerank=rerank,
        )

    @server.tool(
        name="documents_import",
        description=(
            "Import a local document (PDF/TXT/Markdown/DOCX/LaTeX) and index it by default."
        ),
    )
    def documents_import(
        path: str,
        title: str | None = None,
        tags: list[str] | None = None,
        index: bool = True,
    ) -> dict[str, Any]:
        """Import a file into MiniCS and optionally index it (vector + graph)."""
        return tool_documents_import(ctx, path, title=title, tags=tags, index=index)

    @server.tool(
        name="documents_list",
        description="List or search imported documents.",
    )
    def documents_list(
        search: str | None = None,
        status: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """List documents (optionally filtered by title/source search or status)."""
        return tool_documents_list(ctx, search=search, status=status, limit=limit)

    @server.tool(
        name="documents_index",
        description="Index one document (vector + graph); optional contextual chunking.",
    )
    def documents_index(
        ref: int | str,
        contextual: bool = False,
    ) -> dict[str, Any]:
        """Index a document by id/public_id; with contextual=True prepend identity phrases."""
        return tool_documents_index(ctx, ref, contextual=contextual)

    @server.tool(name="datasets_list", description="List datasets in the MiniCS store.")
    def datasets_list() -> dict[str, Any]:
        """List datasets with their stats and metadata."""
        return tool_datasets_list(ctx)

    @server.tool(name="datasets_create", description="Create a MiniCS dataset.")
    def datasets_create(name: str, description: str = "") -> dict[str, Any]:
        """Create a dataset and return it."""
        return tool_datasets_create(ctx, name, description=description)

    @server.tool(
        name="entries_list",
        description="List ChatML entries, optionally filtered by dataset/status/search.",
    )
    def entries_list(
        dataset: int | str | None = None,
        status: str | None = None,
        search: str | None = None,
        limit: int | None = 20,
    ) -> dict[str, Any]:
        """List entries (draft/in_review/approved/rejected)."""
        return tool_entries_list(
            ctx, dataset=dataset, status=status, search=search, limit=limit
        )

    @server.tool(
        name="proxy_chat_completions",
        description=(
            "Run a grounded OpenAI-style chat completion through the MiniCS proxy "
            "(rag grounding contract or legacy minics options)."
        ),
    )
    def proxy_chat_completions(
        messages: list[dict[str, Any]],
        model: str | None = None,
        rag: dict[str, Any] | None = None,
        minics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST /v1/chat/completions in-process; returns the proxy JSON response."""
        return tool_proxy_chat_completions(
            ctx, messages, model=model, rag=rag, minics=minics
        )

    @server.tool(
        name="eval_run",
        description="Evaluate retrieval with golden queries (minics.eval) and return the report.",
    )
    def eval_run(
        golden: list[dict[str, Any]],
        k: int = 5,
        suite_name: str = "mcp-eval",
    ) -> dict[str, Any]:
        """Run EvalSuite over golden queries (id, query, spans) and return metrics."""
        return tool_eval_run(ctx, golden, k=k, suite_name=suite_name)

    @server.tool(name="skills_list", description="List the bundled MiniCS agent skills.")
    def skills_list() -> dict[str, Any]:
        """Return the bundled skills (name, description, install status)."""
        return tool_skills_list(ctx)

    return server


# ---------------------------------------------------------------------------
# serving
# ---------------------------------------------------------------------------
_TRANSPORTS = {"stdio": "stdio", "http": "streamable-http", "sse": "sse"}


def serve(
    *,
    home: str | None = None,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8767,
) -> None:
    """Run the MiniCS MCP server (blocking) over stdio, streamable HTTP or SSE."""
    # Resolve the optional dependency first so a missing extra fails fast with a
    # clear message before touching the store.
    import_server_class()
    from minics.services.context import get_context

    ctx = get_context(home)
    ctx.ensure_ready()
    server = build_mcp_server(ctx)
    transport_name = _TRANSPORTS.get(transport, transport)
    if transport_name == "stdio":
        server.run(transport="stdio")
        return
    run_kwargs: dict[str, Any] = {}
    try:
        parameters = inspect.signature(server.run).parameters
        accepts_kwargs = any(
            param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
        )
        if accepts_kwargs or "host" in parameters:
            run_kwargs = {"host": host, "port": port}
        else:  # pragma: no cover - older FastMCP keeps host/port in settings
            settings = getattr(server, "settings", None)
            if settings is not None:
                settings.host = host
                settings.port = port
    except (TypeError, ValueError):  # pragma: no cover
        run_kwargs = {"host": host, "port": port}
    server.run(transport=transport_name, **run_kwargs)


__all__ = [
    "MCP_TOOL_NAMES",
    "McpUnavailableError",
    "build_mcp_server",
    "import_server_class",
    "serve",
    "tool_datasets_create",
    "tool_datasets_list",
    "tool_documents_import",
    "tool_documents_index",
    "tool_documents_list",
    "tool_entries_list",
    "tool_eval_run",
    "tool_proxy_chat_completions",
    "tool_retrieve",
    "tool_skills_list",
]
