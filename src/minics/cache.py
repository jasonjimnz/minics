"""Semantic response cache — **public API** (semver from 0.8.0), stdlib only.

Library- and proxy-usable.

The cache key is a SHA-256 over the canonical tuple::

    (normalized_query, collection, top_k, grounding, index_version, extra)

``index_version`` comes from an index-version provider (e.g.
:meth:`minics.services.context.AppContext.index_version`); every index mutation
bumps it, so entries produced under an older index are **never served** again.
TTL is configurable (seconds, ``time.monotonic`` based) and entries are kept in
an LRU bounded map (``max_entries``).

The proxy uses it for the ``rag`` grounding contract: a hit returns the cached
response with the original grounding metadata marked ``cached: true`` (and for
streaming replays the grounding in the first SSE chunk).

    from minics.cache import SemanticCache

    cache = SemanticCache(ttl_seconds=300, index_version=lambda: ctx.index_version())
    key = cache.make_key(query="…", collection="minics", top_k=12, grounding="strict")
    cache.set(key, {"hello": "world"})
    cache.get(key)   # -> {"hello": "world"} (or None when expired / index changed)
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any


def normalize_query(query: str) -> str:
    """Lowercase + collapse whitespace so trivially equal queries share a key."""
    return " ".join(str(query or "").strip().lower().split())


class SemanticCache:
    """Thread-safe TTL + LRU cache keyed by the semantic request signature."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 300.0,
        max_entries: int = 256,
        clock: Callable[[], float] | None = None,
        index_version: str | Callable[[], str] | None = None,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._clock = clock or time.monotonic
        self._index_version: str | Callable[[], str] = (
            index_version if index_version is not None else "0"
        )
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.RLock()
        self._stats: dict[str, int] = {
            "hits": 0,
            "misses": 0,
            "stores": 0,
            "evictions": 0,
            "expired": 0,
            "invalidated": 0,
        }

    # -- index version ---------------------------------------------------
    def current_index_version(self) -> str:
        provider = self._index_version
        value = provider() if callable(provider) else provider
        return str(value)

    def set_index_version(self, provider: str | Callable[[], str]) -> None:
        with self._lock:
            self._index_version = provider

    # -- keys ------------------------------------------------------------
    def make_key(
        self,
        *,
        query: str,
        collection: str | None = None,
        top_k: int | None = None,
        grounding: str = "strict",
        index_version: str | None = None,
        extra: Any = None,
    ) -> str:
        """Deterministic cache key: sha256(query + collection + top_k + grounding + index)."""
        version = (
            self.current_index_version() if index_version is None else str(index_version)
        )
        payload = [
            normalize_query(query),
            None if collection is None else str(collection),
            None if top_k is None else int(top_k),
            str(grounding),
            version,
            extra,
        ]
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # -- cache operations ------------------------------------------------
    def get(self, key: str, *, index_version: str | None = None) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._stats["misses"] += 1
                return None
            expected = (
                self.current_index_version()
                if index_version is None
                else str(index_version)
            )
            if entry["index_version"] != expected:
                self._entries.pop(key, None)
                self._stats["invalidated"] += 1
                self._stats["misses"] += 1
                return None
            if self._clock() >= entry["expires_at"]:
                self._entries.pop(key, None)
                self._stats["expired"] += 1
                self._stats["misses"] += 1
                return None
            self._entries.move_to_end(key)
            self._stats["hits"] += 1
            return entry["value"]

    def set(self, key: str, value: Any, *, index_version: str | None = None) -> None:
        with self._lock:
            if self.ttl_seconds <= 0:
                return
            now = self._clock()
            version = (
                self.current_index_version()
                if index_version is None
                else str(index_version)
            )
            self._entries[key] = {
                "value": value,
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
                "index_version": version,
            }
            self._entries.move_to_end(key)
            self._stats["stores"] += 1
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
                self._stats["evictions"] += 1

    def ttl_remaining(self, key: str) -> float:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return 0.0
            return max(0.0, float(entry["expires_at"] - self._clock()))

    def invalidate_version(self, index_version: str | None = None) -> int:
        """Drop every entry whose stored index version is not ``index_version``."""
        with self._lock:
            target = (
                self.current_index_version()
                if index_version is None
                else str(index_version)
            )
            stale = [
                key
                for key, entry in self._entries.items()
                if entry["index_version"] != target
            ]
            for key in stale:
                self._entries.pop(key, None)
            self._stats["invalidated"] += len(stale)
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            payload: dict[str, Any] = dict(self._stats)
            payload.update(
                {
                    "entries": len(self._entries),
                    "ttl_seconds": self.ttl_seconds,
                    "max_entries": self.max_entries,
                    "index_version": self.current_index_version(),
                }
            )
            return payload


__all__ = ["SemanticCache", "normalize_query"]
