# Installing the JSP migration MCP server

This tool exposes its migration capabilities over the
[Model Context Protocol](https://modelcontextprotocol.io). Any MCP-capable
chat client (GitHub Copilot Chat in VS Code, Claude Desktop, Cursor, etc.)
can drive the migration end-to-end — the client LLM generates TSX, and this
server handles everything deterministic (parsing, KB lookups, saving,
validating, reporting).

No Anthropic/OpenAI API key is required by this tool. LLM reasoning runs
through your existing Copilot / Claude Desktop subscription.

## Prerequisites

1. **Python 3.11+** and a virtual environment:
   ```bash
   cd migration-workspace
   python3 -m venv .venv
   .venv/bin/pip install -e ".[dev]"
   ```
2. **Node.js 20+** on `PATH` — required by the `SyntaxValidator` (tsc) and
   `EslintValidator`. If node is missing, those two validators are skipped
   automatically and the others still run.
3. **A populated knowledge base** under `knowledge-base/`. Run
   `.venv/bin/python -m src.cli kb-check` to confirm it loads cleanly.
4. **Discovered source files**. Run
   `.venv/bin/python -m src.cli discover --type jsp_to_react` once after
   dropping JSPs into `source/` — the MCP server's `discover` tool does the
   same thing from inside a chat session.

## VS Code — GitHub Copilot Chat

Copilot Chat reads MCP server definitions from `.vscode/mcp.json` in the
workspace. A sample config is already checked in at the path above:

```json
{
  "servers": {
    "jsp-migration": {
      "type": "stdio",
      "command": "${workspaceFolder}/.venv/bin/python",
      "args": ["-m", "src.cli", "serve-mcp"],
      "cwd": "${workspaceFolder}",
      "env": { "PYTHONUNBUFFERED": "1" }
    }
  }
}
```

Steps:

1. Open the `migration-workspace/` folder in VS Code.
2. Ensure the GitHub Copilot Chat extension is installed and you're signed
   in. MCP support requires **Copilot Chat ≥ 0.23** (the `#mcp.*`
   tool-surface feature).
3. Open the Copilot Chat panel. You should see the `jsp-migration` server
   listed under the tools menu; click to enable it for this workspace.
4. Start a chat and type one of the registered prompts, e.g.
   `/migrate_file 42` — Copilot Chat will expand the prompt, call the
   server's tools (`prepare_migration` → generate TSX → `save_migration`
   → `validate_file`), and report the result.

If the server doesn't appear, run `View → Output → GitHub Copilot Chat`
and look for MCP initialization errors. A common issue is a stale venv —
re-run `pip install -e ".[dev]"` after pulling updates.

## Claude Desktop

Claude Desktop reads MCP server definitions from a JSON file in the user
config directory:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Add a `jsp-migration` entry under `mcpServers`. **Use absolute paths** —
Claude Desktop does not expand `${workspaceFolder}`:

```json
{
  "mcpServers": {
    "jsp-migration": {
      "command": "/absolute/path/to/migration-workspace/.venv/bin/python",
      "args": ["-m", "src.cli", "serve-mcp"],
      "cwd": "/absolute/path/to/migration-workspace",
      "env": { "PYTHONUNBUFFERED": "1" }
    }
  }
}
```

Restart Claude Desktop. The migration prompts (`/migrate_file`, etc.)
should appear in the slash-command menu, and the tool surface should list
all 19 tools under `jsp-migration`.

## Cursor / Windsurf / other MCP clients

Any client that speaks the stdio transport can connect with the same
command. The invariants are:

- **Command:** the workspace's Python interpreter (`.venv/bin/python`)
- **Args:** `-m src.cli serve-mcp`
- **cwd:** the `migration-workspace/` folder
- **No network is required** beyond whatever the client LLM needs.

## Verifying the server is alive

Outside of any client, you can launch the server directly and send a
minimal MCP `initialize` request over stdin to prove it works:

```bash
./.venv/bin/python -m src.cli serve-mcp
```

The server will block waiting for framed MCP messages on stdin. Press
Ctrl-C to exit. For a unit-level sanity check without the protocol
framing, inspect the registered tool set:

```bash
./.venv/bin/python -c "
import asyncio
from src.mcp_server import mcp
async def dump():
    print('tools:', [t.name for t in await mcp.list_tools()])
    print('prompts:', [p.name for p in await mcp.list_prompts()])
asyncio.run(dump())
"
```

You should see 19 tools and 5 prompts.

## What the server exposes

### Tools (19)

| Tool | Purpose |
|---|---|
| `discover` | Walk `source/` and register files in the DB |
| `get_status` | Pipeline state distribution |
| `list_files` / `get_file` | Query files by state, migration type, or id |
| `run_pre_migrate_stages` / `run_pre_migrate_bulk` | Deterministic parse + analyze |
| `prepare_migration` | Build a migration context for the client LLM |
| `save_migration` | Commit the client-generated TSX and advance state |
| `search_component`, `get_component_docs`, `get_jsp_mapping`, `get_migration_rule` | KB lookup helpers |
| `mark_needs_human` | Escalate a file out of the pipeline |
| `retry_file` | Reset a failed file back to `discovered` |
| `validate_file` / `validate_bulk` | Run the validator suite |
| `run_reports` | Render HTML/JSON/Markdown reports |
| `get_migration_events` | Audit trail per file |
| `kb_check` | KB sanity-check summary |

### Resources

- **Fixed:** `kb://components/index`, `kb://v3-to-v4/breaking-changes`,
  `kb://v3-to-v4/api-mappings`
- **Templated:** `kb://components/{name}`, `kb://v3-changelogs/{label}`,
  `file://source/{path}`, `file://output/{path}`

### Prompts (slash commands in Copilot Chat)

- `/migrate_file <file_id>` — full jsp→react pipeline for one file
- `/migrate_folder <path>` — bulk discover + migrate + validate
- `/migrate_v3_to_v4 <file_id>` — rule-driven v3→v4 pass
- `/migrate_v3_patch <file_id>` — deterministic changelog chain
- `/review_needs_human` — walk the client through files needing human review

See [`mcp-usage.md`](./mcp-usage.md) for sample chat transcripts showing
each flow end-to-end.

## Security notes

- The server only reads files under `source/` and writes files under
  `output/`. Resource URIs reject paths that escape those roots.
- The server does not call the Anthropic API or any external service; the
  only network I/O is whatever the client LLM uses on your behalf.
- `ANTHROPIC_API_KEY` and similar env vars are not read.
- All state lives in `state/migration.db`. Back it up if you care about
  the audit trail (`migration_events` table).
