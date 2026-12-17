"""OpenAI-compatible grounding proxy — **public API** (semver from 0.8.0).

The proxy exposes ``/v1/chat/completions`` (plus ``/v1/models`` and
``/health``) backed by MiniCS hybrid retrieval: incoming requests are answered
from the knowledge base (``rag`` grounding contract, or the legacy ``minics``
options block), the retrieved context is injected into the prompt and the
response carries grounding metadata and parsed sources.

Public surface (exports below, frozen by the compatibility suite):

* :func:`create_proxy_app` — build the FastAPI ASGI app;
* :func:`run_proxy` — blocking uvicorn launcher (``minics proxy``);
* request/response schemas: :class:`ChatCompletionRequest`, :class:`ChatMessage`,
  :class:`MinicsOptions`, :class:`RagOptions`, :class:`ModelObject`,
  :class:`ModelListResponse`.

Everything else under ``minics.proxy.*`` (``app``, ``schemas``, ``grounding``)
is importable for advanced use but is not part of the declared public contract
beyond what is re-exported here.
"""

from __future__ import annotations

from minics.proxy.app import create_proxy_app, run_proxy
from minics.proxy.schemas import (
    ChatCompletionRequest,
    ChatMessage,
    MinicsOptions,
    ModelListResponse,
    ModelObject,
    RagOptions,
)

__all__ = [
    "ChatCompletionRequest",
    "ChatMessage",
    "MinicsOptions",
    "ModelListResponse",
    "ModelObject",
    "RagOptions",
    "create_proxy_app",
    "run_proxy",
]
