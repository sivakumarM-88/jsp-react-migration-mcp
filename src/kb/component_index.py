"""In-memory index built from a loaded KnowledgeBase.

The index supports the lookup patterns the agents need:

  * by component name (exact)
  * by JSP taglib reference (e.g. ``c:forEach``)
  * by HTML tag pattern (e.g. ``form``)
  * by free-text intent search (used by the LLM ``search_component`` tool)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .models import ComponentSpec, JspMappingEntry, KnowledgeBase


@dataclass(frozen=True)
class ComponentMatch:
    component: ComponentSpec
    confidence: float
    reason: str


@dataclass
class ComponentIndex:
    kb: KnowledgeBase

    _by_name: dict[str, ComponentSpec] = field(default_factory=dict)
    _by_taglib: dict[str, list[tuple[JspMappingEntry, ComponentSpec]]] = field(
        default_factory=dict
    )
    _by_html_tag: dict[str, list[tuple[JspMappingEntry, ComponentSpec]]] = field(
        default_factory=dict
    )
    _structural: list[tuple[JspMappingEntry, ComponentSpec]] = field(
        default_factory=list
    )

    def __post_init__(self) -> None:
        self._build()

    @classmethod
    def build(cls, kb: KnowledgeBase) -> "ComponentIndex":
        return cls(kb=kb)

    # ---- public API ----

    @property
    def component_count(self) -> int:
        return len(self._by_name)

    def names(self) -> list[str]:
        return sorted(self._by_name.keys())

    def get(self, name: str) -> ComponentSpec | None:
        return self._by_name.get(name)

    def find_by_taglib(self, taglib_ref: str) -> list[ComponentMatch]:
        """``taglib_ref`` is something like ``c:forEach`` (prefix:tag)."""
        return self._lookup(self._by_taglib, taglib_ref.lower())

    def find_by_html_tag(self, html_tag: str) -> list[ComponentMatch]:
        return self._lookup(self._by_html_tag, html_tag.lower())

    def find_by_intent(self, query: str, limit: int = 10) -> list[ComponentMatch]:
        """Naive ranking: score by token overlap of query against
        ``name + description + category``. Good enough as a deterministic
        fallback to the LLM tool. Returns up to ``limit`` matches.
        """
        if not query.strip():
            return []
        tokens = {t.lower() for t in _tokenize(query)}
        scored: list[tuple[float, ComponentSpec, str]] = []
        for spec in self._by_name.values():
            haystack = " ".join(
                (spec.name, spec.category, spec.description)
            ).lower()
            haystack_tokens = set(_tokenize(haystack))
            overlap = tokens & haystack_tokens
            if not overlap:
                continue
            score = len(overlap) / max(len(tokens), 1)
            reason = f"intent match on: {', '.join(sorted(overlap))}"
            scored.append((score, spec, reason))
        scored.sort(key=lambda t: (-t[0], t[1].name))
        return [
            ComponentMatch(component=s, confidence=score, reason=reason)
            for score, s, reason in scored[:limit]
        ]

    def all_taglib_keys(self) -> list[str]:
        return sorted(self._by_taglib.keys())

    def all_html_keys(self) -> list[str]:
        return sorted(self._by_html_tag.keys())

    # ---- builders ----

    def _build(self) -> None:
        for spec in self.kb.components:
            self._by_name[spec.name] = spec

        for jm in self.kb.jsp_mappings:
            target = self._by_name.get(jm.component)
            if target is None:
                continue
            for entry in jm.mappings:
                key = entry.jsp_pattern.lower()
                pair = (entry, target)
                if entry.pattern_type == "taglib":
                    self._by_taglib.setdefault(key, []).append(pair)
                elif entry.pattern_type == "html_tag":
                    self._by_html_tag.setdefault(key, []).append(pair)
                else:
                    self._structural.append(pair)

    @staticmethod
    def _lookup(
        store: dict[str, list[tuple[JspMappingEntry, ComponentSpec]]],
        key: str,
    ) -> list[ComponentMatch]:
        hits = store.get(key, [])
        return [
            ComponentMatch(
                component=spec,
                confidence=entry.confidence,
                reason=f"{entry.pattern_type} match: {entry.jsp_pattern}",
            )
            for entry, spec in hits
        ]


def _tokenize(text: str) -> Iterable[str]:
    buf: list[str] = []
    for ch in text:
        if ch.isalnum():
            buf.append(ch.lower())
        else:
            if buf:
                yield "".join(buf)
                buf = []
    if buf:
        yield "".join(buf)
