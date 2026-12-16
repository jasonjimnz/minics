# Changelog

All notable changes to `minichat-studio` (MiniCS) are documented here.
The project follows [Semantic Versioning](https://semver.org/): the public
API only grows within a minor series (additions are backward-compatible).

## [0.6.0] — 2026-12-16

Retrieval fusion contract + rerank diagnostics (backward-compatible additions).

### Added
- `HybridRetriever.retrieve(..., rerank_pool: int | None = None)`: override the
  configured reranker candidate pool (`retrieval.rerank.pool`) for a single query.
- Retrieval diagnostics now include ordered per-channel id lists:
  - `diagnostics["channels"] = {channel: [chunk_id, ...]}` (ranked, best-first)
  - `diagnostics["vector_ids"]` / `diagnostics["graph_ids"]`
  alongside the existing hit counts (`vector_hits`, `graph_hits`, `fused`).
- `diagnostics["rerank_reason"]`: why reranking was not applied
  (`"disabled"`, `"no_candidates"`, `"empty_response"`, `"invalid_pool"`, or the
  endpoint error message). Rerank failure keeps the fused ordering and
  `diagnostics["rerank"] == False`.

### Changed
- `fuse_hit_lists` is documented as the stable public fusion contract
  (weighted RRF, `k`, per-channel `weights`, id `key`); behaviour is unchanged.
  It is importable from `minics.rag` and `minics.rag.fusion`.
- Internal `HybridRetriever._rerank` now returns `(hits, applied, reason)`.

### Tests
- Degradation test asserting fused ordering is preserved and the reason is
  reported when the rerank endpoint is unreachable.
- Per-query `rerank_pool` override and per-channel ranked diagnostics tests.

## [0.5.1]
- Proxy API documentation for the docs site; release 0.5.1.

## [0.5.0]
- Pi-safe skills, optional rerank pipeline, OpenAI RAG proxy server.

## [0.4.0]
- `minics scan` bulk importer + bundled agent skillset installer.
