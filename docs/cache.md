# Semantic cache (`minics.cache`)

MiniCS includes a **stdlib-only semantic response cache** used by the grounding
proxy and usable directly from the library. It stores complete grounded
responses keyed by the request signature **plus the index version**, so any
index change invalidates old entries automatically.

```python
from minics.cache import SemanticCache
```

---

## 1. Library usage

```python
from minics.cache import SemanticCache
from minics.services.context import get_context

ctx = get_context()
cache = SemanticCache(
    ttl_seconds=300,                    # entry time-to-live (monotonic clock)
    max_entries=256,                    # LRU bound
    index_version=ctx.index_version,    # callable (or a fixed string)
)

key = cache.make_key(
    query="prescripción de la deuda tributaria",
    collection="minics",
    top_k=12,
    grounding="strict",
    extra={"stream": False},            # optional extra key material
)
cached = cache.get(key)                 # None on miss/expired/index change
if cached is None:
    value = {"answer": "…"}             # compute the response
    cache.set(key, value)
```

### Cache key

The key is the **SHA-256** of the canonical tuple:

```
(normalized_query, collection, top_k, grounding, index_version, extra)
```

- `query` is lowercased and whitespace-collapsed (`normalize_query`).
- `grounding` is the mode (`strict` / `hybrid`; the proxy also folds
  `rerank`, `max_context`, `document_ids` and `stream` into `extra`).
- `index_version` comes from `AppContext.index_version()` (persisted in the
  store's `app_state`), a monotonic counter bumped on **every index mutation**:
  `index_document`, `remove_document`, `contextualize_document` (when units
  changed), `incremental_index` (when anything changed), graph indexing and
  document deletion. Entries written under an older version are never served:
  `get()` verifies the version and drops stale entries (`invalidated` stat).

### Behaviour

| Method | Purpose |
| --- | --- |
| `make_key(query=…, collection=…, top_k=…, grounding=…, index_version=None, extra=None)` | Deterministic SHA-256 key. |
| `get(key, index_version=None)` | Returns the cached value, or `None` on miss / expiry / index-version mismatch (stale entries are evicted). |
| `set(key, value, index_version=None)` | Stores with `expires_at = now + ttl_seconds` (no-op when `ttl_seconds <= 0`); evicts LRU entries beyond `max_entries`. |
| `invalidate_version(index_version=None)` | Drops all entries whose index version differs (returns the number removed). |
| `ttl_remaining(key)` | Seconds until expiry (0 when absent/expired). |
| `clear()` | Drop every entry. |
| `stats()` | `hits`, `misses`, `stores`, `evictions`, `expired`, `invalidated`, `entries`, `ttl_seconds`, `max_entries`, `index_version`. |

`SemanticCache` is thread-safe (`RLock`) and uses only the standard library
(`hashlib`, `json`, `threading`, `OrderedDict`, `time.monotonic`).

## 2. Proxy integration

The cache is **off by default**; enable it in config (`cache`) or via env
overrides:

```json
{"cache": {"enabled": true, "ttl_seconds": 300, "max_entries": 256}}
```

```bash
export MINICS_CACHE_ENABLED=1
export MINICS_CACHE_TTL=300
export MINICS_CACHE_MAX_ENTRIES=256
```

It applies to the `rag` grounding contract (`docs/proxy.md` §9):

- **Non-streaming hit** — the cached response body is returned with the
  original `grounding` metadata (`sources`, `context_tokens`, `applied`,
  `minics.retrieval`) and:
  - `grounding.cached: true` and `minics.cached: true`
  - `minics.latency_ms` = measured cache-hit latency
  - `minics.cache = {"hit": true, "key": "<key prefix>",
    "ttl_remaining_seconds": …}`
  - `minics.trace_id` = current trace (when tracing is active)

  Misses carry `cached: false` and `minics.cache = {"hit": false, …}`. The
  legacy `minics` request block is not cached and its 0.7.0 response shape is
  unchanged (no `cached` field when the cache is disabled).
- **Streaming** — a miss stores the entry once the stream completes (grounding
  + accumulated content). A cached streaming request replays the grounding in
  the **first SSE chunk** (`role: assistant`, empty delta,
  `grounding.cached: true`), then one delta chunk with the full content and
  `[DONE]` — no upstream LLM call.
- **Freshness** — indexing a new document/unit bumps the index version; the
  same query then misses the cache and retrieves fresh context.
- `GET /health` exposes `cache: {enabled, ttl_seconds, max_entries, hits,
  misses, stores, evictions, expired, invalidated, entries, index_version}`.

## 3. Measured behaviour (0.8.0 cycle)

Local upstream mock, SQLite store, deterministic embeddings — values recorded
in `JOURNAL.md`:

- cached non-streaming hit **≈ 3.6 ms** (first call ≈ 15 ms);
- cached streaming hit **≈ 5.9 ms** (first stream ≈ 13 ms), grounding on the
  first chunk and identical text;
- TTL env override (`MINICS_CACHE_TTL=0.05`) → miss after 80 ms;
- freshness: indexing a new unit changes `index_version` → next query is a
  miss and its sources include the new document.

Tests: `tests/test_cache.py`.

## 4. Public API

`minics.cache` is a declared public API (semver, additions only — see
`docs/public-api.md`): `SemanticCache`, `normalize_query`.
