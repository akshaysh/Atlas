"""Dione: validation, linting and sessions.

One place to import from for the brief, the sessions and the style linter, and
``validate_arch_spec``, which checks whether a blueprint tells the whole story and not only
whether it can be drawn. Nothing here prints, asks or exits.
"""

from __future__ import annotations

from repo_atlas.blueprint.validation import (
    ArchValidationIssue,
    ArchValidationResult,
    validate_arch_spec,
)
from repo_atlas.output.style_lint import StyleViolation, lint_artifact, lint_file
from repo_atlas.project.brief import AtlasBrief, load_brief
from repo_atlas.project.session import (
    AtlasSession,
    create_session,
    export_repo_config,
    load_session,
    refine_session,
    save_session,
)

__all__ = [
    "ArchValidationIssue",
    "ArchValidationResult",
    "AtlasBrief",
    "AtlasSession",
    "StyleViolation",
    "create_session",
    "export_repo_config",
    "lint_artifact",
    "lint_file",
    "load_brief",
    "load_session",
    "refine_session",
    "save_session",
    "validate_arch_spec",
]
