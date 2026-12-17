# BUILD_PLAN — Ciclo MiniCS 0.9.0: skills + MCP + docs + PyPI

Base: release 0.8.0 (observabilidad OTel, semver público, cache semántica —
CI green, GitHub + tag `v0.8.0`). Plan de referencia: `MEJORAS_MINICS.md`.
Reglas duras: `DESIGN.md` + las de 0.8.0: **solo adiciones** (la superficie
pública de 0.8.0 sigue idéntica — TynessLegal pinnea versiones y debe seguir
compatible), tests `env -u PYTHONPATH .venv/bin/python -m pytest -q` verde en
cada cierre, commits pequeños por fase a Gitea `jason/minics` (main), push a
GitHub SOLO al cierre + tag, JOURNAL.md con evidencias medidas.

Encargo del usuario (2026-12-17): subir el paquete a PyPI con Twine
(credenciales en `~/.pypirc` — el paquete PyPI `minichat-studio` es propiedad
de `jasonjimenezcruz@gmail.com`, verificado en pypi.org), actualizar la
documentación para reflejar todo lo que se puede hacer, revisar las skills
que genera el generador de skills para que estén bien hechas, y mejorar el
sistema de MCP para que permita hacer la configuración si no la detecta.

## M1 — Revisión del generador de skills (12 skills bundled)
- Auditoría de las skills de `src/minics/skills/` (minics, minics-authoring,
  minics-chat, minics-datasets, minics-documents, minics-export, minics-proxy,
  minics-python, minics-retrieval, minics-server, minics-setup, minics-skills):
  frontmatter válido (name = directorio, description con trigger "Use when
  ..."), cuerpo correcto (comandos reales del CLI — comprobar contra la
  realidad, sin comandos inventados ni obsoletos), sin referencias rotas.
- `skills_install.py`: verificar que el instalador/generador produce skills
  válidas en el destino (`.agents/skills/`), idempotente.
- **Test de validación de skills**: suite que valida TODAS las bundled
  (frontmatter parseable, name/description presentes y coherentes, sin
  frontmatter malformado, description ≤ 60 chars si así lo exige el formato
  de destino — documentar el límite real de Pi/OpenCode/Codex).
- **Gate:** tests de skills verdes + correcciones commiteadas + JOURNAL con
  la auditoría (hallazgos y fixes).

## M2 — Sistema MCP + autoconfiguración
- **Servidor MCP de MiniCS**: `minics mcp` exposing the core capabilities as
  MCP tools (retrieval, documentos import/list/index, datasets, proxy
  completions, eval, skills list). Transports: `stdio` (default) + `http/sse`
  (para consumo remoto/agentes en contenedor). Decisión de dependencias:
  preferir la librería MCP estándar ligera (p. ej. `mcp`/FastMCP) como dep
  **opcional** (extras `[mcp]`) para no cargar el core; documentar.
- **Autoconfiguración**: `minics mcp --autoconfig`: detecta entornos de agente
  (config de MCP de Hermes/OpenClaw/`.agents`/`mcp.json` — documentar qué
  formatos se reconocen); **si no detecta la configuración de MiniCS, la
  crea** (entry del servidor con el comando correcto); idempotente;
  `--dry-run` por defecto en output, `--apply` para escribir; NUNCA toca
  configs de otros servicios (solo añade/actualiza la entry de minics).
- **Gate:** handshake MCP real: `initialize` + `list_tools` + una
  `call_tool` (retrieval) vía cliente MCP de prueba commiteado; autoconfig
  probado en sandbox aislado (create → re-run no-op); tests verdes;
  `docs/mcp.md` commiteado.

## M3 — Documentación completa (todo lo que se puede hacer)
- Matriz de cobertura: CADA subcomando CLI + capacidad pública (RAG, RRF,
  eval, cache, OTel, proxy, datasets, documents, export, retrieve, skills,
  MCP, autoconfig, Docker/GHCR, Colab) → página de docs que lo documenta.
  Lo que falte se escribe; lo obsoleto se corrige. `docs/index.md` y
  `getting-started.md` actualizados (instalación desde PyPI incluida).
- **Gate:** matriz completa en JOURNAL (feature → doc → estado), build de
  docs verde (CI), `pip install` desde PyPI documentado y probado.

## M4 — Release 0.9.0 + PyPI (Twine) + GitHub
- Versión 0.9.0 (`pyproject.toml`, `__init__.py`), CHANGELOG 0.9.0, JOURNAL
  completo, sección de evidencia añadida al final de `MEJORAS_MINICS.md`.
- **Subida a PyPI**: `python -m build` (sdist + wheel) y
  `twine upload dist/*` usando `~/.pypirc` existente (revisar perms 600;
  **NUNCA commitear ni imprimir el token**; solo verificar que existe la
  sección `[pypi]`).
- Push a GitHub `jasonjimnz/minics` (main) + tag `v0.9.0`.
- **Gate:** `pip install minichat-studio==0.9.0` en venv efímero desde PyPI
  real (no local) + `minics --version` 0.9.0 + `minics skills install`
  funciona desde la instalación de PyPI; suite verde; HEAD local == Gitea ==
  GitHub.
