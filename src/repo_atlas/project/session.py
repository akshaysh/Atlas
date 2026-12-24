"""Sessions: a brief, declarative overrides and the feedback that led to them.

A session never holds rendered output, and only says how to present what the
analyzer finds. Sessions are immutable: refining one returns a new session.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from repo_atlas.analysis.system_map import STORY_FILENAME
from repo_atlas.common.checks import (
    SENTENCE_CHARS,
    SUBJECT_CHARS,
    as_list,
    as_name,
    as_object,
    as_text,
    json_copy,
)
from repo_atlas.common.files import read_json, read_repo_json, resolve_local, write_json
from repo_atlas.project.brief import BRIEF_FILENAME, AtlasBrief

MAIN_ROUTE = "Main route"

# -- validation ------------------------------------------------------------


def _keys(cls: type) -> list[str]:
    return [item.name for item in fields(cls)]


def _complete(data: object, where: str, cls: type) -> dict:
    """``data`` if it has only fields of ``cls``, and all that cannot be left out."""
    data = as_object(data, where, _keys(cls))
    optional = {"overrides", "revisions"}
    missing = [key for key in _keys(cls) if key not in data and key not in optional]
    if missing:
        raise ValueError(f"{where} has no {', '.join(missing)}")
    return data


def _items(value: object, where: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{where} must be a list")
    return value


def _renames(value: object) -> tuple[tuple[str, str], ...]:
    pairs = list(value.items()) if isinstance(value, dict) else _items(value, "rename_areas")
    renames: dict[str, str] = {}
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("rename_areas must map old names to new names")
        old = as_text(pair[0], "old name in rename_areas")
        if old in renames:
            raise ValueError(f"rename_areas has {old!r} twice")
        renames[old] = as_name(pair[1], f"new name of {old!r} in rename_areas")
    return tuple(sorted(renames.items()))


def _step(value: object) -> dict[str, str]:
    step = as_object(value, "step in main_route_steps")
    if not step:
        raise ValueError("step in main_route_steps must not be empty")
    return {
        as_text(key, "key of a step in main_route_steps"): as_text(
            text, f"{key} of a step in main_route_steps"
        )
        for key, text in step.items()
    }


def _check_utc(value: object) -> None:
    try:
        valid = isinstance(value, str) and datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError(f"created_at_utc must be an ISO 8601 time in UTC: {value!r}")


# -- model -----------------------------------------------------------------


@dataclass(frozen=True)
class SessionOverrides:
    """Changes to the presentation. Raises ``ValueError`` for an invalid value.

    ``rename_areas`` may be given as a dict, and is kept as sorted (old, new) pairs.
    """

    exclude_paths: tuple[str, ...] = ()
    rename_areas: dict[str, str] | tuple[tuple[str, str], ...] = ()
    focus_area: str | None = None
    title: str | None = None
    sentence: str | None = None
    main_route_steps: tuple[dict[str, str], ...] = ()

    def __post_init__(self) -> None:
        set_field = object.__setattr__  # the dataclass is frozen
        set_field(
            self,
            "exclude_paths",
            tuple(
                as_text(path, "path in exclude_paths")
                for path in _items(self.exclude_paths, "exclude_paths")
            ),
        )
        set_field(self, "rename_areas", _renames(self.rename_areas))
        set_field(
            self,
            "main_route_steps",
            tuple(_step(step) for step in _items(self.main_route_steps, "main_route_steps")),
        )
        # The limits are those of the story file, which these texts are exported to.
        for key, limit in (
            ("focus_area", None),
            ("title", SUBJECT_CHARS),
            ("sentence", SENTENCE_CHARS),
        ):
            value = getattr(self, key)
            if value is not None:
                as_text(value, key, limit)

    @classmethod
    def from_dict(cls, data: dict) -> SessionOverrides:
        return cls(**as_object(data, "overrides", _keys(cls)))

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "exclude_paths": list(self.exclude_paths),
            "rename_areas": dict(self.rename_areas),
            "focus_area": self.focus_area,
            "title": self.title,
            "sentence": self.sentence,
            "main_route_steps": [dict(step) for step in self.main_route_steps],
        }


@dataclass(frozen=True)
class SessionRevision:
    rev_id: str
    created_at_utc: str  # ISO 8601
    feedback: str
    patch: dict  # the "brief" and "overrides" patches that were applied
    artifact_hashes: dict[str, str]

    def __post_init__(self) -> None:
        as_text(self.rev_id, "rev_id")
        _check_utc(self.created_at_utc)
        if not isinstance(self.feedback, str):
            raise ValueError("feedback must be a string")
        object.__setattr__(self, "patch", json_copy(self.patch, "patch"))
        hashes = json_copy(self.artifact_hashes, "artifact_hashes")
        for name, value in hashes.items():
            as_text(value, f"hash of {name!r} in artifact_hashes")
        object.__setattr__(self, "artifact_hashes", hashes)

    @classmethod
    def from_dict(cls, data: dict) -> SessionRevision:
        return cls(**_complete(data, "revision", cls))

    def to_dict(self) -> dict:
        return {
            "rev_id": self.rev_id,
            "created_at_utc": self.created_at_utc,
            "feedback": self.feedback,
            "patch": json_copy(self.patch, "patch"),
            "artifact_hashes": dict(self.artifact_hashes),
        }


@dataclass(frozen=True)
class AtlasSession:
    session_id: str
    repo_root: str
    brief: AtlasBrief
    overrides: SessionOverrides = SessionOverrides()
    revisions: tuple[SessionRevision, ...] = ()  # oldest first: rev-1, rev-2, ...

    def __post_init__(self) -> None:
        as_text(self.session_id, "session_id")
        if not isinstance(self.repo_root, str) or not self.repo_root:
            raise ValueError("repo_root must be a non-empty string")
        if not isinstance(self.brief, AtlasBrief):
            raise ValueError("brief must be an AtlasBrief")
        if not isinstance(self.overrides, SessionOverrides):
            raise ValueError("overrides must be a SessionOverrides")
        revisions = tuple(_items(self.revisions, "revisions"))
        for number, revision in enumerate(revisions, 1):
            if not isinstance(revision, SessionRevision):
                raise ValueError("revisions must hold SessionRevision objects")
            if revision.rev_id != f"rev-{number}":
                raise ValueError(
                    f"revision {number} must have the id 'rev-{number}', "
                    f"not {revision.rev_id!r}"
                )
        object.__setattr__(self, "revisions", revisions)

    @classmethod
    def from_dict(cls, data: dict) -> AtlasSession:
        data = _complete(data, "session", cls)
        return cls(
            session_id=data["session_id"],
            repo_root=data["repo_root"],
            brief=AtlasBrief.from_dict(data["brief"]),
            overrides=SessionOverrides.from_dict(data.get("overrides", {})),
            revisions=tuple(
                SessionRevision.from_dict(item)
                for item in as_list(data.get("revisions", []), "revisions")
            ),
        )

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "session_id": self.session_id,
            "repo_root": self.repo_root,
            "brief": self.brief.to_dict(),
            "overrides": self.overrides.to_dict(),
            "revisions": [revision.to_dict() for revision in self.revisions],
        }


# -- operations ------------------------------------------------------------


def create_session(
    repo_root: Path, *, brief: AtlasBrief | None = None, session_id: str | None = None
) -> AtlasSession:
    """A session without revisions.

    This reads no files: pass ``load_brief(repo_root=...)`` to start from the
    repository's own brief. The default is the default brief and a random id.
    """
    return AtlasSession(
        session_id=uuid.uuid4().hex if session_id is None else session_id,
        repo_root=str(Path(repo_root).absolute()),
        brief=AtlasBrief() if brief is None else brief,
    )


def refine_session(
    session: AtlasSession,
    *,
    feedback: str,
    brief_patch: dict | None = None,
    overrides_patch: dict | None = None,
    artifact_hashes: dict[str, str] | None = None,
) -> AtlasSession:
    """A new session with the patches applied and one more revision.

    Each key of a patch replaces the whole value of that field, and the other
    fields stay as they are. Raises ``ValueError`` if the result is invalid.
    """
    patch = {
        "brief": as_object(
            {} if brief_patch is None else brief_patch, "brief_patch", _keys(AtlasBrief)
        ),
        "overrides": as_object(
            {} if overrides_patch is None else overrides_patch,
            "overrides_patch",
            _keys(SessionOverrides),
        ),
    }
    revision = SessionRevision(
        rev_id=f"rev-{len(session.revisions) + 1}",
        created_at_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        feedback=feedback,
        patch=patch,
        artifact_hashes={} if artifact_hashes is None else artifact_hashes,
    )
    return replace(
        session,
        brief=replace(session.brief, **patch["brief"]),
        overrides=replace(session.overrides, **patch["overrides"]),
        revisions=(*session.revisions, revision),
    )


def save_session(session: AtlasSession, path: Path) -> Path:
    """Write the session as JSON, replacing the file at ``path``, and return ``path``."""
    path = Path(path)
    write_json(resolve_local(path), session.to_dict())
    return path


def load_session(path: Path) -> AtlasSession:
    """Read a saved session. Raises ``ValueError`` if it is missing or invalid."""
    data = read_json(path, "session")
    try:
        return AtlasSession.from_dict(data)
    except ValueError as error:
        raise ValueError(f"invalid session {path}: {error}") from error


def export_repo_config(session: AtlasSession, target_dir: Path) -> list[Path]:
    """Write the session's choices as repository settings and return the files written.

    The story file is only written if the session has a title, a sentence or steps of
    the main route. What an existing story file says about anything else is kept;
    ``ValueError`` is raised before anything is written if it cannot be read.
    """
    target_dir = Path(target_dir)
    folder = resolve_local(target_dir)
    contents = {BRIEF_FILENAME: session.brief.to_dict()}
    overrides = session.overrides
    if overrides.title is not None or overrides.sentence is not None or overrides.main_route_steps:
        contents[STORY_FILENAME] = _story(overrides, read_repo_json(folder, STORY_FILENAME) or {})
    for name, data in contents.items():
        write_json(folder / name, data)
    return [target_dir / name for name in contents]


def _story(overrides: SessionOverrides, story: dict) -> dict:
    """``story`` with the overrides applied, in the format that ``build_map`` reads."""
    story = dict(story)
    if overrides.title is not None:
        story["subject"] = overrides.title
    if overrides.sentence is not None:
        story["sentence"] = overrides.sentence
    if overrides.main_route_steps:
        others = [
            route
            for route in as_list(story.get("routes", []), f"routes in {STORY_FILENAME}")
            if not (isinstance(route, dict) and route.get("title") == MAIN_ROUTE)
        ]
        story.pop("main_route", None)  # another way to give the steps, which would win
        steps = [dict(step) for step in overrides.main_route_steps]
        story["routes"] = [{"title": MAIN_ROUTE, "steps": steps}, *others]
    return story
