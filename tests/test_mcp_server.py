"""M2 — MiniCS MCP server: optional dependency, stdio/http/sse handshakes and tools.

Gate: real MCP handshake — ``initialize`` + ``list_tools`` + ``call_tool``
(retrieval and the other core tools) through the committed MCP test client
(``tests/mcp_test_client.py``) against the real ``minics mcp`` server process.
"""

from __future__ import annotations

import hashlib
import json
import re
import socket
import subprocess
import sys
import threading
import time

import pytest

from tests.mcp_test_client import (
    clean_env,
    http_session,
    parse_tool_result,
    sse_session,
    stdio_session,
)

EXPECTED_TOOLS = {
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
}


# ---------------------------------------------------------------------------
# fake OpenAI-compatible endpoint (embeddings + chat) for the seeded home
# ---------------------------------------------------------------------------
def bow_embed(texts, *, dim=16):
    vectors = []
    for text in texts:
        vector = [0.0] * dim
        for token in re.findall(r"[a-záéíóúñ0-9/]+", str(text).lower()):
            digest = hashlib.md5(token.encode()).digest()
            vector[digest[0] % dim] += 1.0
        norm = sum(value * value for value in vector) ** 0.5 or 1.0
        vectors.append([value / norm for value in vector])
    return vectors


def _start_fake_openai():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.rstrip("/").endswith("/models"):
                payload = json.dumps(
                    {"object": "list", "data": [{"id": "fake-embed"}, {"id": "fake-chat"}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path.endswith("/embeddings"):
                inputs = body.get("input") or []
                if isinstance(inputs, str):
                    inputs = [inputs]
                vectors = bow_embed(inputs)
                payload = json.dumps(
                    {
                        "object": "list",
                        "data": [
                            {"object": "embedding", "index": index, "embedding": vector}
                            for index, vector in enumerate(vectors)
                        ],
                        "model": body.get("model", "fake-embed"),
                        "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    }
                ).encode()
            elif self.path.endswith("/chat/completions"):
                payload = json.dumps(
                    {
                        "id": "chatcmpl-mcp",
                        "object": "chat.completion",
                        "created": 1,
                        "model": body.get("model", "fake-chat"),
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": "La deuda prescribe a los cuatro años [1].",
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    }
                ).encode()
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # pragma: no cover
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


@pytest.fixture()
def seeded_home(tmp_path):
    """MiniCS home with two indexed legal documents and a fake OpenAI endpoint."""
    from minics.core.config import Config
    from minics.services.context import AppContext

    server, base_url = _start_fake_openai()
    home = tmp_path / "minics-home"
    config = Config()
    ctx = AppContext(str(home), config=config)
    ctx.ensure_ready()
    ctx.update_config(
        {
            "llm": {"base_url": base_url, "model": "fake-chat", "api_key": "local"},
            "embedding": {
                "base_url": base_url,
                "model": "fake-embed",
                "dimension": 16,
                "chunk_size": 1000,
                "chunk_overlap": 0,
            },
            "vector_store": {"backend": "sqlite"},
        }
    )
    documents = [
        (
            "Ley 58/2003",
            "# Ley 58/2003\n\n## Título II. La deuda tributaria\n\n"
            "Artículo 68. Prescripción de la deuda tributaria\n\n"
            "La deuda tributaria prescribe a los cuatro años desde la declaración.\n\n"
            "Artículo 115. Facultades de comprobación\n\n"
            "La administración podrá comprobar las obligaciones tributarias.",
        ),
        (
            "Ley 29/1987",
            "# Ley 29/1987\n\n## Título II. Prescripción\n\n"
            "Artículo 20. Prescripción del impuesto de sucesiones\n\n"
            "La prescripción del impuesto de sucesiones llega a los cinco años.\n",
        ),
    ]
    for title, markdown in documents:
        document = ctx.documents.add_text(markdown, title=title)
        ctx.indexer.index_document(document.id)
        ctx.graph_indexer.index_document(document.id)
    ctx.close()
    yield home
    server.shutdown()


def _require_mcp():
    pytest.importorskip(
        "mcp", reason="optional dependency 'mcp' not installed (pip install 'minichat-studio[mcp]')"
    )


# ---------------------------------------------------------------------------
# optional dependency guard
# ---------------------------------------------------------------------------
def test_mcp_server_module_imports_without_mcp_package(tmp_path):
    """Importing the MCP server module must not require the optional `mcp` SDK."""
    script = r"""
import sys
import minics.mcp_server as mcp_server
assert "mcp" not in sys.modules, "importing minics.mcp_server must be lazy"
assert "retrieve" in mcp_server.MCP_TOOL_NAMES
assert "autoconfig" not in sys.modules
print("TOOLS", len(mcp_server.MCP_TOOL_NAMES))
"""
    env = clean_env({"HOME": str(tmp_path)})
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert f"TOOLS {len(EXPECTED_TOOLS)}" in result.stdout


def test_mcp_missing_dependency_has_actionable_error(monkeypatch, capsys):
    from minics import mcp_server

    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", None)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", None)
    with pytest.raises(mcp_server.McpUnavailableError) as excinfo:
        mcp_server.import_server_class()
    message = str(excinfo.value)
    assert "mcp" in message and "minichat-studio[mcp]" in message

    class _Args:
        autoconfig = False
        transport = "stdio"
        host = "127.0.0.1"
        port = 8767
        apply = False
        dry_run = False
        json = False
        home = None

    from minics.cli import cmd_mcp

    assert cmd_mcp(_Args()) == 1
    captured = capsys.readouterr()
    assert "minichat-studio[mcp]" in captured.err


# ---------------------------------------------------------------------------
# stdio handshake: initialize + list_tools + call_tool (retrieval & friends)
# ---------------------------------------------------------------------------
def test_mcp_stdio_handshake_list_tools_and_core_tool_calls(seeded_home, tmp_path):
    _require_mcp()

    async def calls(session):
        listed = await session.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        retrieve = await session.call_tool(
            "retrieve",
            {"query": "prescripción de la deuda tributaria a los cuatro años", "top_k": 3},
        )
        documents = await session.call_tool("documents_list", {})
        created = await session.call_tool(
            "datasets_create", {"name": "MCP QA", "description": "created via MCP"}
        )
        datasets = await session.call_tool("datasets_list", {})
        evaluation = await session.call_tool(
            "eval_run",
            {
                "golden": [
                    {
                        "id": "q-prescripcion",
                        "query": "prescripción de la deuda tributaria a los cuatro años",
                        "spans": [{"unit": "art. 68", "doc_id": 1}],
                    }
                ],
                "k": 3,
            },
        )
        proxy = await session.call_tool(
            "proxy_chat_completions",
            {
                "messages": [{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
                "rag": {"top_k": 3, "grounding": "strict"},
            },
        )
        skills = await session.call_tool("skills_list", {})
        return {
            "server": session.server_info.name if session.server_info else "",
            "tools": tools,
            "retrieve": parse_tool_result(retrieve),
            "documents": parse_tool_result(documents),
            "created": parse_tool_result(created),
            "datasets": parse_tool_result(datasets),
            "evaluation": parse_tool_result(evaluation),
            "proxy": parse_tool_result(proxy),
            "skills": parse_tool_result(skills),
        }

    result = stdio_session(seeded_home, calls)
    assert result["server"] == "minics"
    assert EXPECTED_TOOLS <= set(result["tools"])
    for name in EXPECTED_TOOLS:
        tool = result["tools"][name]
        assert tool.description, f"tool {name} needs a description"
        schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
        assert schema, f"tool {name} needs an input schema"

    retrieve = result["retrieve"]
    assert retrieve["chunks"], "retrieval tool returned no chunks"
    top = retrieve["chunks"][0]
    assert top["document_title"] in ("Ley 58/2003", "Ley 29/1987")
    assert retrieve["context_text"]
    diagnostics = retrieve["diagnostics"]
    assert "vector" in diagnostics["channels"] and "graph" in diagnostics["channels"]
    assert diagnostics["vector_hits"] >= 1 and diagnostics["graph_hits"] >= 1
    assert result["retrieve"]["query"]

    documents = result["documents"]
    assert len(documents["documents"]) == 2
    assert {doc["title"] for doc in documents["documents"]} == {"Ley 58/2003", "Ley 29/1987"}

    assert result["created"]["dataset"]["name"] == "MCP QA"
    assert any(ds["name"] == "MCP QA" for ds in result["datasets"]["datasets"])

    metrics = result["evaluation"]["metrics"]
    assert metrics["recall_at_k"] == pytest.approx(1.0)
    assert result["evaluation"]["suite"] == "mcp-eval"
    assert result["evaluation"]["k"] == 3

    proxy = result["proxy"]
    assert proxy["grounding"]["applied"] is True
    assert proxy["grounding"]["sources"]
    assert "minics" in proxy

    skills = result["skills"]
    skill_names = {skill["name"] for skill in skills["skills"]}
    assert {"minics", "minics-retrieval", "minics-mcp"} <= skill_names
    assert len(skills["skills"]) >= 13


def test_mcp_documents_import_and_index_tools(seeded_home, tmp_path):
    _require_mcp()
    source = tmp_path / "nueva-norma.md"
    source.write_text(
        "# Norma nueva\n\n## Título I\n\nArtículo 1. Materia\n\n"
        "El precepto nuevo regula la materia con un plazo de seis meses.\n",
        encoding="utf-8",
    )

    async def calls(session):
        imported = await session.call_tool(
            "documents_import",
            {"path": str(source), "title": "Norma nueva", "index": True},
        )
        listed = await session.call_tool("documents_list", {"search": "Norma nueva"})
        indexed = await session.call_tool(
            "documents_index", {"ref": parse_tool_result(imported)["document"]["public_id"]}
        )
        entries = await session.call_tool("entries_list", {"limit": 5})
        return {
            "imported": parse_tool_result(imported),
            "listed": parse_tool_result(listed),
            "indexed": parse_tool_result(indexed),
            "entries": parse_tool_result(entries),
        }

    result = stdio_session(seeded_home, calls)
    imported = result["imported"]
    assert imported["document"]["title"] == "Norma nueva"
    assert imported["indexed"]["chunks"] >= 1
    assert any(doc["title"] == "Norma nueva" for doc in result["listed"]["documents"])
    assert result["indexed"]["document_id"] == imported["document"]["id"]
    assert result["indexed"]["chunks"] >= 1
    assert result["entries"]["entries"] == [] or isinstance(result["entries"]["entries"], list)


# ---------------------------------------------------------------------------
# remote transports: streamable HTTP and SSE
# ---------------------------------------------------------------------------
def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_port(port: int, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"port {port} did not open")


def _spawn_http_mcp(home, transport: str):
    from minics import __version__  # noqa: F401 - ensure package importable

    port = _free_port()
    args = [
        sys.executable,
        "-m",
        "minics",
        "--home",
        str(home),
        "mcp",
        "--transport",
        transport,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    env = clean_env({"HOME": str(home)})
    process = subprocess.Popen(
        args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        _wait_port(port)
    except Exception as exc:
        process.terminate()
        out, err = process.communicate(timeout=5)
        raise AssertionError(f"MCP {transport} server did not start: {out}\n{err}") from exc
    return process, port


def test_mcp_http_transport_handshake(seeded_home):
    _require_mcp()
    process, port = _spawn_http_mcp(seeded_home, "http")
    try:

        async def calls(session):
            listed = await session.list_tools()
            result = await session.call_tool(
                "retrieve", {"query": "prescripción de la deuda tributaria", "top_k": 2}
            )
            return {
                "tools": [tool.name for tool in listed.tools],
                "retrieve": parse_tool_result(result),
            }

        result = http_session(f"http://127.0.0.1:{port}/mcp", calls)
        assert EXPECTED_TOOLS <= set(result["tools"])
        assert result["retrieve"]["chunks"]
    finally:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            process.kill()


def test_mcp_sse_transport_handshake(seeded_home):
    _require_mcp()
    process, port = _spawn_http_mcp(seeded_home, "sse")
    try:

        async def calls(session):
            listed = await session.list_tools()
            return {"tools": [tool.name for tool in listed.tools]}

        result = sse_session(f"http://127.0.0.1:{port}/sse", calls)
        assert EXPECTED_TOOLS <= set(result["tools"])
    finally:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            process.kill()
