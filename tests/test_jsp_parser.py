"""JSP parser tests against the fixture JSPs.

Goal: every fixture must parse without raising and produce a sensible
``ParseResult``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.parser.jsp_parser import parse_jsp, parse_jsp_file


def test_all_fixtures_parse(jsp_fixture_paths: list[Path]) -> None:
    assert len(jsp_fixture_paths) >= 10
    for path in jsp_fixture_paths:
        result = parse_jsp_file(str(path))
        assert isinstance(result.errors, list)
        # parser must NEVER raise; even malformed JSPs come back as a result.
        assert result is not None


def test_simple_static_jsp() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/01_simple.jsp").read_text()
    r = parse_jsp(src)
    assert not r.needs_human
    types = r.stats()
    # one page directive
    assert types.get("directive", 0) == 1
    assert "html_element" not in types  # we don't emit generic html nodes


def test_scriptlet_jsp_extraction() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/02_scriptlet.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    assert types.get("scriptlet", 0) >= 1
    assert types.get("expression", 0) >= 2     # <%= userName %>, <%= counter %>
    assert types.get("declaration", 0) == 1


def test_jstl_tags_recognized() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/03_jstl.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    assert types.get("jstl_tag", 0) >= 3       # c:if, c:forEach, c:out, fmt:formatNumber
    assert types.get("el_expression", 0) >= 1


def test_form_extraction_and_action_edge() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/04_form.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    assert types.get("form", 0) == 1
    # 3 inputs + select + textarea + button = 6
    assert types.get("form_input", 0) == 6

    actions = [e for e in r.edges if e.edge_type == "form_action"]
    assert len(actions) == 1
    assert actions[0].target_path == "/transfer/submit"


def test_includes_and_forwards_become_edges() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/05_includes.jsp").read_text()
    r = parse_jsp(src)
    edges_by_type = {e.edge_type: e for e in r.edges}
    assert "include" in edges_by_type
    assert "forward" in edges_by_type
    # at least one include came from the directive (header.jspf), one from <jsp:include>
    include_targets = {e.target_path for e in r.edges if e.edge_type == "include"}
    assert "/WEB-INF/jspf/header.jspf" in include_targets
    assert "sidebar.jsp" in include_targets


def test_el_expression_scan() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/06_el_expressions.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    # ${pageTitle}, ${user.firstName}, ${user.lastName}, ${empty cart...}, ${user.id}
    # (note: nested ternary inside ${} won't be split — that's fine for Phase 1.)
    assert types.get("el_expression", 0) >= 4


def test_comments_ignored_inside() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/07_comments.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    assert types.get("comment", 0) >= 2
    # The fake "<% scriptlet-looking %>" inside the comment must NOT become a scriptlet.
    assert types.get("scriptlet", 0) == 0


def test_struts_taglib_recognized() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/08_struts_taglib.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    # s:form, s:textfield, s:password, s:submit
    assert types.get("taglib_tag", 0) >= 3 or types.get("jstl_tag", 0) + types.get("taglib_tag", 0) >= 3


def test_malformed_jsp_does_not_throw() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/09_malformed.jsp").read_text()
    r = parse_jsp(src)
    # Parser must not raise. Either we recovered, or we marked needs_human.
    assert isinstance(r.errors, list)
    # We should still have *some* extracted nodes from the regex pass.
    assert len(r.nodes) > 0


def test_mixed_jsp_complete() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/10_mixed.jsp").read_text()
    r = parse_jsp(src)
    types = r.stats()
    assert types.get("directive", 0) >= 3
    assert types.get("scriptlet", 0) >= 1
    assert types.get("expression", 0) >= 1
    assert types.get("jstl_tag", 0) >= 3
    assert types.get("el_expression", 0) >= 1
    # at least one include from <jsp:include page="footer.jsp"/>
    assert any(e.target_path == "footer.jsp" for e in r.edges)


def test_empty_jsp_handled() -> None:
    r = parse_jsp("")
    assert r.errors == []
    assert r.needs_human is False
    assert r.nodes == []


def test_only_scriptlet_jsp() -> None:
    src = (Path(__file__).parent / "fixtures/jsps/12_only_scriptlet.jsp").read_text()
    r = parse_jsp(src)
    assert r.stats().get("scriptlet", 0) == 1


def test_parse_handles_none_safely() -> None:
    r = parse_jsp(None)  # type: ignore[arg-type]
    assert r.needs_human
    assert r.errors


def test_directive_attrs_parsed() -> None:
    src = '<%@ taglib prefix="c" uri="http://java.sun.com/jsp/jstl/core" %>'
    r = parse_jsp(src)
    assert r.nodes[0].node_type == "directive"
    payload = r.nodes[0].payload
    assert payload["directive"] == "taglib"
    assert payload["attrs"]["prefix"] == "c"
    assert payload["attrs"]["uri"] == "http://java.sun.com/jsp/jstl/core"
