"""JSP → React agent — context packager.

Builds a :class:`MigrationContext` for one JSP file. The MCP client
(Copilot Chat) consumes it, produces the TSX, and calls ``save`` to
commit the result.

Flow:

  1. Load the parsed AST from the DB (written by the parse stage).
  2. Summarize the AST into a compact "features" block.
  3. Query the ``ComponentIndex`` for deterministic candidate components.
  4. Assemble the system prompt, user prompt, and JSON output schema.
  5. On ``save``: write the TSX file, record an audit event, advance
     file state to ``migrated``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..db.repository import AstNodeRow, FileRow
from ..kb.component_index import ComponentMatch
from .base import (
    AgentContext,
    MigrationContext,
    SaveResult,
    source_to_output_path,
)
from .tools import ALL_TOOL_NAMES


SYSTEM_PROMPT = """\
You are an expert migration engineer for a large bank. You convert legacy
JSP pages into modern React (TSX) that uses ONLY the bank's enterprise UI
component library.

Rules you MUST follow:

- Use enterprise components from the provided candidate list whenever they
  fit. When in doubt, call the `search_component` or `get_component_docs`
  tool to explore the index before deciding.
- Preserve the logical structure, fields, labels, and behavior of the
  original JSP. Keep every form field and validation.
- Render dynamic values via props or hooks. Do NOT port JSP scriptlets
  verbatim — where server-side logic is required, leave a TODO comment.
- Use TypeScript with strict types.
- Import enterprise components from the packages declared in their docs.
- If a safe, faithful migration is not possible (unsupported pattern,
  missing component, ambiguous logic), call `flag_for_human` with a
  concrete reason and the offending snippet — do NOT guess.

When you have the final TSX, call the `save_migration` tool with a
payload matching the output schema below. Do not return TSX in chat
prose — only via that tool call.
"""


OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["tsx", "manifest"],
    "properties": {
        "tsx": {
            "type": "string",
            "description": "The complete .tsx file contents.",
        },
        "manifest": {
            "type": "object",
            "required": ["component_name", "enterprise_components_used"],
            "properties": {
                "component_name": {"type": "string"},
                "enterprise_components_used": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "notes": {"type": "string"},
            },
        },
        "unresolved": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "snippet": {"type": "string"},
                },
            },
        },
    },
}


class JspToReactAgent:
    name: str = "JspToReactAgent"
    migration_type: str = "jsp_to_react"

    # ---------- context building ----------

    def build_context(self, file: FileRow, ctx: AgentContext) -> MigrationContext:
        source_path = Path(file.source_path)
        try:
            jsp_source = source_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise RuntimeError(f"cannot read source: {exc}") from exc

        ast_nodes = ctx.repo.get_ast_nodes(file.id)
        features = _summarize_ast(ast_nodes)
        candidates = _gather_candidates(ctx, features)
        candidate_dicts = _format_candidates(candidates, ctx)

        target = source_to_output_path(
            source_path=source_path,
            source_root=ctx.settings.source_path,
            output_root=ctx.settings.output_path,
        )

        capped = _cap_source(jsp_source, ctx.settings.max_prompt_source_bytes)
        user_prompt = _build_user_prompt(
            source_name=source_path.name,
            features=features,
            candidate_block=_candidates_block(candidate_dicts),
            jsp_source=capped,
        )

        kb_uris = [
            f"kb://components/{c['name']}" for c in candidate_dicts
        ] + ["kb://components/index"]

        ctx.repo.record_migration_event(
            file_id=file.id,
            event="prepared",
            actor="mcp",
            payload={
                "candidates": [c["name"] for c in candidate_dicts],
                "has_scriptlets": bool(features.get("scriptlets_preview")),
            },
        )

        return MigrationContext(
            file_id=file.id,
            migration_type=self.migration_type,
            source_path=str(source_path),
            target_output_path=str(target),
            agent_name=self.name,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_schema=OUTPUT_SCHEMA,
            jsp_source=capped,
            ast_features=features,
            candidate_components=candidate_dicts,
            available_tools=list(ALL_TOOL_NAMES),
            kb_resource_uris=kb_uris,
        )

    # ---------- save ----------

    def save(
        self,
        *,
        file: FileRow,
        ctx: AgentContext,
        payload: dict[str, Any],
        actor: str = "copilot",
    ) -> SaveResult:
        tsx = payload.get("tsx")
        if not isinstance(tsx, str) or not tsx.strip():
            return SaveResult(
                ok=False,
                file_id=file.id,
                error="payload missing non-empty 'tsx' field",
            )
        manifest = payload.get("manifest")
        if not isinstance(manifest, dict):
            return SaveResult(
                ok=False,
                file_id=file.id,
                error="payload missing 'manifest' object",
            )

        source_path = Path(file.source_path)
        output_path = source_to_output_path(
            source_path=source_path,
            source_root=ctx.settings.source_path,
            output_root=ctx.settings.output_path,
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            output_path.write_text(tsx, encoding="utf-8")
        except OSError as exc:
            return SaveResult(
                ok=False,
                file_id=file.id,
                error=f"cannot write output: {exc}",
            )

        ctx.repo.set_output_path(file.id, str(output_path))
        ctx.repo.update_state(file.id, state="migrated", clear_claim=True)
        ctx.repo.save_stage_output(
            file_id=file.id,
            stage="migrate",
            output={
                "manifest": manifest,
                "unresolved": payload.get("unresolved", []),
                "byte_count": len(tsx),
            },
        )
        ctx.repo.record_migration_event(
            file_id=file.id,
            event="saved",
            actor=actor,
            payload={
                "manifest": manifest,
                "output_path": str(output_path),
                "byte_count": len(tsx),
            },
        )
        ctx.metrics.incr("agent.jsp_to_react.saved", 1.0)

        return SaveResult(
            ok=True,
            file_id=file.id,
            output_path=str(output_path),
            state="migrated",
            stage_output={
                "manifest": manifest,
                "unresolved": payload.get("unresolved", []),
            },
        )


# ---------- helpers ----------

def _summarize_ast(ast_nodes: list[AstNodeRow]) -> dict[str, Any]:
    directives: list[dict[str, Any]] = []
    taglibs: set[str] = set()
    jstl_tags: list[str] = []
    taglib_tags: list[str] = []
    forms = 0
    inputs: list[dict[str, Any]] = []
    includes: list[str] = []
    scriptlets: list[str] = []
    expressions: list[str] = []
    el_expressions: list[str] = []

    for n in ast_nodes:
        p = n.payload
        nt = n.node_type
        if nt == "directive":
            directives.append({"name": p.get("directive"), "attrs": p.get("attrs", {})})
            if p.get("directive") == "taglib":
                uri = p.get("attrs", {}).get("uri", "")
                prefix = p.get("attrs", {}).get("prefix", "")
                if prefix:
                    taglibs.add(f"{prefix}={uri}")
        elif nt == "jstl_tag":
            jstl_tags.append(f"{p.get('prefix')}:{p.get('tag')}")
        elif nt == "taglib_tag":
            taglib_tags.append(f"{p.get('prefix')}:{p.get('tag')}")
        elif nt == "form":
            forms += 1
        elif nt == "form_input":
            inputs.append({"tag": p.get("tag"), "attrs": p.get("attrs", {})})
        elif nt == "include":
            if p.get("page"):
                includes.append(str(p.get("page")))
        elif nt == "scriptlet":
            scriptlets.append(p.get("code", "")[:200])
        elif nt == "expression":
            expressions.append(p.get("code", "")[:80])
        elif nt == "el_expression":
            el_expressions.append(p.get("expr", "")[:80])

    return {
        "directives": directives,
        "taglibs": sorted(taglibs),
        "jstl_tags": sorted(set(jstl_tags)),
        "taglib_tags": sorted(set(taglib_tags)),
        "form_count": forms,
        "form_inputs": inputs,
        "includes": includes,
        "scriptlets_preview": scriptlets[:10],
        "expressions_preview": expressions[:10],
        "el_expressions": el_expressions[:20],
    }


def _gather_candidates(
    ctx: AgentContext, features: dict[str, Any]
) -> list[ComponentMatch]:
    seen: set[str] = set()
    matches: list[ComponentMatch] = []

    for tag in features["jstl_tags"] + features["taglib_tags"]:
        for m in ctx.index.find_by_taglib(tag):
            if m.component.name in seen:
                continue
            seen.add(m.component.name)
            matches.append(m)

    html_tags_seen: set[str] = set()
    for inp in features["form_inputs"]:
        html_tags_seen.add(str(inp.get("tag", "")).lower())
    if features["form_count"] > 0:
        html_tags_seen.add("form")

    for tag in html_tags_seen:
        if not tag:
            continue
        for m in ctx.index.find_by_html_tag(tag):
            if m.component.name in seen:
                continue
            seen.add(m.component.name)
            matches.append(m)

    return matches


def _format_candidates(
    candidates: list[ComponentMatch], ctx: AgentContext
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    limit = ctx.settings.max_candidate_components
    for m in candidates[:limit]:
        spec = ctx.index.get(m.component.name)
        if spec is None:
            continue
        out.append(
            {
                "name": spec.name,
                "package": spec.package,
                "version": spec.version,
                "category": spec.category,
                "description": spec.description[:240],
                "required_props": [p.name for p in spec.required_props],
                "confidence": round(m.confidence, 3),
                "reason": m.reason,
            }
        )
    return out


def _candidates_block(candidate_dicts: list[dict[str, Any]]) -> str:
    if not candidate_dicts:
        return "(no deterministic candidates — call search_component to explore)"
    lines = [
        f"- {c['name']} ({c['package']}@{c['version']}) — {c['description']} "
        f"[reason: {c['reason']}, confidence: {c['confidence']}]"
        for c in candidate_dicts
    ]
    return "\n".join(lines)


def _build_user_prompt(
    *, source_name: str, features: dict[str, Any], candidate_block: str, jsp_source: str
) -> str:
    return (
        f"Source file: {source_name}\n\n"
        f"## AST features (extracted by the parser)\n"
        f"```json\n{json.dumps(features, indent=2, default=str)}\n```\n\n"
        f"## Candidate enterprise components (deterministic index)\n"
        f"{candidate_block}\n\n"
        f"## JSP source\n```jsp\n{jsp_source}\n```\n\n"
        "Migrate this JSP to a single TSX file using the enterprise component "
        "library. Call MCP tools (search_component, get_component_docs, "
        "get_jsp_mapping, get_migration_rule) as needed. When you have the "
        "final TSX, call save_migration with a payload matching the schema."
    )


def _cap_source(source: str, limit: int) -> str:
    if limit <= 0 or len(source) <= limit:
        return source
    return source[:limit] + "\n\n<!-- truncated for prompt length -->\n"
