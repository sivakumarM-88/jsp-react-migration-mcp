"""Pydantic AST node models for parsed JSPs.

A parsed JSP is represented as a flat list of ``AstNode`` objects (plus a
parallel list of cross-file edges). The flat shape maps directly onto the
``ast_nodes`` SQLite table.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

NodeType = Literal[
    "scriptlet",        # <% ... %>
    "declaration",      # <%! ... %>
    "expression",       # <%= ... %>
    "directive",        # <%@ page ... %>, <%@ taglib ... %>, <%@ include ... %>
    "comment",          # <%-- ... --%>
    "el_expression",    # ${...}
    "jstl_tag",         # <c:if>, <c:forEach>, etc.
    "taglib_tag",       # any other prefix:tag
    "form",             # <form>
    "form_input",       # <input>, <select>, <textarea>, <button>
    "include",          # <jsp:include> or <%@ include file="..." %>
    "forward",          # <jsp:forward>
    "html_element",     # generic structural HTML
]

EdgeType = Literal["include", "forward", "form_action"]


class AstNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_type: NodeType
    payload: dict[str, Any] = Field(default_factory=dict)
    line_number: int = 0
    parent_index: int | None = None  # index into the same node list


class FileEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edge_type: EdgeType
    target_path: str       # raw href/include path as written in the JSP
    payload: dict[str, Any] = Field(default_factory=dict)


class ParseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[AstNode] = Field(default_factory=list)
    edges: list[FileEdge] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    needs_human: bool = False  # set when the parser cannot recover

    @property
    def ok(self) -> bool:
        return not self.needs_human and not self.errors

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for n in self.nodes:
            out[n.node_type] = out.get(n.node_type, 0) + 1
        return out
