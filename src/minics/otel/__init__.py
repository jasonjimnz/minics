"""Embedded OpenTelemetry tracing — **public API** (semver from 0.8.0).

Opt-in via environment, zero OTel import when off.

MiniCS maps its existing retrieval **diagnostics** (0.6.0/0.7.0: per-channel
hit counts, ranked channel lists, rerank applied/reason, fusion counts) into a
span hierarchy::

    minics.retrieval.retrieve          (k, candidates, rrf_k, weights…)
    ├── minics.retrieval.channel.vector  (n_candidates, limit, latency_ms,
    │                                     degraded, reason)
    ├── minics.retrieval.channel.graph   (n_candidates, limit, latency_ms,
    │                                     degraded, reason)
    ├── minics.retrieval.fusion          (channels, rrf_k, weights.*, input.*,
    │                                     output_candidates, latency_ms)
    └── minics.retrieval.rerank          (applied, reason, pool, top_k,
                                           input_candidates, latency_ms)

and in the proxy::

    minics.proxy.chat_completion       (contract, grounding mode/applied/
    │                                   sources, latency_ms, trace_id)
    ├── minics.proxy.retrieval         (diagnostics mirrored from the run above)
    │   └── minics.retrieval.retrieve …
    └── minics.proxy.generation        (model, stream, latency_ms, ttfb_ms,
                                        status, error)

**Off by default.** Without ``OTEL_EXPORTER_OTLP_ENDPOINT``:

* :func:`tracing_enabled` is ``False``;
* :func:`attach_tracing` returns ``None`` **without importing** ``opentelemetry``;
* :func:`span` is a no-op context manager with microsecond overhead and still
  imports nothing from the OTel packages (guaranteed by
  ``tests/test_observability.py``).

Enabling (standard OTLP env vars)::

    export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317   # Phoenix OTLP gRPC
    export OTEL_SERVICE_NAME=minics                            # Phoenix project name
    export OTEL_EXPORTER_OTLP_HEADERS="x-tenant=lab"           # optional
    export PHOENIX_OTEL_AUTH="Bearer …"                        # optional (lab auth)

then call :func:`attach_tracing` once (the proxy calls it automatically on app
creation when the env is configured).  See ``docs/observability.md``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from typing import Any

LOGGER = logging.getLogger("minics.otel")

_STATE: dict[str, Any] = {
    "tracer": None,
    "provider": None,
    "owns_provider": False,
    "service_name": "",
    "endpoint": "",
}
_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# env settings (pure stdlib — never imports opentelemetry)
# ---------------------------------------------------------------------------
def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def otel_endpoint(env: Mapping[str, str] | None = None) -> str:
    """OTLP endpoint from env (``OTEL_EXPORTER_OTLP[_TRACES]_ENDPOINT``)."""
    values = _env(env)
    endpoint = (
        values.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or values.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        or ""
    )
    return str(endpoint).strip().rstrip("/")


def otel_service_name(env: Mapping[str, str] | None = None) -> str:
    values = _env(env)
    return str(values.get("OTEL_SERVICE_NAME") or "minics").strip() or "minics"


def otel_protocol(env: Mapping[str, str] | None = None) -> str:
    """OTLP exporter protocol: ``"grpc"`` (default) or ``"http"``."""
    values = _env(env)
    raw = (
        values.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL")
        or values.get("OTEL_EXPORTER_OTLP_PROTOCOL")
        or "grpc"
    )
    protocol = str(raw).strip().lower()
    if protocol.startswith("http"):
        return "http"
    return "grpc"


def otel_project_name(env: Mapping[str, str] | None = None) -> str:
    """Phoenix project name (``PHOENIX_PROJECT_NAME`` → service name).

    Phoenix routes ingested spans by the ``openinference.project.name``
    resource attribute; MiniCS sets it alongside the standard ``service.name``.
    """
    values = _env(env)
    project = (
        values.get("PHOENIX_PROJECT_NAME")
        or values.get("PHOENIX_PROJECT")
        or otel_service_name(values)
    )
    return str(project).strip() or "minics"


def _parse_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for chunk in (raw or "").split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key = key.strip()
        if key:
            headers[key] = value.strip()
    return headers


def otel_headers(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """OTLP exporter headers from env.

    Supports the standard ``OTEL_EXPORTER_OTLP_HEADERS`` (``k=v,k2=v2``) and
    ``OTEL_EXPORTER_OTLP_TRACES_HEADERS``, plus the lab convenience fallback
    ``PHOENIX_OTEL_AUTH`` (used verbatim as the ``authorization`` header when no
    explicit authorization header is configured).
    """
    values = _env(env)
    headers = _parse_headers(str(values.get("OTEL_EXPORTER_OTLP_HEADERS") or ""))
    headers.update(_parse_headers(str(values.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or "")))
    phoenix_auth = str(values.get("PHOENIX_OTEL_AUTH") or "").strip()
    if phoenix_auth and not any(key.lower() == "authorization" for key in headers):
        headers["authorization"] = phoenix_auth
    return headers


def tracing_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when tracing is configured by env (off by default)."""
    values = _env(env)
    disabled = str(values.get("OTEL_SDK_DISABLED") or "").strip().lower()
    if disabled in ("1", "true", "yes", "on"):
        return False
    exporter = str(values.get("OTEL_TRACES_EXPORTER") or "").strip().lower()
    if exporter == "none":
        return False
    return bool(otel_endpoint(values))


# ---------------------------------------------------------------------------
# attach / detach
# ---------------------------------------------------------------------------
def _resource(service_name: str, project_name: str | None = None):
    from opentelemetry.sdk.resources import Resource

    attributes: dict[str, str] = {
        "service.name": service_name,
        "service.version": _version(),
    }
    project = project_name or service_name
    if project:
        # Phoenix routes spans to projects via this resource attribute; other
        # OTLP backends simply ignore it.
        attributes["openinference.project.name"] = project
    return Resource.create(attributes)


def _version() -> str:
    try:
        from minics import __version__

        return __version__
    except Exception:  # pragma: no cover - defensive
        return "0"


def attach_tracing(
    *,
    service_name: str | None = None,
    endpoint: str | None = None,
    headers: Mapping[str, str] | None = None,
    exporter: Any | None = None,
    tracer_provider: Any | None = None,
    processor: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Any | None:
    """Attach the MiniCS tracer.  Returns the tracer or ``None`` when off.

    * No env endpoint and no explicit ``exporter``/``tracer_provider`` → returns
      ``None`` immediately, **without importing** ``opentelemetry``.
    * Env configured → OTLP gRPC exporter (``opentelemetry-exporter-otlp-proto-grpc``
      is optional; if missing, logs a warning and returns ``None``).
    * Tests/embedders can pass ``exporter`` (wrapped in a ``SimpleSpanProcessor``)
      or a ready-made ``tracer_provider``.
    """
    with _LOCK:
        if tracer_provider is None and exporter is None and not tracing_enabled(env):
            return None
        resolved_endpoint = endpoint or otel_endpoint(env)
        resolved_service = service_name or otel_service_name(env)
        resolved_project = otel_project_name(env) if service_name is None else (
            otel_project_name(env) if not service_name else service_name
        )
        resolved_protocol = otel_protocol(env) if exporter is None else "custom"
        merged_headers = otel_headers(env)
        if headers:
            merged_headers.update({str(k): str(v) for k, v in headers.items()})
        signature = (
            resolved_protocol,
            resolved_service,
            resolved_project,
            resolved_endpoint,
            tuple(sorted(merged_headers.items())),
            tracer_provider is None,
        )
        if (
            tracer_provider is None
            and exporter is None
            and _STATE.get("tracer") is not None
            and _STATE.get("signature") == signature
        ):
            return _STATE["tracer"]
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        except ImportError:
            LOGGER.warning(
                "OTel tracing requested but opentelemetry-sdk is not installed; tracing disabled."
            )
            return None

        owns_provider = False
        explicit_exporter = exporter is not None
        if tracer_provider is not None:
            provider = tracer_provider
        else:
            provider = TracerProvider(resource=_resource(resolved_service, resolved_project))
            if exporter is None:
                timeout_ms = 10000.0
                try:
                    timeout_ms = float(
                        _env(env).get("OTEL_EXPORTER_OTLP_TIMEOUT") or timeout_ms
                    )
                except ValueError:
                    pass
                timeout = max(1.0, timeout_ms / 1000.0)
                if resolved_protocol == "http":
                    try:
                        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                            OTLPSpanExporter,
                        )
                    except ImportError:
                        LOGGER.warning(
                            "OTel HTTP tracing requested but "
                            "opentelemetry-exporter-otlp-proto-http is not installed; "
                            "tracing disabled."
                        )
                        provider.shutdown()
                        return None
                    http_endpoint = resolved_endpoint or "http://localhost:4318"
                    if not http_endpoint.rstrip("/").endswith("/v1/traces"):
                        http_endpoint = http_endpoint.rstrip("/") + "/v1/traces"
                    exporter = OTLPSpanExporter(
                        endpoint=http_endpoint,
                        headers=merged_headers or None,
                        timeout=timeout,
                    )
                else:
                    try:
                        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                            OTLPSpanExporter,
                        )
                    except ImportError:
                        LOGGER.warning(
                            "OTel tracing requested but the OTLP gRPC exporter is not "
                            "installed; tracing disabled."
                        )
                        provider.shutdown()
                        return None
                    exporter = OTLPSpanExporter(
                        endpoint=resolved_endpoint or None,
                        headers=merged_headers or None,
                        timeout=timeout,
                    )
            # Env-driven OTLP batches (keeps export off the request path);
            # tests passing an explicit exporter default to synchronous export.
            use_batch = processor == "batch" or (
                processor is None and not explicit_exporter
            )
            if use_batch:
                provider.add_span_processor(BatchSpanProcessor(exporter))
            else:
                provider.add_span_processor(SimpleSpanProcessor(exporter))
            owns_provider = True
            try:
                from opentelemetry import trace as _trace

                _trace.set_tracer_provider(provider)
            except Exception:  # noqa: BLE001 - another provider already registered
                pass

        tracer = provider.get_tracer("minics", _version())
        previous = _STATE.get("provider")
        if _STATE.get("owns_provider") and previous is not None and previous is not provider:
            try:
                previous.shutdown()
            except Exception:  # noqa: BLE001
                pass
        _STATE.update(
            {
                "tracer": tracer,
                "provider": provider,
                "owns_provider": owns_provider,
                "service_name": resolved_service,
                "project_name": resolved_project,
                "endpoint": resolved_endpoint,
                "signature": signature,
            }
        )
        return tracer


def detach_tracing() -> None:
    """Stop emitting MiniCS spans and shut down the provider we own."""
    with _LOCK:
        provider = _STATE.get("provider")
        owns = bool(_STATE.get("owns_provider"))
        _STATE.update(
            {
                "tracer": None,
                "provider": None,
                "owns_provider": False,
                "service_name": "",
                "project_name": "",
                "endpoint": "",
                "signature": None,
            }
        )
    if provider is not None and owns:
        try:
            provider.shutdown()
        except Exception:  # noqa: BLE001 - best effort
            pass


def force_flush(timeout_millis: int = 5000) -> bool:
    """Flush pending spans (no-op when tracing is off)."""
    provider = _STATE.get("provider")
    if provider is None:
        return True
    try:
        return bool(provider.force_flush(timeout_millis))
    except Exception:  # noqa: BLE001
        return False


def is_active() -> bool:
    return _STATE.get("tracer") is not None


# ---------------------------------------------------------------------------
# span helpers (no-op without imports when tracing is off)
# ---------------------------------------------------------------------------
_PRIMITIVES = (bool, int, float, str)


def _clean_attr(value: Any) -> Any:
    if isinstance(value, _PRIMITIVES):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        items = list(value)
        if all(isinstance(item, _PRIMITIVES) for item in items):
            return items
        return json.dumps(items, ensure_ascii=False, default=str)
    if isinstance(value, Mapping) or isinstance(value, (list, tuple, set)):
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    return str(value)


@contextmanager
def span(
    name: str,
    attributes: Mapping[str, Any] | None = None,
    *,
    parent: Any | None = None,
    **attrs: Any,
):
    """Context manager creating a child span (no-op yielding ``None`` when off).

    ``parent`` allows attaching a span to an explicit parent span when the
    context variable was lost (e.g. streaming responses generated later).
    """
    tracer = _STATE.get("tracer")
    if tracer is None:
        yield None
        return
    merged: dict[str, Any] = {}
    if attributes:
        merged.update(attributes)
    merged.update(attrs)
    clean = {key: _clean_attr(value) for key, value in merged.items() if value is not None}
    options: dict[str, Any] = {
        "attributes": clean,
        "record_exception": True,
        "set_status_on_exception": True,
    }
    if parent is not None:
        try:
            from opentelemetry import trace as _trace

            options["context"] = _trace.set_span_in_context(parent)
        except Exception:  # noqa: BLE001 - degrade to current context
            pass
    with tracer.start_as_current_span(name, **options) as current:
        yield current


def set_attributes(span_obj: Any, attributes: Mapping[str, Any]) -> None:
    """Set attributes on a span object (no-op when ``span_obj`` is ``None``)."""
    if span_obj is None:
        return
    for key, value in attributes.items():
        if value is None:
            continue
        try:
            span_obj.set_attribute(key, _clean_attr(value))
        except Exception:  # noqa: BLE001 - never break the pipeline on telemetry
            pass


def current_span() -> Any | None:
    """Return the active OTel span object (``None`` when tracing is off)."""
    if _STATE.get("tracer") is None:
        return None
    try:
        from opentelemetry import trace as _trace

        current = _trace.get_current_span()
        if current is None:
            return None
        context = current.get_span_context()
        return current if getattr(context, "is_valid", False) else None
    except Exception:  # noqa: BLE001
        return None


def current_trace_id() -> str:
    """Hex trace id of the active trace, or ``""`` when tracing is off."""
    current = current_span()
    if current is None:
        return ""
    try:
        return format(current.get_span_context().trace_id, "032x")
    except Exception:  # noqa: BLE001
        return ""


def mark_error(span_obj: Any, message: str, exception: BaseException | None = None) -> None:
    """Mark a span as failed (status ERROR + error attributes)."""
    if span_obj is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        span_obj.set_status(Status(StatusCode.ERROR, message))
        span_obj.set_attribute("error", True)
        span_obj.set_attribute("error.message", str(message))
        if exception is not None:
            span_obj.record_exception(exception)
    except Exception:  # noqa: BLE001 - telemetry must never break requests
        pass


__all__ = [
    "attach_tracing",
    "current_span",
    "current_trace_id",
    "detach_tracing",
    "force_flush",
    "is_active",
    "mark_error",
    "otel_endpoint",
    "otel_headers",
    "otel_project_name",
    "otel_protocol",
    "otel_service_name",
    "set_attributes",
    "span",
    "tracing_enabled",
]
