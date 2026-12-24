"""The brief: the closed set of choices that say what an atlas is for.

A brief may come from an analyzed repository or from an agent, and is therefore
untrusted: every value is checked when an ``AtlasBrief`` is constructed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from pathlib import Path

from repo_atlas.common.checks import as_object, as_text, check_choice
from repo_atlas.common.files import read_json, read_repo_json, resolve_local

BRIEF_FILENAME = ".atlas-brief.json"
AUDIENCES = ("executive", "architect", "maintainer")
TARGETS = ("web", "design-doc", "slides", "agent")
SCOPES = ("package", "full-repo")
_AREA_PREFIX = "area:"


@dataclass(frozen=True)
class AtlasBrief:
    """Raises ``ValueError`` if constructed with an invalid value."""

    audience: str = "architect"
    target: str = "web"
    scope: str = "package"  # one of SCOPES, or "area:<name>"
    design: str | None = None  # a preset or a profile file; None for the repository's own

    def __post_init__(self) -> None:
        check_choice("audience", self.audience, AUDIENCES)
        check_choice("target", self.target, TARGETS)
        if isinstance(self.scope, str) and self.scope.startswith(_AREA_PREFIX):
            as_text(self.scope.removeprefix(_AREA_PREFIX), "area name in scope")
        else:
            check_choice("scope", self.scope, SCOPES, f", {_AREA_PREFIX}<name>")
        if self.design is not None:
            as_text(self.design, "design")

    @classmethod
    def from_dict(cls, data: dict) -> AtlasBrief:
        """Build a brief from parsed JSON; a missing key takes its default."""
        return cls(**as_object(data, "brief", [field.name for field in fields(cls)]))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def json_schema(cls) -> dict:
        """A fresh JSON Schema of what ``from_dict`` accepts.

        It cannot express that texts must be printable, which only ``from_dict`` checks.
        """
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "AtlasBrief",
            "type": "object",
            "properties": {
                "audience": {
                    "description": "Who the atlas is for.",
                    "type": "string",
                    "enum": list(AUDIENCES),
                    "default": cls.audience,
                },
                "target": {
                    "description": "Where the atlas is shown.",
                    "type": "string",
                    "enum": list(TARGETS),
                    "default": cls.target,
                },
                "scope": {
                    "description": "The main package, the full repository, or one area "
                    f"as {_AREA_PREFIX}<name>.",
                    "type": "string",
                    "anyOf": [{"enum": list(SCOPES)}, {"pattern": rf"^{_AREA_PREFIX}.*\S"}],
                    "default": cls.scope,
                },
                "design": {
                    "description": "A design preset or the path of a profile file; null for "
                    "the repository's own profile, else the default preset.",
                    "type": ["string", "null"],
                    "pattern": r"\S",
                    "default": cls.design,
                },
            },
            "additionalProperties": False,
        }


def load_brief(path: str | Path | None = None, *, repo_root: Path | None = None) -> AtlasBrief:
    """Load a brief.

    Without ``path``, the repository's ``.atlas-brief.json`` is used if present, else
    the default brief. Raises ``ValueError`` for a file that is missing or invalid,
    and for network (UNC) paths, which are rejected without being accessed.
    """
    data: dict | None
    if path is not None:
        source, data = str(path), read_json(path, "brief")
    else:
        source = BRIEF_FILENAME
        data = (
            None
            if repo_root is None
            else read_repo_json(resolve_local(Path(repo_root)), BRIEF_FILENAME)
        )
        if data is None:
            return AtlasBrief()
    try:
        return AtlasBrief.from_dict(data)
    except ValueError as error:
        raise ValueError(f"invalid brief {source}: {error}") from error
