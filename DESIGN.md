# DESIGN — MiniCS: framework RAG autocontenido, medible y reutilizable

Ciclo de mejoras sobre la release 0.6.0. Plan completo: `MEJORAS_MINICS.md`
(documento de referencia del usuario — NO se edita en este ciclo). El trabajo
de este ciclo está descompuesto en fases ejecutables en `BUILD_PLAN.md`.

## Contexto
MiniCS es una librería propia (paquete `minics`, repo `jason/minics` en Gitea).
Hoy: retrieval híbrido multi-canal fusionado por RRF (contrato público desde
0.6.0), diagnostics por canal, pool de rerank por query. Meta del ciclo: que
MiniCS sea el framework RAG del lab — eval medido, stores intercambiables,
chunking estructurado/contextual, indexación incremental y un proxy de
grounding OpenAI-compatible — sin duplicar piezas (TynessLegal y Social Tyness
deberán poder *consumirlo*, no reimplementarlo).

## Estructura del repo
- `src/minics/rag/` — retrieval híbrido, fusión RRF, rerank
- `src/minics/proxy/` — proxy RAG existente (`app.py`, `schemas.py`)
- `src/minics/server/` — API interna (collections, documents, retrieval, chat, jobs)
- `src/minics/core/` — config, db, jobs, events
- `tests/` — suite pytest (63 tests verdes en el baseline de este ciclo)
- `docs/`, `site/` — documentación; `pyproject.toml` (package `minichat-studio` 0.6.0, Python ≥3.12)

## Entorno
- venv: `.venv/` (pytest: `env -u PYTHONPATH .venv/bin/python -m pytest -q`)
- CI: `.github/workflows` (se ejecuta al empujar)
- Sin servicios de terceros obligatorios en tests: stores fake/memoria (SQLite,
  ChromaDB en memoria, pgvector solo si está disponible — nunca un requisito)

## Reglas duras
1. **TDD:** cada fase empieza con tests rojos que definen el gate; luego código.
2. **Backward-compat de API pública** (`minics.rag`): no romper nada que exista;
   solo extender. (El ciclo de semver público es del ciclo siguiente.)
3. Core sin dependencias de terceros obligatorias nuevas; el proxy solo usa
   HTTP + el client OpenAI-compatible. Secrets por env.
4. Commits pequeños por fase a `main` (Gitea es el destino; el sync a GitHub
   se hará después de validar todo, NO en este ciclo).
5. Cada fase cerrada: suite completa verde + evidencia en JOURNAL.md
   (métricas medidas, no estimadas; si el plan pide latencias, se miden con
   `time`/perf y se anotan).

## Verificación final del ciclo
Suite verde en local + en CI; `MEJORAS_MINICS.md` marcado fase a fase con su
gate y evidencia (se añade sección "Evidencia de implementación" al final del
doc, sin tocar el plan original); CHANGELOG actualizado; JOURNAL.md con cada
fase (gate, tests, métricas).
