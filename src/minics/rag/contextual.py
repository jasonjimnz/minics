"""Contextual chunking (Anthropic Contextual Retrieval style).

Each retrieval unit gets a short **identity phrase** prepended before embedding::

    Ley 58/2003 — Ley 58/2003 › Título II. La deuda tributaria — art. 68
    La deuda tributaria prescribe a los cuatro años desde la declaración.

The identity situates an otherwise context-elided precept inside its document,
section and unit ("LGT 58/2003 — T.I/II/3 — art. 68 — prescripción").  The
identity is produced by an OpenAI-compatible LLM (see
:mod:`minics.llm.env_client`) or, when no LLM is available/fails, by a
deterministic fallback built from the unit metadata.

``contextualize_units(doc, llm)`` is pure (no storage side effects); the
incremental, batched re-embedding lives in
:meth:`minics.rag.indexer.DocumentIndexer.contextualize_document`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

IDENTITY_PROMPT = """<documento>{document}</documento>
<ruta>{route}</ruta>
<unidad>{unit}</unidad>
<texto>{text}</texto>

Escribe SOLO una frase breve de identidad (máximo 25 palabras) que sitúe esta
unidad dentro del documento: menciona el documento, la ruta/sección y la unidad
(artículo/precepto) y el tema. No añadas explicaciones ni comillas."""


@dataclass
class ContextualizedUnit:
    """One unit plus its identity phrase and contextualized text."""

    chunk_id: str
    identity: str
    contextual_text: str
    unit: str = ""
    source_text: str = ""
    used_llm: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "identity": self.identity,
            "contextual_text": self.contextual_text,
            "unit": self.unit,
            "used_llm": self.used_llm,
        }


def _field(source: Any, name: str, default: str = "") -> str:
    if isinstance(source, Mapping):
        value = source.get(name, default)
    else:
        value = getattr(source, name, default)
    return "" if value is None else str(value)


def _unit_route(unit: Any, default_route: str) -> str:
    route = _field(unit, "route") or _field(unit, "heading")
    return route or default_route


def fallback_identity(
    document_title: str,
    route: str,
    unit: str,
    text: str,
    *,
    max_words: int = 25,
) -> str:
    """Deterministic identity phrase when no LLM answer is available."""
    parts: list[str] = []
    title = (document_title or "").strip()
    if title:
        parts.append(title)
    route_clean = (route or "").strip()
    if route_clean and route_clean != title:
        parts.append(route_clean)
    if unit:
        parts.append(unit)
    words = (text or "").split()
    if words:
        parts.append(" ".join(words[:8]))
    phrase = " — ".join(part for part in parts if part)
    joined_words = phrase.split()
    return " ".join(joined_words[:max_words]) if joined_words else "unidad"


def _ask_llm(llm: Any, prompt: str) -> str | None:
    """Call a callable/``complete`` LLM; return ``None`` on any failure."""
    if llm is None:
        return None
    try:
        if callable(llm):
            answer = llm(prompt)
        elif hasattr(llm, "complete"):
            answer = llm.complete(prompt)
        elif hasattr(llm, "chat"):  # raw OpenAI client
            from minics.llm.client import LLMError  # noqa: F401 - type clarity

            response = llm.chat.completions.create(
                model=getattr(llm, "model", None) or "gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
            )
            answer = response.choices[0].message.content
        else:
            return None
    except Exception:  # noqa: BLE001 - contextualization degrades gracefully
        return None
    text = str(answer or "").strip().strip('"').strip()
    return text or None


def contextualize_units(
    doc: Any,
    units: Sequence[Any],
    llm: Any = None,
    *,
    max_chars: int = 6000,
) -> list[ContextualizedUnit]:
    """Prepend an identity phrase to each unit's text.

    Args:
        doc: Document mapping/object with ``title`` (and optional ``route`` /
            ``markdown`` context passed to the LLM).
        units: Sequence of :class:`~minics.rag.chunking.Chunk` or mappings with
            ``chunk_id``/``id``, ``text``, ``unit`` and ``heading``/``route``.
        llm: Callable ``llm(prompt) -> str``, object with ``complete(prompt)``,
            a raw OpenAI client, or ``None`` (deterministic fallback).
    """
    document_title = _field(doc, "title")
    default_route = _field(doc, "route")
    doc_context = (_field(doc, "markdown") or _field(doc, "text") or "")[:max_chars]
    results: list[ContextualizedUnit] = []
    for position, unit in enumerate(units):
        text = _field(unit, "text")
        unit_label = _field(unit, "unit")
        route = _unit_route(unit, default_route)
        chunk_id = _field(unit, "chunk_id") or _field(unit, "id") or f"unit-{position}"
        prompt = IDENTITY_PROMPT.format(
            document=document_title,
            route=route or document_title,
            unit=unit_label or "unidad",
            text=(doc_context + "\n---\n" if doc_context else "") + text[:2000],
        )
        identity = _ask_llm(llm, prompt)
        used_llm = identity is not None
        if not identity:
            identity = fallback_identity(document_title, route, unit_label, text)
        contextual_text = f"{identity}\n{text}".strip() if text else identity
        results.append(
            ContextualizedUnit(
                chunk_id=chunk_id,
                identity=identity,
                contextual_text=contextual_text,
                unit=unit_label,
                source_text=text,
                used_llm=used_llm,
            )
        )
    return results


def create_env_contextualizer(env: Mapping[str, str] | None = None) -> Callable[[str], str]:
    """Return a callable LLM backed by the env-configured cloud endpoint."""
    from minics.llm.env_client import complete_with_env_llm

    def _complete(prompt: str) -> str:
        return complete_with_env_llm(prompt, env=env, max_tokens=120, temperature=0.0)

    return _complete
