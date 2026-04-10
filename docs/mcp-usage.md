# Using the MCP server from Copilot Chat

This page shows the tool/prompt flow for each of the three migration
types. All examples assume you've installed the server per
[`mcp-install.md`](./mcp-install.md) and are chatting in VS Code with
Copilot Chat (or Claude Desktop — the tool names are identical).

The client LLM (Copilot's Sonnet 4.5 / Opus 4.6) drives the flow; this
server is purely deterministic.

## Quick reference — the happy path

```
you ─▶ /migrate_file 42
       │
       ▼
copilot ─▶ prepare_migration(file_id=42)
           ◀── server returns MigrationContext
                 { jsp_source, candidate_components[], prompts, … }
copilot ─▶ get_component_docs(name="Button")           (optional drill-downs)
copilot ─▶ get_jsp_mapping(taglib="c:forEach")         (optional)
copilot  ─── generates TSX internally ───
copilot ─▶ save_migration(file_id=42, tsx="…", manifest={…})
           ◀── { ok: true, output_path: "output/…" }
copilot ─▶ validate_file(file_id=42)
           ◀── { summary: { passed, failed, critical_failed, … } }
copilot ─▶ summarises the result back to you
```

No other step is required. Ctrl-C at any point is safe — state is
checkpointed after every deterministic stage.

## Flow 1 — single JSP → React

**Prompt:** `/migrate_file 42`

The server's prompt definition expands to an instruction telling Copilot
to:

1. Call `get_file(42)` to sanity-check the row exists.
2. Call `run_pre_migrate_stages(42)` if the file is still `discovered`
   — this runs parse + analyze deterministically and moves the file to
   `analyzed`.
3. Call `prepare_migration(42)` to get a `MigrationContext` containing:
   - the JSP source (truncated to `max_prompt_source_bytes`),
   - a summary of AST features (forms, JSTL tags, scriptlets),
   - candidate enterprise components the parser found,
   - system + user prompts describing the expected TSX shape,
   - a machine-readable output schema the client should conform to.
4. Generate the TSX **as Copilot's response content**, strictly
   following the output schema. Copilot may pull extra context via
   `get_component_docs` or `get_jsp_mapping` while generating.
5. Call `save_migration(file_id=42, tsx=…, manifest=…)`. The server
   writes the file to `output/`, sets `output_path`, records a
   `saved` audit event, and advances state to `migrated`.
6. Call `validate_file(42)`. The server runs the full validator suite,
   writes results to `validation_results`, and either advances state to
   `done` or flags the file `needs_human` with details.
7. Report the final state back to you in chat.

### Sample transcript

```
You:      /migrate_file 42

Copilot:  I'll run the pipeline for file 42.
          [tool] run_pre_migrate_stages(file_id=42)
          → state: analyzed (parse: 1.4KB of AST, 3 candidates)

          [tool] prepare_migration(file_id=42)
          → context received. Generating TSX against
            enterprise components: Button, FormInput, DataTable.

          Here's the generated component:
          ```tsx
          import { Button } from "@bank/ui-core";
          …
          ```

          [tool] save_migration(file_id=42, tsx=…, manifest={
            components: ["Button","FormInput"], unresolved: []
          })
          → output/user-profile.tsx

          [tool] validate_file(file_id=42)
          → passed: 6/6   critical_failed: 0   warning_failed: 0
          → state: done ✓

You:      /migrate_file 43
…
```

## Flow 2 — V3 → V4 framework upgrade

**Prompt:** `/migrate_v3_to_v4 17`

The V3→V4 context packager is **deterministic-first**. On
`prepare_migration`, the server:

1. Reads the current TSX for the file.
2. Applies every deterministic `v3-to-v4-migration` rule (rename,
   remove, replace) using the rules loaded from KB.
3. Caches the partially-transformed TSX under stage `migrate_det` so a
   retry is idempotent.
4. If **no rules were deferred**, the server writes the file, marks it
   `migrated`, and `prepare_migration` returns a `MigrationContext`
   with `ok_to_skip_generation=True`. Copilot then just calls
   `validate_file`.
5. If any rules need judgment calls, they arrive as a
   `deferred_rules[]` list inside the context. Copilot finishes the
   edit, then calls `save_migration` with the fully-transformed TSX.

This keeps the LLM out of the 80% of mechanical renames and focuses its
budget on the tricky cases.

### Sample transcript (auto-finalised)

```
You:      /migrate_v3_to_v4 17

Copilot:  [tool] prepare_migration(file_id=17)
          → deterministic pass applied 14 rules, 0 deferred.
          → file already marked migrated, no TSX generation needed.

          [tool] validate_file(file_id=17)
          → passed: 6/6. state: done ✓
```

### Sample transcript (deferred rules)

```
You:      /migrate_v3_to_v4 18

Copilot:  [tool] prepare_migration(file_id=18)
          → 9 rules applied, 2 deferred:
            • rule v4-data-table-pagination: prop shape changed from
              { page, pageSize } to { pagination: { … } }
            • rule v4-async-data: replace .fetch() with useQuery()

          Applying the remaining edits…
          [tool] save_migration(file_id=18, tsx=…)
          → output/legacy/table.tsx

          [tool] validate_file(file_id=18)
          → passed: 6/6. state: done ✓
```

## Flow 3 — V3 patch chain (version bumps)

**Prompt:** `/migrate_v3_patch 91`

V3 patch migrations are **fully deterministic** — changelogs are
applied in version order, each one checkpointed as its own stage so
resume works across interruptions. `prepare_migration`:

1. Walks the `knowledge-base/v3-changelogs/` list in order.
2. For each changelog not yet marked as a `v3patch:<label>` stage,
   applies it to the current TSX and writes a stage row.
3. At the end, writes the final TSX to `output/`, moves the file to
   `migrated`, and returns a `MigrationContext` listing the chain of
   changelogs applied — no save call is needed from the client for
   the normal path.

The only time Copilot is invoked is when a changelog contains a
deferred rule. In that case the context packager behaves like the
V3→V4 flow above.

### Sample transcript

```
You:      /migrate_v3_patch 91

Copilot:  [tool] prepare_migration(file_id=91)
          → chain: v3.4 → v3.5 → v3.6
            14 rules applied across 3 changelogs, 0 deferred.
          → output/forms/login.tsx

          [tool] validate_file(file_id=91)
          → passed: 6/6. state: done ✓
```

## Flow 4 — bulk migration of a folder

**Prompt:** `/migrate_folder source/accounts`

Expanded to:

1. `discover(source_path="source/accounts", migration_type="jsp_to_react")`
2. `run_pre_migrate_bulk(migration_type="jsp_to_react", limit=N)`
3. For each file returned, execute Flow 1.
4. After the last file, `validate_bulk(migration_type="jsp_to_react")`
5. `run_reports()` to render HTML/JSON/markdown to
   `reports/validation/run-<id>/`.

Copilot will generally process files **sequentially** because each
step needs its own TSX-generation turn. For true parallelism of the
deterministic stages, run
`.venv/bin/python -m src.cli pre-migrate …` or (once Phase 4 lands)
the parallel coordinator, and let the MCP client handle only the
generation turns.

## Flow 5 — triaging files that need human review

**Prompt:** `/review_needs_human`

Expanded to:

1. `list_files(state="needs_human", limit=50)`
2. For each file, `get_migration_events(file_id)` — the audit trail
   tells the client exactly which stage flagged it and why.
3. `get_file(file_id)` + `validate_file(file_id)` to show the latest
   validator output.
4. Copilot narrates the triage in chat and proposes fixes. Once the
   human accepts a fix, Copilot can call `retry_file(file_id)` to
   reset the file and re-run the pipeline.

## Tips

- **Prefer the slash-command prompts over calling tools directly.**
  The prompt definitions encode the correct tool sequence. Calling
  tools ad-hoc works but you'll miss the state-transition guardrails.
- **The server is stateless across restarts** except for SQLite. You
  can kill Copilot Chat mid-session and resume; the next tool call
  reconnects and picks up exactly where it left off.
- **`get_migration_events(file_id)` is your audit trail.** Every
  `prepared`, `saved`, `flagged`, and `rejected` event is recorded
  with the actor (`copilot`, `cli`, `coordinator`) and a JSON payload.
  Use it when debugging "why did this file end up in `needs_human`?"
- **KB changes take effect on server restart.** The in-memory
  component index is built once during server startup. After editing
  `knowledge-base/`, restart the server (in Copilot Chat: disable
  and re-enable the `jsp-migration` tool surface).
