"""FastAPI proxy that exposes MiniCS retrieval-augmented chat as an
OpenAI-compatible API (grounding gateway).

Two grounding surfaces, both OpenAI-compatible:

* **Grounding contract (``"rag"`` block)** — the gateway contract:
  ``{"rag": {"collection", "top_k", "rerank", "max_context",
  "grounding": "strict"|"hybrid"}}``.  Retrieval runs first over the configured
  stores; numbered context blocks with the full unit text + action metadata are
  injected into the cloud LLM prompt (``LLM_BASE_URL``/``LLM_API_KEY``/
  ``LLM_MODEL`` + extra headers by env); the answer's ``[n]`` citations are
  parsed into ``grounding.sources[]`` (``applied: false`` when the model cites
  nothing).  Streaming sends ``grounding`` in the first chunk (``role:
  assistant``, empty delta).  Proxy clients authenticate with the proxy's own
  Bearer key (``PROXY_API_KEY``); the cloud key never leaves the proxy.
* **Legacy ``"minics"`` block** — the 0.5/0.6 request shape, kept unchanged for
  backward compatibility.

Fallbacks: cloud LLM down → 502 with the reason (never an invented answer);
retrieval down → the LLM is called without context and ``grounding.applied`` is
``false`` with ``reason: "retrieval_failed"``.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from minics import __version__
from minics.cache import SemanticCache
from minics.llm.client import LLMError, build_openai_client
from minics.llm.env_client import build_env_llm_client, env_llm_settings
from minics.otel import (
    attach_tracing,
    current_span,
    current_trace_id,
    mark_error,
    set_attributes,
    span,
)
from minics.proxy.grounding import (
    build_context_blocks,
    context_tokens,
    hybrid_system_prompt,
    parse_citations,
    source_from_candidate,
    strict_system_prompt,
)
from minics.proxy.schemas import (
    ChatCompletionRequest,
    MinicsOptions,
    ModelListResponse,
    ModelObject,
    RagOptions,
)
from minics.services.context import AppContext, get_context

LOGGER = logging.getLogger("minics.proxy")

#: Injected above the caller's messages when legacy grounding is active.
GROUNDING_TEMPLATE = """Use the reference material below to answer.

- Cite sources inline as [n] matching the numbered references.
- If the material does not contain the answer, say so and answer from general knowledge.
- Never contradict the reference material.

References:
{context}
"""


def _proxy_api_key() -> str:
    return (
        os.environ.get("PROXY_API_KEY") or os.environ.get("MINICS_PROXY_API_KEY") or ""
    ).strip()


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return bool(default)
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        return int(raw)
    except ValueError:
        return int(default)


def create_proxy_app(ctx: AppContext | None = None) -> FastAPI:
    """Build the proxy FastAPI application.

    OTel tracing is attached automatically when ``OTEL_EXPORTER_OTLP_ENDPOINT``
    is configured (off by default — no import, no-op spans).
    """
    ctx = ctx or get_context()
    attach_tracing()
    cache_settings = ctx.config.cache
    cache_enabled = _env_flag("MINICS_CACHE_ENABLED", cache_settings.enabled)
    cache_ttl = _env_float("MINICS_CACHE_TTL", cache_settings.ttl_seconds)
    cache_max_entries = _env_int("MINICS_CACHE_MAX_ENTRIES", cache_settings.max_entries)
    semantic_cache: SemanticCache | None = (
        SemanticCache(
            ttl_seconds=cache_ttl,
            max_entries=cache_max_entries,
            index_version=lambda: ctx.index_version(),
        )
        if cache_enabled
        else None
    )
    app = FastAPI(
        title="MiniCS Proxy",
        version=__version__,
        description=(
            "OpenAI-compatible endpoint backed by MiniCS hybrid retrieval "
            "(RAG + knowledge graph + optional rerank) with grounded answers "
            "and source attribution."
        ),
    )

    # ------------------------------------------------------------------
    # auth
    # ------------------------------------------------------------------
    def _unauthorized(request: Request) -> JSONResponse | None:
        expected = _proxy_api_key()
        if not expected:
            return None
        header = request.headers.get("authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if token != expected:
            return JSONResponse(
                status_code=401,
                content={
                    "error": {
                        "message": "Invalid API key",
                        "type": "invalid_request_error",
                        "code": "invalid_api_key",
                    }
                },
            )
        return None

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _last_user_text(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            if message.get("role") == "user":
                content = message.get("content") or ""
                if isinstance(content, list):  # multimodal content parts
                    content = " ".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                return str(content).strip()
        return ""

    def _retrieve(query: str, options: MinicsOptions):
        """Run retrieval; returns ``(result, citations)`` — both may be empty."""
        if not query or not options.use_grounding:
            return None, []
        if not ctx.config.is_ready():
            return None, []
        if not (options.use_rag or options.use_graph):
            return None, []
        try:
            result = ctx.retriever.retrieve(
                query,
                top_k=options.top_k,
                use_rag=options.use_rag,
                use_graph=options.use_graph,
                document_ids=options.document_ids or None,
            )
        except Exception as exc:  # noqa: BLE001 - never fail the chat on retrieval
            LOGGER.warning("retrieval failed: %s", exc)
            return None, []
        return result, result.citations()

    def _metadata(result, options: MinicsOptions, model: str) -> dict[str, Any]:
        """Build the ``minics`` block attached to every response."""
        block: dict[str, Any] = {
            "version": __version__,
            "model": model,
            "grounded": bool(result is not None and result.chunks),
        }
        if result is None:
            block["retrieval"] = {"used": False}
            return block
        documents: dict[int, str] = {}
        for chunk in result.chunks:
            if chunk.document_id:
                documents.setdefault(chunk.document_id, chunk.document_title)
        block["retrieval"] = {
            "used": bool(result.chunks),
            "query": result.query,
            "used_rag": result.used_rag,
            "used_graph": result.used_graph,
            "rerank": bool(result.diagnostics.get("rerank")),
            "top_k": options.top_k,
            "chunks": len(result.chunks),
            "documents": [{"id": doc_id, "title": title} for doc_id, title in documents.items()],
            "citations": [c.model_dump() for c in result.citations()],
            "diagnostics": result.diagnostics,
        }
        return block

    def _grounded_messages(
        messages: list[dict[str, Any]], result, options: MinicsOptions
    ) -> list[dict[str, Any]]:
        if result is None or not result.chunks:
            return messages
        context = result.context_text(max_chars=options.max_context_chars)
        grounding = GROUNDING_TEMPLATE.format(context=context)
        return _prepend_system(messages, grounding)

    @staticmethod
    def _prepend_system(
        messages: list[dict[str, Any]], system_text: str
    ) -> list[dict[str, Any]]:
        forwarded = [dict(m) for m in messages]
        for message in forwarded:
            if message.get("role") == "system":
                message["content"] = (
                    f"{system_text}\n\n{message.get('content', '')}".strip()
                )
                break
        else:
            forwarded.insert(0, {"role": "system", "content": system_text})
        return forwarded

    def _upstream_payload(request: ChatCompletionRequest, options: MinicsOptions) -> dict[str, Any]:
        payload = request.model_dump(
            exclude_none=True, exclude={"minics", "rag", "stream", "messages"}
        )
        payload["model"] = payload.get("model") or ctx.config.llm.model
        return payload

    # -- grounding (rag contract) ---------------------------------------
    def _source_entry(candidate: dict[str, Any], *, grounded: bool) -> dict[str, Any]:
        entry = source_from_candidate(candidate)
        entry["grounded"] = grounded
        return entry

    def _context_grounding(
        candidates: list[dict[str, Any]],
        context: str,
        mode: str,
        reason: str | None = None,
        *,
        streaming: bool = False,
    ) -> dict[str, Any]:
        """Grounding derived from the retrieved context (streaming/legacy)."""
        sources = [_source_entry(candidate, grounded=True) for candidate in candidates]
        applied = bool(candidates)
        block: dict[str, Any] = {
            "applied": applied,
            "mode": mode,
            "sources": sources if applied else [],
            "context_tokens": context_tokens(context),
        }
        if not applied:
            block["reason"] = reason or "no_context"
            block["candidates"] = []
        if streaming:
            block["streaming"] = True
        return block

    def _answer_grounding(
        answer: str,
        candidates: list[dict[str, Any]],
        context: str,
        mode: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Grounding parsed from the model answer citations."""
        cited = parse_citations(answer or "", candidates)
        cited_ids = {str(item.get("id")) for item in cited}
        sources = [_source_entry(item, grounded=True) for item in cited]
        if mode == "hybrid":
            for candidate in candidates:
                if str(candidate.get("id")) not in cited_ids:
                    sources.append(_source_entry(candidate, grounded=False))
        applied = bool(cited)
        block: dict[str, Any] = {
            "applied": applied,
            "mode": mode,
            "sources": sources,
            "context_tokens": context_tokens(context),
        }
        if not applied:
            block["reason"] = reason or ("no_citations" if candidates else "no_context")
            block["candidates"] = [source_from_candidate(item) for item in candidates]
        return block

    def _rag_client(request: ChatCompletionRequest) -> tuple[Any, str]:
        """Cloud LLM client (env-configured when present) + model name.

        The configured cloud model always wins: the request's ``model`` is a
        client-facing alias (e.g. ``"minics"``) and must never leak upstream.
        """
        env_settings = env_llm_settings()
        if env_settings.configured:
            client = build_env_llm_client()
            model = env_settings.model or ctx.config.llm.model or request.model or "minics"
            return client, model
        client = build_openai_client(ctx.config)
        model = ctx.config.llm.model or request.model or "minics"
        return client, model

    def _rag_retrieve(
        query: str, rag: RagOptions
    ) -> tuple[Any, list[dict[str, Any]], str, str | None]:
        """Retrieve context for a ``rag`` request.

        Returns ``(result, candidates, context, reason)``; never raises.
        """
        if not query:
            return None, [], "", "no_query"
        try:
            result = ctx.retriever.retrieve(
                query,
                top_k=rag.top_k,
                use_rag=True,
                use_graph=True,
                document_ids=rag.document_ids or None,
                use_rerank=rag.rerank,
                collection=rag.collection,
            )
        except Exception as exc:  # noqa: BLE001 - fall back to ungrounded prompt
            LOGGER.warning("retrieval failed: %s", exc)
            return None, [], "", "retrieval_failed"
        if not result or not getattr(result, "chunks", None):
            return result, [], "", "no_context"
        context, candidates = build_context_blocks(
            result.chunks, max_context_tokens=rag.max_context
        )
        reason = None if candidates else "no_context"
        return result, candidates, context, reason

    def _rag_system_prompt(mode: str, context: str) -> str:
        if context:
            return strict_system_prompt(context) if mode == "strict" else hybrid_system_prompt(
                context
            )
        if mode == "strict":
            return (
                "No hay contexto recuperado del sistema. Responde exactamente: "
                '"no hay información en el sistema" y no inventes fuentes ni datos.'
            )
        return (
            "No hay contexto recuperado del sistema. Responde con tu conocimiento "
            "general, sin citar fuentes del sistema."
        )

    # ------------------------------------------------------------------
    # routes
    # ------------------------------------------------------------------
    @app.get("/health")
    def health() -> dict[str, Any]:
        config = ctx.config
        env_settings = env_llm_settings()
        cache_info: dict[str, Any] = {
            "enabled": semantic_cache is not None,
            "ttl_seconds": cache_ttl,
            "max_entries": cache_max_entries,
        }
        if semantic_cache is not None:
            cache_info.update(semantic_cache.stats())
        return {
            "status": "ok" if config.is_ready() else "degraded",
            "service": "minics-proxy",
            "version": __version__,
            "model": env_settings.model or config.llm.model,
            "ready": config.is_ready(),
            "rerank": config.rerank_ready,
            "cloud_llm": env_settings.to_dict(),
            "auth": bool(_proxy_api_key()),
            "cache": cache_info,
        }

    @app.get("/v1/models")
    def list_models(request: Request) -> Any:
        denied = _unauthorized(request)
        if denied is not None:
            return denied
        env_settings = env_llm_settings()
        return ModelListResponse(
            data=[
                ModelObject(
                    id=env_settings.model or ctx.config.llm.model or "minics",
                    owned_by="minics",
                )
            ]
        )

    @app.post("/v1/chat/completions")
    def chat_completions(request: ChatCompletionRequest, http_request: Request):
        denied = _unauthorized(http_request)
        if denied is not None:
            return denied
        if request.rag is not None:
            return _rag_chat_completions(request, request.rag)

        started = time.time()
        options = request.minics or MinicsOptions()
        messages = [m.model_dump(exclude_none=True) for m in request.messages]
        query = _last_user_text(messages)
        model = request.model or ctx.config.llm.model or "minics"
        with span(
            "minics.proxy.chat_completion",
            {
                "proxy.contract": "minics",
                "proxy.endpoint": "/v1/chat/completions",
                "request.model": request.model or "",
                "request.stream": bool(request.stream),
                "retrieval.top_k": int(options.top_k or ctx.config.retrieval.top_k),
            },
        ) as root_span:
            trace_id = current_trace_id()
            with span(
                "minics.proxy.retrieval",
                {"retrieval.top_k": int(options.top_k or ctx.config.retrieval.top_k)},
            ) as retrieval_span:
                retrieval_started = time.perf_counter()
                # 1-2. retrieval happens first, before anything is sent upstream.
                result, _citations = _retrieve(query, options)
                set_attributes(
                    retrieval_span,
                    _retrieval_span_attributes(result, retrieval_started),
                )
            metadata = _metadata(result, options, model)
            if trace_id:
                metadata["trace_id"] = trace_id

            # 3. build the grounded prompt.
            forwarded = _grounded_messages(messages, result, options)

            # 4. call the configured LLM endpoint (cloud env when configured).
            try:
                client, env_model = _rag_client(request)
                model = env_model or model
                metadata["model"] = model
            except Exception as exc:  # noqa: BLE001
                mark_error(root_span, str(exc), exc)
                set_attributes(
                    root_span,
                    {
                        "http.status_code": 502,
                        "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                    },
                )
                return JSONResponse(
                    status_code=502, content={"error": {"message": str(exc)}}
                )

            if request.stream:
                parent = current_span()
                set_attributes(
                    root_span,
                    {
                        "generation.model": model,
                        "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                    },
                )
                return StreamingResponse(
                    _stream_response(
                        client,
                        request,
                        forwarded,
                        metadata,
                        model,
                        options,
                        parent_span=parent,
                    ),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )
            payload = _upstream_payload(request, options)
            payload["model"] = model
            with span(
                "minics.proxy.generation",
                {"generation.model": model, "generation.stream": False},
            ) as generation_span:
                generation_started = time.perf_counter()
                try:
                    response = client.chat.completions.create(
                        **payload, messages=forwarded
                    )
                except LLMError as exc:
                    set_attributes(
                        generation_span,
                        {
                            "generation.status": "error",
                            "generation.error": str(exc),
                            "generation.latency_ms": round(
                                (time.perf_counter() - generation_started) * 1000, 3
                            ),
                        },
                    )
                    mark_error(generation_span, str(exc), exc)
                    mark_error(root_span, str(exc), exc)
                    set_attributes(
                        root_span,
                        {
                            "http.status_code": 502,
                            "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                        },
                    )
                    return JSONResponse(
                        status_code=502, content={"error": {"message": str(exc)}}
                    )
                except Exception as exc:  # noqa: BLE001 - surface upstream errors
                    message = f"Upstream LLM request failed: {exc}"
                    set_attributes(
                        generation_span,
                        {
                            "generation.status": "error",
                            "generation.error": message,
                            "generation.latency_ms": round(
                                (time.perf_counter() - generation_started) * 1000, 3
                            ),
                        },
                    )
                    mark_error(generation_span, message, exc)
                    mark_error(root_span, message, exc)
                    set_attributes(
                        root_span,
                        {
                            "http.status_code": 502,
                            "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                        },
                    )
                    return JSONResponse(
                        status_code=502, content={"error": {"message": message}}
                    )
                set_attributes(
                    generation_span,
                    {
                        "generation.status": "ok",
                        "generation.latency_ms": round(
                            (time.perf_counter() - generation_started) * 1000, 3
                        ),
                    },
                )

            body = response.model_dump(exclude_none=True)
            metadata["latency_ms"] = int((time.time() - started) * 1000)
            body["minics"] = metadata
            candidates = []
            context = ""
            if result is not None and result.chunks:
                context, candidates = build_context_blocks(
                    result.chunks, max_context_tokens=options.max_context_chars
                )
            grounding = _context_grounding(candidates, context, "legacy", "no_context")
            body["grounding"] = grounding
            set_attributes(
                root_span,
                {
                    "http.status_code": 200,
                    "grounding.applied": bool(grounding["applied"]),
                    "grounding.sources_count": len(grounding["sources"]),
                    "grounding.context_tokens": int(grounding["context_tokens"]),
                    "generation.model": model,
                    "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                },
            )
            return JSONResponse(content=body)

    def _retrieval_span_attributes(result, started_at: float) -> dict[str, Any]:
        diagnostics = getattr(result, "diagnostics", None) or {}
        return {
            "retrieval.latency_ms": round(
                (time.perf_counter() - started_at) * 1000, 3
            ),
            "retrieval.n_fused": diagnostics.get("fused", 0),
            "retrieval.n_candidates.vector": diagnostics.get("vector_hits", 0),
            "retrieval.n_candidates.graph": diagnostics.get("graph_hits", 0),
            "retrieval.channels": ",".join(sorted((diagnostics.get("channels") or {}).keys())),
            "retrieval.rerank.applied": bool(diagnostics.get("rerank", False)),
            "retrieval.rerank.reason": diagnostics.get("rerank_reason") or "",
            "retrieval.reason": "" if result is not None else "no_result",
        }

    def _cached_stream_response(content: str, grounding: dict, metadata: dict, model: str):
        """Replay a cached streaming answer: grounding first, then the content."""
        first_chunk = {
            "id": "chatcmpl-minics-cache",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": ""},
                    "finish_reason": None,
                }
            ],
            "grounding": grounding,
            "minics": metadata,
        }
        yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"
        delta = {"content": content} if content else {}
        final_chunk = {
            "id": "chatcmpl-minics-cache",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(final_chunk, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    def _serve_cached_rag(
        entry: dict[str, Any],
        cache: SemanticCache,
        cache_key: str,
        root_span: Any,
        started: float,
        trace_id: str,
    ):
        latency_ms = round((time.time() - started) * 1000, 3)
        cache_info = {
            "hit": True,
            "key": cache_key[:12],
            "ttl_remaining_seconds": round(cache.ttl_remaining(cache_key), 3),
        }
        if entry.get("kind") == "stream":
            grounding = copy.deepcopy(entry.get("grounding") or {})
            grounding["cached"] = True
            metadata = copy.deepcopy(entry.get("metadata") or {})
            metadata["cached"] = True
            metadata["latency_ms"] = int(latency_ms)
            metadata["cache"] = cache_info
            if trace_id:
                metadata["trace_id"] = trace_id
            model = entry.get("model") or metadata.get("model") or "minics"
            content = str(entry.get("content") or "")
            set_attributes(
                root_span,
                {
                    "cache.enabled": True,
                    "cache.hit": True,
                    "grounding.applied": bool(grounding.get("applied")),
                    "grounding.sources_count": len(grounding.get("sources") or []),
                    "grounding.context_tokens": int(grounding.get("context_tokens") or 0),
                    "http.status_code": 200,
                    "proxy.latency_ms": latency_ms,
                },
            )
            return StreamingResponse(
                _cached_stream_response(content, grounding, metadata, model),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        body = copy.deepcopy(entry.get("body") or {})
        grounding = body.setdefault("grounding", {})
        grounding["cached"] = True
        metadata = body.setdefault("minics", {})
        metadata["cached"] = True
        metadata["latency_ms"] = int(latency_ms)
        metadata["cache"] = cache_info
        if trace_id:
            metadata["trace_id"] = trace_id
        set_attributes(
            root_span,
            {
                "cache.enabled": True,
                "cache.hit": True,
                "grounding.applied": bool(grounding.get("applied")),
                "grounding.sources_count": len(grounding.get("sources") or []),
                "grounding.context_tokens": int(grounding.get("context_tokens") or 0),
                "http.status_code": 200,
                "proxy.latency_ms": latency_ms,
            },
        )
        return JSONResponse(content=body)

    def _rag_chat_completions(request: ChatCompletionRequest, rag: RagOptions):
        started = time.time()
        mode = rag.grounding
        messages = [m.model_dump(exclude_none=True) for m in request.messages]
        query = _last_user_text(messages)
        resolved_collection = rag.collection or ctx.config.vector_store.collection
        with span(
            "minics.proxy.chat_completion",
            {
                "proxy.contract": "rag",
                "proxy.endpoint": "/v1/chat/completions",
                "request.model": request.model or "",
                "request.stream": bool(request.stream),
                "grounding.mode": mode,
                "retrieval.collection": resolved_collection,
                "retrieval.top_k": int(rag.top_k),
            },
        ) as root_span:
            trace_id = current_trace_id()
            cache_key: str | None = None
            cache_key_version = ""
            if semantic_cache is not None:
                cache_key_version = ctx.index_version()
                cache_key = semantic_cache.make_key(
                    query=query,
                    collection=resolved_collection,
                    top_k=rag.top_k,
                    grounding=mode,
                    index_version=cache_key_version,
                    extra={
                        "rerank": rag.rerank,
                        "max_context": rag.max_context,
                        "document_ids": rag.document_ids,
                        "stream": bool(request.stream),
                    },
                )
                cached_entry = semantic_cache.get(
                    cache_key, index_version=cache_key_version
                )
                if cached_entry is not None:
                    return _serve_cached_rag(
                        cached_entry,
                        semantic_cache,
                        cache_key,
                        root_span,
                        started,
                        trace_id,
                    )
                set_attributes(root_span, {"cache.enabled": True, "cache.hit": False})
            # 1-2. retrieval first (never leaves the local network).
            with span(
                "minics.proxy.retrieval",
                {
                    "retrieval.top_k": int(rag.top_k),
                    "retrieval.collection": resolved_collection,
                },
            ) as retrieval_span:
                retrieval_started = time.perf_counter()
                result, candidates, context, reason = _rag_retrieve(query, rag)
                attributes = _retrieval_span_attributes(result, retrieval_started)
                attributes["retrieval.n_candidates"] = len(candidates)
                attributes["retrieval.reason"] = reason or ""
                set_attributes(retrieval_span, attributes)

            options = MinicsOptions(
                top_k=rag.top_k,
                document_ids=rag.document_ids,
                use_rag=True,
                use_graph=True,
                use_grounding=True,
            )

            # 3. numbered context blocks + grounding instructions.
            system_prompt = _rag_system_prompt(mode, context)
            forwarded = _prepend_system(messages, system_prompt)

            # 4. cloud LLM client (env-configured) — the proxy is key custodian.
            try:
                client, model = _rag_client(request)
            except Exception as exc:  # noqa: BLE001
                mark_error(root_span, str(exc), exc)
                set_attributes(
                    root_span,
                    {
                        "http.status_code": 502,
                        "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                    },
                )
                return JSONResponse(
                    status_code=502, content={"error": {"message": str(exc)}}
                )
            metadata = _metadata(result, options, model)
            if trace_id:
                metadata["trace_id"] = trace_id

            if request.stream:
                # Streaming: grounding is known before the first token.
                grounding = _context_grounding(
                    candidates, context, mode, reason, streaming=True
                )
                if semantic_cache is not None:
                    grounding["cached"] = False
                    metadata["cached"] = False
                    metadata["cache"] = {"hit": False, "key": (cache_key or "")[:12]}
                payload = _upstream_payload(request, options)
                payload["model"] = model
                parent = current_span()
                set_attributes(
                    root_span,
                    {
                        "generation.model": model,
                        "grounding.applied": bool(grounding["applied"]),
                        "grounding.sources_count": len(grounding["sources"]),
                        "grounding.context_tokens": int(grounding["context_tokens"]),
                        "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                    },
                )
                return StreamingResponse(
                    _rag_stream_response(
                        client,
                        payload,
                        forwarded,
                        grounding,
                        metadata,
                        model,
                        parent_span=parent,
                        cache=semantic_cache,
                        cache_key=cache_key,
                        cache_version=cache_key_version,
                    ),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )

            payload = _upstream_payload(request, options)
            payload["model"] = model
            with span(
                "minics.proxy.generation",
                {"generation.model": model, "generation.stream": False},
            ) as generation_span:
                generation_started = time.perf_counter()
                try:
                    response = client.chat.completions.create(
                        **payload, messages=forwarded
                    )
                except LLMError as exc:
                    set_attributes(
                        generation_span,
                        {
                            "generation.status": "error",
                            "generation.error": str(exc),
                            "generation.latency_ms": round(
                                (time.perf_counter() - generation_started) * 1000, 3
                            ),
                        },
                    )
                    mark_error(generation_span, str(exc), exc)
                    mark_error(root_span, str(exc), exc)
                    set_attributes(
                        root_span,
                        {
                            "http.status_code": 502,
                            "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                        },
                    )
                    return JSONResponse(
                        status_code=502, content={"error": {"message": str(exc)}}
                    )
                except Exception as exc:  # noqa: BLE001 - never invent an answer
                    message = f"Upstream LLM request failed: {exc}"
                    set_attributes(
                        generation_span,
                        {
                            "generation.status": "error",
                            "generation.error": message,
                            "generation.latency_ms": round(
                                (time.perf_counter() - generation_started) * 1000, 3
                            ),
                        },
                    )
                    mark_error(generation_span, message, exc)
                    mark_error(root_span, message, exc)
                    set_attributes(
                        root_span,
                        {
                            "http.status_code": 502,
                            "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                        },
                    )
                    return JSONResponse(
                        status_code=502, content={"error": {"message": message}}
                    )
                set_attributes(
                    generation_span,
                    {
                        "generation.status": "ok",
                        "generation.latency_ms": round(
                            (time.perf_counter() - generation_started) * 1000, 3
                        ),
                    },
                )

            body = response.model_dump(exclude_none=True)
            choices = body.get("choices") or []
            answer = ""
            if choices:
                answer = str(((choices[0] or {}).get("message") or {}).get("content") or "")
            grounding = _answer_grounding(answer, candidates, context, mode, reason)
            body["grounding"] = grounding
            metadata["latency_ms"] = int((time.time() - started) * 1000)
            body["minics"] = metadata
            if semantic_cache is not None and cache_key:
                grounding["cached"] = False
                metadata["cached"] = False
                metadata["cache"] = {"hit": False, "key": cache_key[:12]}
                stored = copy.deepcopy(body)
                stored_grounding = stored.get("grounding") or {}
                stored_metadata = stored.get("minics") or {}
                for key in ("cached", "cache", "latency_ms", "trace_id"):
                    stored_metadata.pop(key, None)
                stored_grounding.pop("cached", None)
                semantic_cache.set(
                    cache_key,
                    {"kind": "response", "body": stored},
                    index_version=cache_key_version,
                )
            set_attributes(
                root_span,
                {
                    "http.status_code": 200,
                    "grounding.applied": bool(grounding["applied"]),
                    "grounding.sources_count": len(grounding["sources"]),
                    "grounding.context_tokens": int(grounding["context_tokens"]),
                    "generation.model": model,
                    "proxy.latency_ms": round((time.time() - started) * 1000, 3),
                },
            )
            return JSONResponse(content=body)

    def _grounding_dict_block(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    def _rag_stream_response(
        client,
        payload: dict[str, Any],
        forwarded,
        grounding,
        metadata,
        model,
        *,
        parent_span=None,
        cache: SemanticCache | None = None,
        cache_key: str | None = None,
        cache_version: str = "",
    ):
        """SSE stream with ``grounding`` in the first (empty-delta) chunk."""
        with span(
            "minics.proxy.generation",
            {"generation.model": model, "generation.stream": True},
            parent=parent_span,
        ) as generation_span:
            generation_started = time.perf_counter()
            try:
                stream = client.chat.completions.create(
                    **payload, messages=forwarded, stream=True
                )
            except Exception as exc:  # noqa: BLE001 - best effort mid-stream error
                LOGGER.exception("rag stream failed")
                mark_error(generation_span, f"Upstream stream failed: {exc}", exc)
                error = {"error": {"message": f"Upstream stream failed: {exc}"}}
                yield f"data: {json.dumps(error)}\n\n"
                return
            first_chunk = {
                "id": "chatcmpl-minics",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
                "grounding": grounding,
                "minics": metadata,
            }
            yield f"data: {_grounding_dict_block(first_chunk)}\n\n"
            chunks = 0
            ttfb_ms: float | None = None
            answer_parts: list[str] = []
            try:
                for chunk in stream:
                    if ttfb_ms is None:
                        ttfb_ms = (time.perf_counter() - generation_started) * 1000
                    chunks += 1
                    body = chunk.model_dump(exclude_none=True)
                    for choice in body.get("choices") or []:
                        content_piece = ((choice or {}).get("delta") or {}).get("content")
                        if content_piece:
                            answer_parts.append(str(content_piece))
                    yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
                set_attributes(
                    generation_span,
                    {
                        "generation.status": "ok",
                        "generation.ttfb_ms": round(ttfb_ms or 0.0, 3),
                        "generation.chunks": chunks,
                        "generation.latency_ms": round(
                            (time.perf_counter() - generation_started) * 1000, 3
                        ),
                    },
                )
                if cache is not None and cache_key:
                    content = "".join(answer_parts)
                    stored_grounding = copy.deepcopy(grounding)
                    stored_metadata = copy.deepcopy(metadata)
                    stored_grounding.pop("cached", None)
                    for key in ("cached", "cache", "latency_ms", "trace_id"):
                        stored_metadata.pop(key, None)
                    cache.set(
                        cache_key,
                        {
                            "kind": "stream",
                            "content": content,
                            "grounding": stored_grounding,
                            "metadata": stored_metadata,
                            "model": model,
                        },
                        index_version=cache_version,
                    )
                yield "data: [DONE]\n\n"
            except Exception as exc:  # noqa: BLE001 - best effort mid-stream error
                LOGGER.exception("rag stream failed")
                mark_error(generation_span, f"Upstream stream failed: {exc}", exc)
                error = {"error": {"message": f"Upstream stream failed: {exc}"}}
                yield f"data: {json.dumps(error)}\n\n"

    def _stream_response(
        client,
        request: ChatCompletionRequest,
        forwarded,
        metadata,
        model,
        options=None,
        *,
        parent_span=None,
    ):
        """Yield SSE chunks; the first chunk carries the ``minics`` metadata."""
        with span(
            "minics.proxy.generation",
            {"generation.model": model, "generation.stream": True},
            parent=parent_span,
        ) as generation_span:
            generation_started = time.perf_counter()
            try:
                payload = _upstream_payload(
                    request, options or request.minics or MinicsOptions()
                )
                payload["model"] = model
                stream = client.chat.completions.create(
                    **payload, messages=forwarded, stream=True
                )
                first = True
                chunks = 0
                ttfb_ms: float | None = None
                for chunk in stream:
                    if ttfb_ms is None:
                        ttfb_ms = (time.perf_counter() - generation_started) * 1000
                    chunks += 1
                    body = chunk.model_dump(exclude_none=True)
                    if first:
                        body["minics"] = metadata
                        first = False
                    yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
                set_attributes(
                    generation_span,
                    {
                        "generation.status": "ok",
                        "generation.ttfb_ms": round(ttfb_ms or 0.0, 3),
                        "generation.chunks": chunks,
                        "generation.latency_ms": round(
                            (time.perf_counter() - generation_started) * 1000, 3
                        ),
                    },
                )
                yield "data: [DONE]\n\n"
            except Exception as exc:  # noqa: BLE001 - best effort mid-stream error
                LOGGER.exception("stream failed")
                mark_error(generation_span, f"Upstream stream failed: {exc}", exc)
                error = {"error": {"message": f"Upstream stream failed: {exc}"}}
                yield f"data: {json.dumps(error)}\n\n"

    return app


def run_proxy(
    *,
    host: str = "127.0.0.1",
    port: int = 8766,
    home: str | None = None,
    log_level: str = "info",
) -> None:
    """Run the proxy with uvicorn (blocking — used by ``minics proxy``)."""
    import uvicorn

    ctx = get_context(home)
    app = create_proxy_app(ctx)
    uvicorn.run(app, host=host, port=port, log_level=log_level)
