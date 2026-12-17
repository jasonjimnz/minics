"""Retrieval stack — **public API** (semver from 0.8.0; frozen by compat tests).

Everything listed in ``__all__`` below is the declared public retrieval contract:
hybrid retrieval (`HybridRetriever`, `RetrievalResult`, `RetrievedChunk`,
`build_grounding_block`), RRF fusion (`fuse_hit_lists`,
`reciprocal_rank_fusion`, `normalise`), chunking (`Chunk`, `Hierarchy`,
`split_markdown`, `split_hierarchical`, `split_text`, `estimate_tokens`,
`precept_label`) and the vector stores (`VectorStore`, `VectorStoreError`,
`DEFAULT_COLLECTION`).

Submodules under ``minics.rag.*`` (``chunking``, ``fusion``, ``retriever``,
``vectorstore``, ``contextual``, ``indexer``, ``stores``, ``graph``,
``entities``) are importable for advanced use; additions to them are
backward-compatible.  Internal re-exports not listed here are not part of the
public contract.
"""

from __future__ import annotations

from minics.rag.chunking import (
    Chunk,
    Hierarchy,
    estimate_tokens,
    precept_label,
    split_hierarchical,
    split_markdown,
    split_text,
)
from minics.rag.fusion import fuse_hit_lists, normalise, reciprocal_rank_fusion
from minics.rag.retriever import (
    HybridRetriever,
    RetrievalResult,
    RetrievedChunk,
    build_grounding_block,
)
from minics.rag.vectorstore import DEFAULT_COLLECTION, VectorStore, VectorStoreError

__all__ = [
    "DEFAULT_COLLECTION",
    "Chunk",
    "Hierarchy",
    "HybridRetriever",
    "RetrievalResult",
    "RetrievedChunk",
    "VectorStore",
    "VectorStoreError",
    "build_grounding_block",
    "estimate_tokens",
    "fuse_hit_lists",
    "normalise",
    "precept_label",
    "reciprocal_rank_fusion",
    "split_hierarchical",
    "split_markdown",
    "split_text",
]
