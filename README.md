# Enterprise JSP → React Migration Tool

Production-grade, parallel, **resumable** migration tool used to migrate JSP
applications onto the bank's React + enterprise UI component library.

> **Phase 1 status: complete.** Foundation (DB, KB, parser, CLI, tests) is in
> place. Phase 2 (LLM agents), Phase 3 (validators), Phase 4 (parallel
> orchestration + resume) are scaffolded but not yet implemented.

## Architecture

```
                ┌─────────────────────────────────────────────┐
                │                   CLI (click)               │
                │   discover · kb-check · status · doctor     │
                └───────────────┬─────────────────────────────┘
                                │
        ┌───────────────────────┼───────────────────────────┐
        ▼                       ▼                           ▼
┌────────────────┐      ┌───────────────┐         ┌──────────────────┐
│   KB Loader    │      │  JSP Parser   │         │  Coordinator     │
│  (read-only)   │      │  (lxml + re)  │         │  (Phase 4)       │
│ knowledge-base │      │ never raises  │         │ ProcessPool      │
│   /components/ │      │ AST → DB rows │         │ work claiming    │
│   /v3-to-v4/   │      └───────┬───────┘         └────────┬─────────┘
│   /v3-changelogs/              │                          │
└────────┬───────┘                ▼                          ▼
         │                ┌──────────────┐         ┌──────────────────┐
         ▼                │  AST nodes   │◀────────│  Agents (Phase 2)│
┌──────────────┐          │  (SQLite)    │         │  jsp→react       │
│ ComponentIdx │◀────────▶│              │         │  v3→v4           │
│  in-memory   │          └──────┬───────┘         │  v3 patch        │
└──────────────┘                 │                 └────────┬─────────┘
                                 ▼                          │
                         ┌───────────────┐                  ▼
                         │ Repository    │         ┌──────────────────┐
                         │ (typed, safe) │◀────────│ Validators (P3)  │
                         └───────┬───────┘         │ tsc, eslint,     │
                                 │                 │ compliance, ...  │
                                 ▼                 └──────────────────┘
                         ┌───────────────┐
                         │  SQLite WAL   │
                         │ migration.db  │
                         └───────────────┘
```

## Hard constraints

- **Python 3.11+** for the orchestrator and agents; Node.js used only for
  validation tools (Phase 3).
- **SQLite + WAL** for state. No Neo4j, Redis, Docker, or external services.
- **LLM calls only via `api.anthropic.com`**. The Anthropic API key is read
  from the `ANTHROPIC_API_KEY` env var and is redacted from all logs.
- **Knowledge base is read-only at runtime**. The tool never hard-codes
  component names, taglib mappings, or migration rules — they are loaded from
  `knowledge-base/`.

## Folder layout

```
migration-workspace/
├── knowledge-base/             # YOU populate this. Read-only at runtime.
│   ├── components/<name>/
│   │   ├── component.md        # YAML front-matter + markdown body
│   │   ├── examples.tsx
│   │   └── jsp-mappings.yaml
│   ├── v3-to-v4-migration/
│   │   ├── breaking-changes.md
│   │   ├── api-mappings.yaml
│   │   └── examples/
│   └── v3-changelogs/
│       └── v3.x-to-v3.y.md
├── source/                     # Input JSPs (you provide)
├── output/                     # Generated React (tool writes)
├── state/migration.db          # SQLite (tool creates)
├── reports/validation/         # Validation reports (Phase 3)
├── logs/migration.jsonl        # Structured JSON logs
├── src/
│   ├── cli.py                  # Click CLI
│   ├── config.py               # Pydantic settings
│   ├── db/                     # schema.sql, connection, repository
│   ├── kb/                     # models, loader, component_index
│   ├── parser/                 # ast_models, jsp_parser
│   ├── orchestrator/           # state_machine, coordinator
│   ├── agents/                 # (Phase 2)
│   ├── validators/             # (Phase 3)
│   └── observability/          # logger, metrics
└── tests/                      # pytest fixtures + suites
```

## Setup

```bash
cd migration-workspace
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# Or: install only the runtime deps listed in pyproject.toml
```

The tool reads configuration from `config.yaml` in the workspace root and
from `MIG_*` environment variables (env wins).

## Commands (Phase 1)

```bash
# Validate the knowledge base structure and print a summary.
.venv/bin/python -m src.cli kb-check

# Walk source/ and register every JSP in the database (idempotent — content-
# hashed; re-running picks up new/changed files only).
.venv/bin/python -m src.cli discover --type jsp_to_react

# Show the current state distribution across the pipeline.
.venv/bin/python -m src.cli status

# Sanity-check env, KB and DB integrity.
.venv/bin/python -m src.cli doctor
```

Each command accepts `--config <path>` to point at an alternate config file.

### Sample run

```text
$ .venv/bin/python -m src.cli kb-check
           Knowledge Base —
/Users/.../migration-workspace/knowledge-base
┏━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┓
┃ section             ┃         count ┃
┡━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━┩
│ components          │             2 │
│ jsp-mappings files  │             2 │
│ v3→v4 rules         │             2 │
│ v3→v4 examples      │             0 │
│ v3 changelogs       │             2 │
│ indexed taglib keys │             1 │
│ indexed html keys   │             3 │
│ kb version_hash     │ 2fd68ce8ed08… │
└─────────────────────┴───────────────┘
kb-check OK

$ .venv/bin/python -m src.cli discover --type jsp_to_react
    Discovery — jsp_to_react
┏━━━━━━━━━━┳━━━━━━━┓
┃ metric   ┃ count ┃
┡━━━━━━━━━━╇━━━━━━━┩
│ scanned  │    12 │
│ inserted │    12 │
│ updated  │     0 │
│ skipped  │     0 │
└──────────┴───────┘

$ .venv/bin/python -m src.cli status
 Pipeline status — all
┏━━━━━━━━━━━━━┳━━━━━━━┓
┃ state       ┃ count ┃
┡━━━━━━━━━━━━━╇━━━━━━━┩
│ discovered  │    12 │
│ ...         │     0 │
│ done        │     0 │
│ failed      │     0 │
│ needs_human │     0 │
├─────────────┼───────┤
│ total       │    12 │
└─────────────┴───────┘
```

## Tests

```bash
.venv/bin/python -m pytest -ra
.venv/bin/python -m pytest --cov=src --cov-report=term-missing
```

Phase 1 ships **39 tests** covering:

- `tests/test_repository.py` — repository against in-memory SQLite (CRUD,
  atomic claim, idempotent inserts, hash-change resets, stage outputs, llm
  cache, stale reclaim).
- `tests/test_kb_loader.py` — fixture KB loads, dangling references error,
  malformed front-matter is reported, changelog ordering, intent search.
- `tests/test_jsp_parser.py` — 12 fixture JSPs covering scriptlets, JSTL,
  forms, includes/forwards, EL, comments-with-fake-scriptlets-inside, Struts
  taglibs, malformed input, empty files.
- `tests/test_cli_smoke.py` — `kb-check`, `discover`, `status`, `doctor` end
  to end via Click's test runner.

Coverage target (`db/`, `kb/`, `parser/`, `orchestrator/`) is **>80%**.

## Knowledge base contract

Each component lives at `knowledge-base/components/<name>/` and **must**
contain a `component.md` whose YAML front-matter has at least:

```yaml
---
name: Button             # required
package: "@bank/ui"      # required
version: "4.0.0"         # required
category: "input"        # optional (defaults to "general")
description: "..."       # optional
props:                   # optional list of {name,type,required,default,description}
  - name: onClick
    type: "() => void"
    required: true
---

# Markdown body — design notes, a11y, examples
```

`jsp-mappings.yaml` is optional but lets the tool deterministically suggest
this component when the parser sees the listed JSP construct:

```yaml
component: Button
mappings:
  - jsp_pattern: "input[type=submit]"
    pattern_type: html_tag
    component: Button
    confidence: 0.9
```

V3→V4 rules and V3 patch changelogs follow the formats in
`tests/fixtures/kb/` — those fixtures are the canonical examples until the
real KB lands.

## Code quality

- Type hints on every function; `pyproject.toml` is mypy-strict ready.
- Pydantic models on every boundary (KB → AST → DB rows → metrics).
- structlog with JSON to `logs/migration.jsonl` plus a pretty console sink.
- API key is redacted by a structlog processor before any sink sees it.
- All SQL is parameterized inside `db/repository.py`. Callers never write SQL.
- The JSP parser is the only "hot" module that touches untrusted input — it
  is wrapped in defensive `try/except` and **never** raises; instead it
  records errors and sets `needs_human=True`.

## What is *not* yet built (later phases)

| Phase | Status | What ships |
|-------|--------|------------|
| 2 | not started | LLM-backed agents, tool-use loop, llm cache |
| 3 | not started | Validators (tsc, eslint, compliance, parity, props) |
| 4 | not started | Parallel coordinator, resume, retry-failed, dashboard |

The data layer, schema, parser and KB loader are deliberately built so that
Phase 2/3/4 can plug in **without** touching anything in Phase 1.
