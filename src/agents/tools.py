"""Pure-Python tool functions exposed to MCP clients.

These are the read/write operations the LLM side (Copilot Chat) calls via
MCP while it is generating or revising a migrated file:

  * ``search_component``    — fuzzy + structural lookup into the KB index
  * ``get_component_docs``  — full ComponentSpec for a named component
  * ``get_jsp_mapping``     — resolve a taglib/html tag to candidates
  * ``get_migration_rule``  — fetch a V3→V4 or patch rule by id
  * ``flag_for_human``      — transition a file to ``needs_human``

All functions take an ``AgentContext`` (for KB + repo) as their first
positional argument. ``flag_for_human`` is the only mutating one.

The MCP server (``src.mcp_server``) wraps each of these as an MCP tool
and publishes JSONSchema for the client. Keeping them as plain Python
functions means they are also directly usable from the CLI and from
tests without any MCP machinery.
"""
from __future__ import annotations

from typing import Any

from .base import AgentContext


TOOL_SEARCH_COMPONENT = "search_component"
TOOL_GET_COMPONENT_DOCS = "get_component_docs"
TOOL_GET_JSP_MAPPING = "get_jsp_mapping"
TOOL_GET_MIGRATION_RULE = "get_migration_rule"
TOOL_FLAG_FOR_HUMAN = "flag_for_human"

ALL_TOOL_NAMES: tuple[str, ...] = (
    TOOL_SEARCH_COMPONENT,
    TOOL_GET_COMPONENT_DOCS,
    TOOL_GET_JSP_MAPPING,
    TOOL_GET_MIGRATION_RULE,
    TOOL_FLAG_FOR_HUMAN,
)


def search_component(
    ctx: AgentContext,
    *,
    intent: str = "",
    jsp_pattern: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    """Search the enterprise component index.

    ``intent`` is a free-text description ("sortable table of transactions").
    ``jsp_pattern`` is a taglib ref (``c:forEach``) or HTML tag (``button``).
    At least one must be provided.
    """
    matches: list[dict[str, Any]] = []
    seen: set[str] = set()

    if jsp_pattern:
        for m in ctx.index.find_by_taglib(jsp_pattern):
            if m.component.name in seen:
                continue
            seen.add(m.component.name)
            matches.append(_match_summary(m.component.name, m.confidence, m.reason, ctx))
        for m in ctx.index.find_by_html_tag(jsp_pattern):
            if m.component.name in seen:
                continue
            seen.add(m.component.name)
            matches.append(_match_summary(m.component.name, m.confidence, m.reason, ctx))

    if intent:
        for m in ctx.index.find_by_intent(intent, limit=limit):
            if m.component.name in seen:
                continue
            seen.add(m.component.name)
            matches.append(_match_summary(m.component.name, m.confidence, m.reason, ctx))

    return {"matches": matches[:limit], "count": len(matches)}


def get_component_docs(ctx: AgentContext, *, name: str) -> dict[str, Any]:
    """Return the full ComponentSpec for ``name``."""
    spec = ctx.index.get(name)
    if spec is None:
        return {"error": f"unknown component: {name!r}"}
    return {
        "name": spec.name,
        "package": spec.package,
        "version": spec.version,
        "category": spec.category,
        "description": spec.description,
        "props": [p.model_dump() for p in spec.props],
        "required_props": [p.name for p in spec.required_props],
        "docs_md": spec.docs_md,
        "examples": spec.examples,
    }


def get_jsp_mapping(ctx: AgentContext, *, taglib: str) -> dict[str, Any]:
    """Resolve a JSP construct (taglib ref or html tag) to candidate components."""
    hits: list[dict[str, Any]] = []
    for m in ctx.index.find_by_taglib(taglib):
        hits.append(
            {
                "component": m.component.name,
                "confidence": round(m.confidence, 3),
                "reason": m.reason,
            }
        )
    for m in ctx.index.find_by_html_tag(taglib):
        hits.append(
            {
                "component": m.component.name,
                "confidence": round(m.confidence, 3),
                "reason": m.reason,
            }
        )
    return {"taglib": taglib, "matches": hits}


def get_migration_rule(ctx: AgentContext, *, rule_id: str) -> dict[str, Any]:
    """Look up a migration rule by ``rule_id`` — v4 or any v3 changelog."""
    for rule in ctx.kb.v4_bundle.rules:
        if rule.rule_id == rule_id:
            return {"scope": "v3_to_v4", **rule.model_dump()}
    for cl in ctx.kb.changelogs:
        for rule in cl.rules:
            if rule.rule_id == rule_id:
                return {"scope": f"v3_patch:{cl.label}", **rule.model_dump()}
    return {"error": f"unknown rule: {rule_id!r}"}


def flag_for_human(
    ctx: AgentContext,
    *,
    file_id: int,
    reason: str,
    snippet: str = "",
    actor: str = "copilot",
) -> dict[str, Any]:
    """Mark a file as ``needs_human`` and record an audit event."""
    msg = reason.strip() or "client requested human review"
    ctx.repo.update_state(file_id, state="needs_human", last_error=msg[:500])
    ctx.repo.record_migration_event(
        file_id=file_id,
        event="flagged",
        actor=actor,
        payload={"reason": msg, "snippet": snippet[:400]},
    )
    ctx.metrics.incr("agent.flagged", 1.0)
    ctx.logger.warning(
        "tool.flag_for_human file_id=%s reason=%s",
        file_id,
        msg[:200],
    )
    return {"ok": True, "state": "needs_human", "reason": msg, "snippet": snippet[:400]}


def _match_summary(
    name: str, confidence: float, reason: str, ctx: AgentContext
) -> dict[str, Any]:
    spec = ctx.index.get(name)
    return {
        "name": name,
        "package": spec.package if spec else "",
        "confidence": round(confidence, 3),
        "reason": reason,
        "description": (spec.description if spec else "")[:240],
    }
