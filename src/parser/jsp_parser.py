"""JSP parser.

Strategy:

  1. Strip JSP-specific syntax (comments, declarations, expressions, scriptlets,
     directives) using line-anchored regex passes. Each match becomes an
     ``AstNode`` and is replaced with a placeholder of the same length so line
     numbers in the remaining HTML stay accurate for downstream parsing.
  2. Parse the placeholder-substituted HTML with ``lxml.html`` in recovery mode.
     Walk the resulting tree and emit nodes for forms, form inputs, JSTL tags,
     other taglib tags, and ``<jsp:include>`` / ``<jsp:forward>`` elements.
  3. Scan all element text content (and attribute values) for EL expressions
     (``${...}``).

Critical guarantee: this function MUST NOT raise on malformed JSPs. Anything
unexpected becomes a recorded error and ``needs_human=True``.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

from lxml import etree, html

from .ast_models import AstNode, EdgeType, FileEdge, ParseResult

log = logging.getLogger(__name__)

# ---------- Regex patterns ----------
# Order matters: comments first (they're commonly nested-looking), then
# directives, declarations, expressions, scriptlets. ``DOTALL`` so ``.``
# matches newlines.

_COMMENT_RE = re.compile(r"<%--.*?--%>", re.DOTALL)
_DIRECTIVE_RE = re.compile(r"<%@\s*(.*?)%>", re.DOTALL)
_DECLARATION_RE = re.compile(r"<%!(.*?)%>", re.DOTALL)
_EXPRESSION_RE = re.compile(r"<%=(.*?)%>", re.DOTALL)
_SCRIPTLET_RE = re.compile(r"<%(?![@!=])(.*?)%>", re.DOTALL)
_EL_RE = re.compile(r"\$\{([^{}]*?)\}")

# Directive ``key="value"`` pairs
_ATTR_RE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")

# Form inputs we treat as semantically meaningful
_FORM_INPUT_TAGS = {"input", "select", "textarea", "button"}

# Tags treated as JSTL (well-known prefixes)
_JSTL_PREFIXES = {"c", "fmt", "fn", "sql", "x"}


def parse_jsp(content: str, *, source_path: str = "<inline>") -> ParseResult:
    """Parse a JSP document into a ``ParseResult``.

    Never raises. Errors are appended to ``result.errors`` and (when fatal)
    ``needs_human`` is set to True.
    """
    result = ParseResult()
    if content is None:
        result.errors.append("content is None")
        result.needs_human = True
        return result

    try:
        stripped = _extract_jsp_directives(content, result)
    except Exception as exc:  # noqa: BLE001 - last-line-of-defense
        log.exception("scriptlet extraction failed for %s", source_path)
        result.errors.append(f"scriptlet extraction failed: {exc}")
        result.needs_human = True
        return result

    try:
        _parse_html_structure(stripped, result)
    except Exception as exc:  # noqa: BLE001
        log.exception("html parse failed for %s", source_path)
        result.errors.append(f"html parse failed: {exc}")
        # We may still have nodes from the regex pass; mark for human review.
        result.needs_human = True
        return result

    try:
        _scan_el_expressions(content, result)
    except Exception as exc:  # noqa: BLE001
        log.exception("EL scan failed for %s", source_path)
        result.warnings.append(f"EL scan failed: {exc}")

    return result


# ---------- Stage 1: regex extraction of JSP-specific syntax ----------

def _extract_jsp_directives(content: str, result: ParseResult) -> str:
    """Strip JSP scriptlets/directives/comments. Records each as an AstNode.

    Returns the modified content with extractions replaced by spaces of the
    same length so line/column tracking in the html parser still maps back
    to the original source.
    """
    buf = list(content)

    def _replace_with_spaces(start: int, end: int) -> None:
        for i in range(start, end):
            buf[i] = "\n" if buf[i] == "\n" else " "

    def _line_at(offset: int) -> int:
        return content.count("\n", 0, offset) + 1

    # Pass 1: comments
    for m in _COMMENT_RE.finditer(content):
        result.nodes.append(
            AstNode(
                node_type="comment",
                payload={"text": m.group(0)[4:-4].strip()},
                line_number=_line_at(m.start()),
            )
        )
        _replace_with_spaces(m.start(), m.end())

    text_after_comments = "".join(buf)

    # Pass 2: directives (taglib, include, page)
    for m in _DIRECTIVE_RE.finditer(text_after_comments):
        body = m.group(1).strip()
        directive_name, attrs = _split_directive(body)
        payload: dict[str, Any] = {
            "directive": directive_name,
            "attrs": attrs,
            "raw": body,
        }
        result.nodes.append(
            AstNode(
                node_type="directive",
                payload=payload,
                line_number=_line_at(m.start()),
            )
        )
        if directive_name == "include" and attrs.get("file"):
            result.edges.append(
                FileEdge(
                    edge_type="include",
                    target_path=attrs["file"],
                    payload={"directive": True},
                )
            )
        _replace_with_spaces_in_buf(buf, m.start(), m.end())

    text_after_directives = "".join(buf)

    # Pass 3: declarations
    for m in _DECLARATION_RE.finditer(text_after_directives):
        result.nodes.append(
            AstNode(
                node_type="declaration",
                payload={"code": m.group(1).strip()},
                line_number=_line_at(m.start()),
            )
        )
        _replace_with_spaces_in_buf(buf, m.start(), m.end())

    text_after_decl = "".join(buf)

    # Pass 4: expressions
    for m in _EXPRESSION_RE.finditer(text_after_decl):
        result.nodes.append(
            AstNode(
                node_type="expression",
                payload={"code": m.group(1).strip()},
                line_number=_line_at(m.start()),
            )
        )
        _replace_with_spaces_in_buf(buf, m.start(), m.end())

    text_after_expr = "".join(buf)

    # Pass 5: scriptlets (everything else <% ... %>)
    for m in _SCRIPTLET_RE.finditer(text_after_expr):
        result.nodes.append(
            AstNode(
                node_type="scriptlet",
                payload={"code": m.group(1).strip()},
                line_number=_line_at(m.start()),
            )
        )
        _replace_with_spaces_in_buf(buf, m.start(), m.end())

    return "".join(buf)


def _replace_with_spaces_in_buf(buf: list[str], start: int, end: int) -> None:
    for i in range(start, end):
        if i < len(buf) and buf[i] != "\n":
            buf[i] = " "


def _split_directive(body: str) -> tuple[str, dict[str, str]]:
    """``page contentType="text/html"`` → ("page", {"contentType": "..."})."""
    body = body.strip()
    if not body:
        return "", {}
    parts = body.split(None, 1)
    name = parts[0]
    attrs: dict[str, str] = {}
    if len(parts) > 1:
        for am in _ATTR_RE.finditer(parts[1]):
            attrs[am.group(1)] = am.group(2) if am.group(2) is not None else am.group(3)
    return name, attrs


# ---------- Stage 2: HTML structural parse via lxml ----------

def _parse_html_structure(stripped: str, result: ParseResult) -> None:
    """Parse the placeholder-substituted JSP body as HTML and walk it.

    Wraps the body in a synthetic root so even fragments work. Custom taglib
    namespaces (``c:forEach``, etc.) are not valid HTML attribute syntax, so
    we use ``lxml.html`` (which is permissive) rather than the XML parser.
    """
    # Wrap to ensure a single root and that fragments don't auto-promote text
    # into <html><body> wrappers we don't want.
    wrapped = f"<jsp-root>{stripped}</jsp-root>"
    parser = html.HTMLParser(recover=True, no_network=True)
    try:
        root = html.fragment_fromstring(wrapped, create_parent=False, parser=parser)
    except etree.LxmlError as exc:
        result.errors.append(f"lxml parse error: {exc}")
        return

    if root is None:
        return

    # The default html parser may rename our wrapper or wrap further; walk
    # everything inside it.
    for el in root.iter():
        tag = el.tag
        if not isinstance(tag, str):
            continue  # comments, processing instructions
        if tag == "jsp-root":
            continue

        line_number = getattr(el, "sourceline", 0) or 0
        attrs = {k: (v or "") for k, v in el.attrib.items()}

        if tag == "form":
            result.nodes.append(
                AstNode(
                    node_type="form",
                    payload={"attrs": attrs},
                    line_number=line_number,
                )
            )
            action = attrs.get("action")
            if action:
                result.edges.append(
                    FileEdge(
                        edge_type="form_action",
                        target_path=action,
                        payload={"method": attrs.get("method", "GET").upper()},
                    )
                )
            continue

        if tag in _FORM_INPUT_TAGS:
            result.nodes.append(
                AstNode(
                    node_type="form_input",
                    payload={"tag": tag, "attrs": attrs},
                    line_number=line_number,
                )
            )
            continue

        if tag == "jsp:include" or tag.endswith("}include") or tag == "jspinclude":
            page = attrs.get("page") or attrs.get("file")
            result.nodes.append(
                AstNode(
                    node_type="include",
                    payload={"page": page, "attrs": attrs},
                    line_number=line_number,
                )
            )
            if page:
                result.edges.append(
                    FileEdge(edge_type="include", target_path=page, payload={"jsp_action": True})
                )
            continue

        if tag == "jsp:forward" or tag == "jspforward":
            page = attrs.get("page")
            result.nodes.append(
                AstNode(
                    node_type="forward",
                    payload={"page": page, "attrs": attrs},
                    line_number=line_number,
                )
            )
            if page:
                result.edges.append(
                    FileEdge(edge_type="forward", target_path=page, payload={})
                )
            continue

        # taglib tag detection: ``prefix:local`` (lxml lowercases by default)
        if ":" in tag and not tag.startswith("{"):
            prefix, _, local = tag.partition(":")
            node_type = "jstl_tag" if prefix in _JSTL_PREFIXES else "taglib_tag"
            result.nodes.append(
                AstNode(
                    node_type=node_type,
                    payload={"prefix": prefix, "tag": local, "attrs": attrs},
                    line_number=line_number,
                )
            )
            continue


# ---------- Stage 3: EL expression scan ----------

def _scan_el_expressions(content: str, result: ParseResult) -> None:
    """Walk the *original* content (so EL inside scriptlets is also captured)
    and record one node per ``${...}`` occurrence.
    """
    for m in _EL_RE.finditer(content):
        line = content.count("\n", 0, m.start()) + 1
        result.nodes.append(
            AstNode(
                node_type="el_expression",
                payload={"expr": m.group(1).strip()},
                line_number=line,
            )
        )


# ---------- Convenience ----------

def parse_jsp_file(path: str) -> ParseResult:
    """Read a file and parse it. Never raises."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        result = ParseResult()
        result.errors.append(f"cannot read {path}: {exc}")
        result.needs_human = True
        return result
    return parse_jsp(content, source_path=path)
