"""V3 patch agent — context packager.

Iterates ``knowledge-base/v3-changelogs/`` in version order. Each
changelog is a checkpointed stage (``v3patch:<label>``) so resume can
pick up between individual changelogs even if the process dies mid-chain.

Because the V3-patch deltas are intentionally small and regression-safe,
the pass is **fully deterministic** in this tool. Deferred rules are
still surfaced via ``deferred_rules`` on the returned context so the
MCP client can review them, but the default flow writes the file and
moves state to ``migrated`` without any LLM involvement.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..db.repository import FileRow
from ..kb.models import V3Changelog
from .base import (
    AgentContext,
    MigrationContext,
    SaveResult,
    source_to_output_path,
)
from .tools import ALL_TOOL_NAMES
from .v3_to_v4 import apply_rules_deterministically


class V3PatchAgent:
    name: str = "V3PatchAgent"
    migration_type: str = "v3_patch"

    def build_context(self, file: FileRow, ctx: AgentContext) -> MigrationContext:
        source_path = Path(file.source_path)
        try:
            tsx = source_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise RuntimeError(f"cannot read source: {exc}") from exc

        changelogs: list[V3Changelog] = list(ctx.kb.changelogs)
        target = source_to_output_path(
            source_path=source_path,
            source_root=ctx.settings.source_path,
            output_root=ctx.settings.output_path,
            ext=source_path.suffix or ".tsx",
        )

        applied_stages: list[dict[str, Any]] = []
        all_deferred: list[dict[str, Any]] = []
        current = tsx
        labels_done: list[str] = []

        for cl in changelogs:
            stage_name = f"v3patch:{cl.label}"
            cached = ctx.repo.get_stage_output(file_id=file.id, stage=stage_name)
            if cached is not None:
                cached_tsx = cached.output.get("tsx")
                if isinstance(cached_tsx, str):
                    current = cached_tsx
                applied_stages.append(
                    {
                        "label": cl.label,
                        "cached": True,
                        "count": cached.output.get("count", 0),
                    }
                )
                labels_done.append(cl.label)
                continue

            if not cl.rules:
                ctx.repo.save_stage_output(
                    file_id=file.id,
                    stage=stage_name,
                    output={"tsx": current, "count": 0, "label": cl.label},
                )
                applied_stages.append({"label": cl.label, "cached": False, "count": 0})
                labels_done.append(cl.label)
                continue

            new_tsx, applied, deferred = apply_rules_deterministically(current, cl.rules)
            ctx.repo.save_stage_output(
                file_id=file.id,
                stage=stage_name,
                output={
                    "tsx": new_tsx,
                    "count": len(applied),
                    "label": cl.label,
                    "applied": applied,
                    "deferred": [r.rule_id for r in deferred],
                },
            )
            current = new_tsx
            applied_stages.append(
                {
                    "label": cl.label,
                    "cached": False,
                    "count": len(applied),
                    "deferred_count": len(deferred),
                }
            )
            labels_done.append(cl.label)
            for r in deferred:
                all_deferred.append({"changelog": cl.label, **r.model_dump()})

        # Write the current state as the output and mark migrated. If any
        # deferred rules remain, the client can open a chat and tweak —
        # but resume semantics still work because each changelog is
        # individually checkpointed.
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(current, encoding="utf-8")
        ctx.repo.set_output_path(file.id, str(target))
        ctx.repo.update_state(file.id, state="migrated", clear_claim=True)
        ctx.repo.save_stage_output(
            file_id=file.id,
            stage="migrate",
            output={
                "changelogs_applied": applied_stages,
                "deferred": all_deferred,
                "deterministic_only": True,
            },
        )
        ctx.repo.record_migration_event(
            file_id=file.id,
            event="saved",
            actor="cli",
            payload={
                "changelogs": labels_done,
                "deferred_count": len(all_deferred),
            },
        )

        user_prompt = (
            f"The V3 patch chain {labels_done} has been applied deterministically "
            f"to {source_path.name}. {len(all_deferred)} deferred rule(s) need "
            "human/LLM review — listed below. If everything looks fine you don't "
            "need to call save_migration; the file is already at state 'migrated'."
        )

        return MigrationContext(
            file_id=file.id,
            migration_type=self.migration_type,
            source_path=str(source_path),
            target_output_path=str(target),
            agent_name=self.name,
            system_prompt=(
                "You are reviewing a V3 patch chain that was applied "
                "deterministically. Only intervene if the deferred rules "
                "require judgment, or the client explicitly asks for manual "
                "review. Call save_migration only if you actually edit the TSX."
            ),
            user_prompt=user_prompt,
            output_schema={
                "type": "object",
                "properties": {
                    "tsx": {"type": "string"},
                    "applied": {"type": "array"},
                    "skipped": {"type": "array"},
                },
            },
            tsx_source=current,
            deferred_rules=all_deferred,
            current_changelog=labels_done[-1] if labels_done else None,
            remaining_changelogs=[],
            available_tools=list(ALL_TOOL_NAMES),
            kb_resource_uris=[f"kb://v3-changelogs/{cl.label}" for cl in changelogs],
        )

    def save(
        self,
        *,
        file: FileRow,
        ctx: AgentContext,
        payload: dict[str, Any],
        actor: str = "copilot",
    ) -> SaveResult:
        """Overwrite the output with a client-edited TSX (rare path — the
        deterministic chain usually finishes the job in ``build_context``)."""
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

        ctx.repo.set_output_path(file.id, str(target))
        ctx.repo.update_state(file.id, state="migrated", clear_claim=True)
        ctx.repo.save_stage_output(
            file_id=file.id,
            stage="migrate",
            output={
                "applied": list(payload.get("applied", [])),
                "skipped": list(payload.get("skipped", [])),
                "deterministic_only": False,
            },
        )
        ctx.repo.record_migration_event(
            file_id=file.id,
            event="saved",
            actor=actor,
            payload={"llm": True},
        )
        ctx.metrics.incr("agent.v3_patch.saved", 1.0)

        return SaveResult(
            ok=True,
            file_id=file.id,
            output_path=str(target),
            state="migrated",
        )
