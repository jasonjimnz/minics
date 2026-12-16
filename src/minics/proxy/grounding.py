"""Grounding prompt construction and citation parsing for the proxy.

The proxy feeds the cloud LLM **numbered context blocks** built from the full
unit text (precept/chunk expanded to its parent section when available) plus
the action metadata (document, unit, route, vigencia, score, channels).  The LLM
answers citing ``[n]``; :func:`parse_citations` maps those markers back to
``grounding.sources[]``.  If the model cites nothing, ``applied`` is ``False``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from minics.rag.chunking import estimate_tokens

#: Exact sentence the strict prompt asks for when there is no support.
HONESTY_PHRASE = "no hay información en el sistema"

_CITATION_RE = re.compile(r"\[(\d+)\]")


def source_from_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """Public source entry (snippet + metadata) for ``grounding.sources[]``."""
    return {
        "id": str(candidate.get("id") or ""),
        "title": str(candidate.get("title") or ""),
        "unit": str(candidate.get("unit") or ""),
        "score": round(float(candidate.get("score") or 0.0), 4),
        "snippet": str(candidate.get("snippet") or "")[:280],
        "channels": list(candidate.get("channels") or []),
    }


def candidate_from_chunk(chunk: Any) -> dict[str, Any]:
    """Convert a :class:`~minics.rag.retriever.RetrievedChunk` into a candidate."""
    score = float(getattr(chunk, "rerank_score", 0.0) or 0.0) or float(
        getattr(chunk, "fused_score", 0.0) or 0.0
    )
    unit = str(getattr(chunk, "unit", "") or "")
    heading = str(getattr(chunk, "heading", "") or "")
    return {
        "id": str(getattr(chunk, "chunk_id", "") or ""),
        "document_id": getattr(chunk, "document_id", None),
        "title": str(getattr(chunk, "document_title", "") or ""),
        "unit": unit or heading,
        "route": str(getattr(chunk, "route", "") or heading),
        "vigencia": str(getattr(chunk, "vigencia", "") or "no especificado"),
        "score": score,
        "snippet": str(getattr(chunk, "text", "") or "")[:280],
        "full_text": str(
            getattr(chunk, "expanded_text", "") or getattr(chunk, "text", "") or ""
        ),
        "channels": list(getattr(chunk, "sources", []) or []),
    }


def build_context_blocks(
    chunks: Sequence[Any], *, max_context_tokens: int = 24000
) -> tuple[str, list[dict[str, Any]]]:
    """Render numbered context blocks within a token budget.

    Returns ``(context_text, candidates)`` where ``candidates[n - 1]`` is the
    block labelled ``[n]``.  Each block carries the full unit text plus the
    action metadata the LLM needs (document, unit, route, vigencia, score,
    channels).
    """
    budget_chars = max(200, int(max_context_tokens) * 4)
    blocks: list[str] = []
    candidates: list[dict[str, Any]] = []
    used = 0
    for chunk in chunks:
        candidate = candidate_from_chunk(chunk)
        channels = ", ".join(candidate["channels"]) or "ninguno"
        block = (
            f"[{len(blocks) + 1}] Documento: {candidate['title']} | "
            f"unidad: {candidate['unit']} | ruta: {candidate['route']} | "
            f"vigencia: {candidate['vigencia']} | "
            f"score: {candidate['score']:.4f} | canales: {channels}\n"
            f"{candidate['full_text'].strip()}"
        )
        if used + len(block) > budget_chars:
            if not blocks:
                blocks.append(block[:budget_chars])
                candidates.append(candidate)
            break
        blocks.append(block)
        candidates.append(candidate)
        used += len(block)
    return "\n\n".join(blocks), candidates


def strict_system_prompt(context: str) -> str:
    """Strict grounding instructions (answer only from the retrieved context)."""
    return (
        "Eres un asistente con grounding estricto. Responde SOLO con el contexto "
        "recuperado del sistema que aparece abajo.\n"
        "- Cita cada afirmación del contexto con su número entre corchetes: [1], [2], ...\n"
        f'- Si el contexto no contiene soporte suficiente para responder, responde '
        f'exactamente "{HONESTY_PHRASE}" y enumera los candidatos recuperados '
        "(título y unidad) sin inventar datos ni fuentes.\n"
        "- No inventes fuentes, citas ni datos que no estén en el contexto.\n\n"
        f"Contexto:\n{context}"
    )


def hybrid_system_prompt(context: str) -> str:
    """Hybrid grounding: context + parametric knowledge, sources separated."""
    return (
        "Eres un asistente que puede usar el contexto recuperado del sistema y, "
        "si hace falta, su conocimiento general.\n"
        "- Todo lo que provenga del contexto debe citarse con su número entre "
        "corchetes: [1], [2], ...\n"
        "- Separa claramente lo que está en el contexto de lo que no; nunca "
        "atribuyas al contexto información que no contiene.\n"
        f'- Si el contexto no contiene soporte suficiente, dilo ("{HONESTY_PHRASE}") '
        "y, si respondes con conocimiento general, indícalo sin citar fuentes del "
        "sistema.\n\n"
        f"Contexto:\n{context}"
    )


def parse_citations(answer: str, sources: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map ``[n]`` markers in ``answer`` to source dicts (order of first use)."""
    cited: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _CITATION_RE.finditer(answer or ""):
        position = int(match.group(1)) - 1
        if position < 0 or position >= len(sources):
            continue
        source = sources[position]
        identifier = str(source.get("id") or position)
        if identifier in seen:
            continue
        seen.add(identifier)
        cited.append(source)
    return cited


def context_tokens(context: str) -> int:
    return estimate_tokens(context) if context else 0
