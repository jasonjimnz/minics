"""Shared helpers for vector store backends."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any


def sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Reduce metadata values to scalars (Chroma-compatible)."""
    clean: dict[str, Any] = {}
    for key, value in (metadata or {}).items():
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            clean[key] = value
        elif isinstance(value, (list, tuple, set)):
            clean[key] = ", ".join(str(v) for v in value)
        else:
            clean[key] = str(value)
    return clean


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def json_loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):  # pragma: no cover - corrupt payload
        return default


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity with safe handling of zero vectors/length mismatch."""
    size = min(len(left), len(right))
    if size == 0:
        return 0.0
    dot = sum(left[i] * right[i] for i in range(size))
    norm_left = math.sqrt(sum(left[i] * left[i] for i in range(size)))
    norm_right = math.sqrt(sum(right[i] * right[i] for i in range(size)))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


def metadata_matches(metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
    """Evaluate a Chroma-style ``where`` filter against a metadata dict."""
    if not where:
        return True
    for key, condition in where.items():
        value = metadata.get(key)
        if isinstance(condition, dict):
            for operator, expected in condition.items():
                if operator == "$in":
                    if value not in list(expected):
                        return False
                elif operator == "$nin":
                    if value in list(expected):
                        return False
                elif operator == "$ne":
                    if value == expected:
                        return False
                elif operator == "$eq":
                    if value != expected:
                        return False
                else:  # pragma: no cover - unsupported operator
                    return False
        elif value != condition:
            return False
    return True


def build_hit(
    identifier: str,
    document: str,
    metadata: dict[str, Any],
    *,
    similarity: float,
) -> dict[str, Any]:
    """Build a hit dict from a cosine similarity (higher is better)."""
    distance = 1.0 - float(similarity)
    return {
        "id": identifier,
        "document": document,
        "metadata": metadata or {},
        "distance": distance,
        "score": max(0.0, 1.0 - distance),
    }
