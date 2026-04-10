"""V3 → V4 agent — context packager.

Deterministic-first: apply every safe rule (rename/remove/replace) in
Python. Anything that needs judgment (wrap, manual, semantic changes)
is deferred to the MCP client, which gets a ``MigrationContext`` with
the current TSX, the list of deferred rules, and the V4 bundle as
context.

Flow:

  1. Read the source TSX file.
  2. Run the deterministic rule pass — returns ``(new_tsx, applied, deferred)``.
  3. If no deferred rules: write the file, move state to ``migrated``,
     return a "no-op" context.
  4. Otherwise: return a ``MigrationContext`` with the partially
     transformed TSX + deferred rules. The client calls ``save_migration``
     when done.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..db.repository import FileRow
from ..kb.models import MigrationRule
from .base import (
    AgentContext,
    MigrationContext,
    SaveResult,
    source_to_output_path,
)
from .tools import ALL_TOOL_NAMES


V4_SYSTEM_PROMPT = """\
You are applying a V3→V4 upgrade to TSX that already uses the bank's
enterprise component library. The user message contains:

- The current TSX (after the deterministic rule pass has already been applied).
- A list of rules that could NOT be applied deterministically.
- V4 migration context (breaking changes + examples).

Rules you MUST follow:

- Only change what the deferred rules require. Do not refactor unrelated
  code, rename unrelated identifiers, or reformat untouched regions.
- Preserve imports, JSX hierarchy, and existing props not targeted by a rule.
- If a deferred change is unsafe (e.g. behavioural semantics changed,
  you are unsure of the new API), call `flag_for_human` — do not guess.
- When you are done, call `save_migration` with a payload matching the
  output schema.
"""


OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["tsx", "applied"],
    "properties": {
        "tsx": {"type": "string"},
        "applied": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule_id": {"type": "string"},
                    "kind": {"type": "string"},
                    "notes": {"type": "string"},
                },
            },
        },
        "skipped": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
    },
}


class V3ToV4Agent:
    name: str = "V3ToV4Agent"
    migration_type: str = "v3_to_v4"

    def build_context(self, file: FileRow, ctx: AgentContext) -> MigrationContext:
        source_path = Path(file.source_path)
        try:
            tsx = source_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise RuntimeError(f"cannot read source: {exc}") from exc

        rules = list(ctx.kb.v4_bundle.rules)
        transformed, applied, deferred = apply_rules_deterministically(tsx, rules)
        target = source_to_output_path(
            source_path=source_path,
            source_root=ctx.settings.source_path,
            output_root=ctx.settings.output_path,
            ext=source_path.suffix or ".tsx",
        )

        # Cache the deterministic pass so save() doesn't re-run it
        ctx.repo.save_stage_output(
            file_id=file.id,
            stage="migrate_det",
            output={"tsx": transformed, "applied": applied, "deferred": [r.rule_id for r in deferred]},
        )

        ctx.repo.record_migration_event(
            file_id=file.id,
            event="prepared",
            actor="mcp",
            payload={"applied": applied, "deferred_count": len(deferred)},
        )

        # No deferred work? Auto-save right away and mark migrated.
        if not deferred:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(transformed, encoding="utf-8")
            ctx.repo.set_output_path(file.id, str(target))
            ctx.repo.update_state(file.id, state="migrated", clear_claim=True)
            ctx.repo.save_stage_output(
                file_id=file.id,
                stage="migrate",
                output={"applied": applied, "skipped": [], "deterministic_only": True},
            )
            ctx.repo.record_migration_event(
                file_id=file.id,
                event="saved",
                actor="cli",
                payload={"applied_count": len(applied), "llm": False},
            )

        deferred_json = [r.model_dump() for r in deferred]
        v4_ctx = _v4_context_block(ctx)
        user_prompt = _build_user_prompt(
            tsx=_cap(transformed, ctx.settings.max_prompt_source_bytes),
            deferred=deferred_json,
            v4_context=v4_ctx,
            applied=applied,
        )

        return MigrationContext(
            file_id=file.id,
            migration_type=self.migration_type,
            source_path=str(source_path),
            target_output_path=str(target),
            agent_name=self.name,
            system_prompt=V4_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_schema=OUTPUT_SCHEMA,
            tsx_source=transformed,
            applied_rules=applied,
            deferred_rules=deferred_json,
            available_tools=list(ALL_TOOL_NAMES),
            kb_resource_uris=[
                "kb://v3-to-v4/breaking-changes",
                "kb://v3-to-v4/api-mappings",
            ],
        )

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
                ok=False, file_id=file.id, error="payload missing 'tsx'"
            )

        source_path = Path(file.source_path)
        target = source_to_output_path(
            source_path=source_path,
            source_root=ctx.settings.source_path,
            output_root=ctx.settings.output_path,
            ext=source_path.suffix or ".tsx",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_text(tsx, encoding="utf-8")
        except OSError as exc:
            return SaveResult(ok=False, file_id=file.id, error=f"write failed: {exc}")

        det_cached = ctx.repo.get_stage_output(file_id=file.id, stage="migrate_det")
        det_applied: list[dict[str, Any]] = []
        if det_cached is not None:
            det_applied = list(det_cached.output.get("applied", []))

        client_applied = list(payload.get("applied", []))
        all_applied = det_applied + client_applied

        ctx.repo.set_output_path(file.id, str(target))
        ctx.repo.update_state(file.id, state="migrated", clear_claim=True)
        ctx.repo.save_stage_output(
            file_id=file.id,
            stage="migrate",
            output={
                "applied": all_applied,
                "skipped": list(payload.get("skipped", [])),
                "deterministic_only": False,
            },
        )
        ctx.repo.record_migration_event(
            file_id=file.id,
            event="saved",
            actor=actor,
            payload={
                "applied_count": len(all_applied),
                "skipped_count": len(payload.get("skipped", [])),
                "llm": True,
            },
        )
        ctx.metrics.incr("agent.v3_to_v4.saved", 1.0)

        return SaveResult(
            ok=True,
            file_id=file.id,
            output_path=str(target),
            state="migrated",
            stage_output={"applied": all_applied},
        )


# ---------- deterministic rule pass ----------

def apply_rules_deterministically(
    tsx: str, rules: list[MigrationRule]
) -> tuple[str, list[dict[str, Any]], list[MigrationRule]]:
    """Apply each rule where a safe, deterministic transform exists.

    Supported kinds:
      * ``rename``  → token rename (word-boundary safe)
      * ``remove``  → delete the matching token
      * ``replace`` → literal substring replace

    Anything else (wrap, manual) is deferred.
    """
    applied: list[dict[str, Any]] = []
    deferred: list[MigrationRule] = []
    current = tsx

    for rule in rules:
        if rule.kind == "rename":
            pattern = re.compile(rf"\b{re.escape(rule.from_pattern)}\b")
            new_text, n = pattern.subn(rule.to_pattern, current)
            if n > 0:
                applied.append({"rule_id": rule.rule_id, "kind": "rename", "count": n})
                current = new_text
        elif rule.kind == "remove":
            pattern = re.compile(rf"\b{re.escape(rule.from_pattern)}\b")
            new_text, n = pattern.subn("", current)
            if n > 0:
                applied.append({"rule_id": rule.rule_id, "kind": "remove", "count": n})
                current = new_text
        elif rule.kind == "replace":
            if rule.from_pattern in current:
                current = current.replace(rule.from_pattern, rule.to_pattern)
                applied.append({"rule_id": rule.rule_id, "kind": "replace"})
        else:
            deferred.append(rule)

    return current, applied, deferred


# Backwards-compat alias used by v3_patch
_apply_rules_deterministically = apply_rules_deterministically


# ---------- helpers ----------

def _v4_context_block(ctx: AgentContext) -> str:
    parts: list[str] = []
    if ctx.kb.v4_bundle.breaking_changes_md:
        parts.append("# Breaking changes\n" + ctx.kb.v4_bundle.breaking_changes_md)
    if ctx.kb.v4_bundle.examples:
        parts.append("# Examples")
        for fname, body in ctx.kb.v4_bundle.examples.items():
            parts.append(f"## {fname}\n```tsx\n{body[:2000]}\n```")
    return "\n\n".join(parts)


def _build_user_prompt(
    *,
    tsx: str,
    deferred: list[dict[str, Any]],
    v4_context: str,
    applied: list[dict[str, Any]],
) -> str:
    return (
        f"## Current TSX (after deterministic pass)\n```tsx\n{tsx}\n```\n\n"
        f"## Already applied deterministically\n"
        f"```json\n{json.dumps(applied, indent=2)}\n```\n\n"
        f"## Deferred rules (need your judgment)\n"
        f"```json\n{json.dumps(deferred, indent=2)}\n```\n\n"
        f"## V4 migration context\n{v4_context[:8000]}\n\n"
        "Apply the deferred rules and call save_migration with the updated TSX."
    )


def _cap(source: str, limit: int) -> str:
    if limit <= 0 or len(source) <= limit:
        return source
    return source[:limit] + "\n\n// <truncated for prompt length>\n"
