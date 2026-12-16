"""OpenAI-compatible LLM client configured from environment variables.

Shared by the contextual chunker (F3) and the grounding proxy (F5):

    LLM_BASE_URL        OpenAI-compatible base URL (required to enable)
    LLM_API_KEY         API key (secrets by env — never hardcoded)
    LLM_MODEL           chat model name
    LLM_TIMEOUT         request timeout in seconds (default 120)
    LLM_ACCOUNT_ID      convenience header ``X-Account-Id`` (e.g. Qdiv0)
    LLM_EXTRA_HEADERS   JSON object of extra HTTP headers (``{"X-Foo": "bar"}``)

Only the standard ``openai`` SDK is used — no provider-specific code.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from minics.llm.client import PLACEHOLDER_KEY, LLMError


@dataclass
class EnvLLMSettings:
    """Resolved cloud LLM endpoint configuration."""

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = 120.0
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def to_dict(self) -> dict[str, object]:
        """Safe view (secrets masked) for health endpoints/logs."""
        return {
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "extra_headers": sorted(self.extra_headers),
            "configured": self.configured,
        }


def env_llm_settings(env: Mapping[str, str] | None = None) -> EnvLLMSettings:
    """Read the cloud LLM settings from ``os.environ`` (or ``env``)."""
    values = os.environ if env is None else env
    extra_headers: dict[str, str] = {}
    raw_headers = (values.get("LLM_EXTRA_HEADERS") or "").strip()
    if raw_headers:
        try:
            parsed = json.loads(raw_headers)
        except ValueError as exc:
            raise LLMError(f"LLM_EXTRA_HEADERS is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise LLMError("LLM_EXTRA_HEADERS must be a JSON object of header → value.")
        extra_headers.update({str(k): str(v) for k, v in parsed.items()})
    account_id = (values.get("LLM_ACCOUNT_ID") or "").strip()
    if account_id:
        extra_headers["X-Account-Id"] = account_id
    try:
        timeout = float(values.get("LLM_TIMEOUT") or 120.0)
    except ValueError:
        timeout = 120.0
    return EnvLLMSettings(
        base_url=(values.get("LLM_BASE_URL") or "").strip().rstrip("/"),
        api_key=(values.get("LLM_API_KEY") or "").strip(),
        model=(values.get("LLM_MODEL") or "").strip(),
        timeout=timeout,
        extra_headers=extra_headers,
    )


def has_env_llm(env: Mapping[str, str] | None = None) -> bool:
    return env_llm_settings(env).configured


def build_env_llm_client(
    env: Mapping[str, str] | None = None, *, timeout: float | None = None
):
    """Build an ``openai.OpenAI`` client from the environment variables."""
    settings = env_llm_settings(env)
    if not settings.base_url:
        raise LLMError(
            "No cloud LLM configured: set LLM_BASE_URL (and LLM_API_KEY / LLM_MODEL)."
        )
    from openai import OpenAI

    return OpenAI(
        base_url=settings.base_url,
        api_key=settings.api_key or PLACEHOLDER_KEY,
        timeout=timeout or settings.timeout,
        default_headers=settings.extra_headers or None,
    )


def complete_with_env_llm(
    prompt: str,
    *,
    system: str | None = None,
    client=None,
    model: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Single-turn completion through the env-configured LLM (or ``client``)."""
    settings = env_llm_settings(env)
    client = client or build_env_llm_client(env)
    resolved_model = model or settings.model
    if not resolved_model:
        raise LLMError("No chat model configured: set LLM_MODEL.")
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    kwargs: dict[str, object] = {"model": resolved_model, "messages": messages}
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if temperature is not None:
        kwargs["temperature"] = temperature
    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001 - surfaced as LLMError
        raise LLMError(f"Cloud LLM request failed: {exc}") from exc
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise LLMError("Cloud LLM returned no choices.")
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None) if message is not None else None
    if content is None and isinstance(choices[0], dict):  # pragma: no cover - dict responses
        content = (choices[0].get("message") or {}).get("content")
    return str(content or "").strip()
