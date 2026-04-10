"""Pydantic models for knowledge-base content.

These models are the *contract* between the human-curated KB folders and the
runtime tool. If a KB file fails validation, the loader fails fast with a
clear error pointing at the offending file.

The KB itself is read-only at runtime; never mutate these models.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ComponentProp(BaseModel):
    """A single prop on an enterprise component."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    required: bool = False
    default: Any = None
    description: str = ""


class ComponentSpec(BaseModel):
    """An enterprise component definition loaded from
    ``knowledge-base/components/<name>/component.md``.

    The markdown file is parsed as YAML front-matter (between ``---`` markers)
    plus a free-form markdown body.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    package: str
    version: str
    category: str = "general"
    description: str = ""
    props: list[ComponentProp] = Field(default_factory=list)
    examples: str = ""             # contents of examples.tsx
    docs_md: str = ""              # body of component.md
    source_path: str               # absolute path on disk for diagnostics

    @field_validator("name", "package", "version")
    @classmethod
    def _nonempty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be empty")
        return v.strip()

    @property
    def required_props(self) -> list[ComponentProp]:
        return [p for p in self.props if p.required]


class JspMappingEntry(BaseModel):
    """One mapping rule from a JSP construct to an enterprise component."""

    model_config = ConfigDict(extra="forbid")

    jsp_pattern: str               # taglib name, html tag, or descriptive pattern
    pattern_type: Literal["taglib", "html_tag", "structural", "el"] = "taglib"
    component: str                 # enterprise component name (must exist in index)
    confidence: float = 0.8
    notes: str = ""


class JspMapping(BaseModel):
    """The full ``jsp-mappings.yaml`` for one component."""

    model_config = ConfigDict(extra="forbid")

    component: str
    mappings: list[JspMappingEntry] = Field(default_factory=list)
    source_path: str

    @field_validator("mappings")
    @classmethod
    def _at_least_one(cls, v: list[JspMappingEntry]) -> list[JspMappingEntry]:
        # An empty mappings file is suspicious but not fatal.
        return v


class MigrationRule(BaseModel):
    """A V3→V4 (or V3 patch) rule loaded from ``api-mappings.yaml``."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    title: str
    kind: Literal["rename", "remove", "replace", "wrap", "manual"] = "rename"
    from_pattern: str
    to_pattern: str = ""
    notes: str = ""
    breaking: bool = False
    source_path: str = ""


class V4MigrationBundle(BaseModel):
    """All the v3→v4 content loaded from ``knowledge-base/v3-to-v4-migration/``."""

    model_config = ConfigDict(extra="forbid")

    breaking_changes_md: str = ""
    rules: list[MigrationRule] = Field(default_factory=list)
    examples: dict[str, str] = Field(default_factory=dict)  # filename → contents


class V3Changelog(BaseModel):
    """One ``v3.x-to-v3.y.md`` changelog file."""

    model_config = ConfigDict(extra="forbid")

    from_version: str
    to_version: str
    body_md: str
    rules: list[MigrationRule] = Field(default_factory=list)
    source_path: str

    @property
    def label(self) -> str:
        return f"{self.from_version}->{self.to_version}"


class KnowledgeBase(BaseModel):
    """Top-level KB container that the rest of the app talks to."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    components: list[ComponentSpec] = Field(default_factory=list)
    jsp_mappings: list[JspMapping] = Field(default_factory=list)
    v4_bundle: V4MigrationBundle = Field(default_factory=V4MigrationBundle)
    changelogs: list[V3Changelog] = Field(default_factory=list)

    # Filled by the loader; used as a cache key for the LLM cache.
    version_hash: str = ""
