"""KB loader and index tests."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.kb.component_index import ComponentIndex
from src.kb.loader import KbLoadError, load_knowledge_base


def test_loads_fixture_kb(kb_fixture_root: Path) -> None:
    result = load_knowledge_base(kb_fixture_root, strict=True)
    kb = result.knowledge_base
    assert len(kb.components) == 2
    assert {c.name for c in kb.components} == {"Button", "DataTable"}
    assert len(kb.jsp_mappings) == 2
    assert len(kb.v4_bundle.rules) == 2
    assert len(kb.changelogs) == 2
    assert kb.version_hash != ""


def test_component_required_props(loaded_kb) -> None:  # type: ignore[no-untyped-def]
    button = next(c for c in loaded_kb.components if c.name == "Button")
    required = button.required_props
    assert len(required) == 1
    assert required[0].name == "onClick"


def test_index_lookup(loaded_kb) -> None:  # type: ignore[no-untyped-def]
    idx = ComponentIndex.build(loaded_kb)
    assert idx.component_count == 2
    assert idx.get("Button") is not None

    # taglib lookup
    matches = idx.find_by_taglib("c:forEach")
    assert len(matches) >= 1
    assert matches[0].component.name == "DataTable"

    # html tag lookup
    btn_matches = idx.find_by_html_tag("button")
    assert any(m.component.name == "Button" for m in btn_matches)

    # intent search
    intent = idx.find_by_intent("data table sortable")
    assert any(m.component.name == "DataTable" for m in intent)


def test_changelog_ordering(loaded_kb) -> None:  # type: ignore[no-untyped-def]
    labels = [c.label for c in loaded_kb.changelogs]
    assert labels == ["3.1->3.2", "3.2->3.3"]


def test_changelog_rules_extracted(loaded_kb) -> None:  # type: ignore[no-untyped-def]
    cl = loaded_kb.changelogs[0]
    assert len(cl.rules) == 1
    assert cl.rules[0].rule_id == "PATCH-3.2-001"


def test_strict_raises_on_dangling_mapping(tmp_path: Path) -> None:
    """A jsp-mapping that points at an unknown component should error."""
    bad = tmp_path / "kb"
    (bad / "components" / "ghost").mkdir(parents=True)
    (bad / "components" / "ghost" / "component.md").write_text(
        "---\nname: Ghost\npackage: '@bank/ui'\nversion: '1.0'\n---\nbody",
        encoding="utf-8",
    )
    (bad / "components" / "ghost" / "jsp-mappings.yaml").write_text(
        "component: Ghost\n"
        "mappings:\n"
        "  - jsp_pattern: ghost\n"
        "    pattern_type: html_tag\n"
        "    component: NotARealComponent\n",
        encoding="utf-8",
    )

    with pytest.raises(KbLoadError):
        load_knowledge_base(bad, strict=True)


def test_missing_root_raises(tmp_path: Path) -> None:
    with pytest.raises(KbLoadError):
        load_knowledge_base(tmp_path / "no-such", strict=True)


def test_malformed_component_md_collected(tmp_path: Path) -> None:
    bad = tmp_path / "kb"
    (bad / "components" / "broken").mkdir(parents=True)
    (bad / "components" / "broken" / "component.md").write_text(
        "no front matter here", encoding="utf-8"
    )
    result = load_knowledge_base(bad, strict=False)
    assert result.errors
    assert any("front-matter" in e.message for e in result.errors)
