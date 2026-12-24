"""The content of the system map: named areas, and the imports between them.

This module decides what the map says and never how it looks. Every number comes
from the graph. The areas and story files only group files and add words, and
they are untrusted: whatever the graph does not back up raises ``ValueError``.
"""

from __future__ import annotations

import json
import os
import stat
import tomllib
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from repo_atlas.design import _resolve_local
from repo_atlas.models import RepoGraph

AREAS_FILENAME = ".atlas-areas.json"
STORY_FILENAME = ".atlas-story.json"

# The most that an areas file may ask for in its ``limits``. "lines" is checked but
# not applied here: it limits what a drawing shows, and not what the map says.
_LIMITS = {"areas": 9, "lines": 12}
_AREAS_PER_ROW = 4
_NAME_WORDS = 3
_ROLE_CHARS = 50
_SUBJECT_CHARS = 60
_BAND_NAME_CHARS = 60
_SENTENCE_CHARS = 200
_NOTE_CHARS = 100
_MAX_FILE_BYTES = 256 * 1024
# Windows sets this bit in the tag of everything that stands for another file.
_NAME_SURROGATE = 0x20000000
_MIN_AREAS_FOR_FOUNDATIONS = 4
_MAX_FOUNDATIONS = 3  # that are worked out here; an areas file may name more

_ENTRY_STEMS = {"__main__", "main", "cli", "app"}
_TEST_FOLDERS = {"test", "tests"}
_ENTRY_POINTS, _SHARED_FILES, _OTHER = "Entry points", "Shared files", "Other"


@dataclass(frozen=True)
class _Level:
    """Which files of an area are listed."""

    key_files_only: bool
    at_most: int | None  # None for no limit, 0 to list no files at all


# Every level of detail, from the least to the most.
_LEVELS = {
    "overview": _Level(key_files_only=True, at_most=0),
    "standard": _Level(key_files_only=True, at_most=5),
}
_EXPANDED = _Level(key_files_only=False, at_most=None)
DETAIL_LEVELS = tuple(_LEVELS)


@dataclass(frozen=True)
class MapFile:
    path: str  # relative to the scope
    lines: int


@dataclass(frozen=True)
class Area:
    name: str
    role: str
    paths: tuple[str, ...]  # relative to the scope; a folder ends in "/"
    file_count: int
    line_count: int
    files: tuple[MapFile, ...]
    more: int  # other files, not listed; 0 when the level lists none
    used_by: int  # number of other areas that import this one


@dataclass(frozen=True)
class Band:
    name: str
    note: str
    rows: tuple[tuple[str, ...], ...]  # area names, in the order they stand in

    @property
    def areas(self) -> tuple[str, ...]:
        return tuple(name for row in self.rows for name in row)


@dataclass(frozen=True)
class Connection:
    source: str
    target: str
    imports: int  # pairs of files
    drawn: bool


@dataclass(frozen=True)
class SystemMap:
    title: str
    sentence: str
    detail: str
    focus: str | None
    tangles: tuple[tuple[str, ...], ...]
    bands: tuple[Band, ...]
    foundations: tuple[str, ...]
    areas: tuple[Area, ...]
    connections: tuple[Connection, ...]
    left_out_files: int  # modules of the graph that are in no area

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "title": self.title,
            "sentence": self.sentence,
            "detail": self.detail,
            "focus": self.focus,
            "tangles": [list(tangle) for tangle in self.tangles],
            "bands": [
                {"name": band.name, "note": band.note, "areas": list(band.areas)}
                for band in self.bands
            ],
            "foundations": list(self.foundations),
            "areas": [
                {
                    "name": area.name,
                    "role": area.role,
                    "paths": list(area.paths),
                    "file_count": area.file_count,
                    "line_count": area.line_count,
                    "files": [{"path": file.path, "lines": file.lines} for file in area.files],
                    "more": area.more,
                    "used_by": area.used_by,
                }
                for area in self.areas
            ],
            "connections": [
                {
                    "source": connection.source,
                    "target": connection.target,
                    "imports": connection.imports,
                    "drawn": connection.drawn,
                }
                for connection in self.connections
            ],
            "left_out": {"files": self.left_out_files},
        }


@dataclass
class _File:
    module: str
    path: str  # relative to the scope
    lines: int
    importers: set[str] = field(default_factory=set)  # other areas that import it
    starts_flow: bool = False
    shown: bool = False  # the story asks for it


@dataclass
class _Group:
    """An area while the map is being worked out."""

    name: str
    paths: list[str]
    files: list[_File] = field(default_factory=list)
    foundation: bool = False

    @property
    def lines(self) -> int:
        return sum(file.lines for file in self.files)


@dataclass(frozen=True)
class _StoryBand:
    id: str
    name: str
    note: str


@dataclass(frozen=True)
class _Story:
    subject: str | None = None
    sentence: str = ""
    focus: str | None = None
    bands: tuple[_StoryBand, ...] = ()
    roles: dict[str, str] = field(default_factory=dict)
    band_of: dict[str, str] = field(default_factory=dict)  # area name to band id


def load_map_files(repo_root: Path | str) -> tuple[dict | None, dict | None]:
    """The areas and story files of a repository, or None for a missing one.

    Raises ``ValueError`` for a file that is a link, too large or not a JSON object.
    """
    root = Path(repo_root)
    return _load(root, AREAS_FILENAME), _load(root, STORY_FILENAME)


def build_map(
    graph: RepoGraph,
    *,
    areas: dict | None = None,
    story: dict | None = None,
    detail: str = "overview",
    expand: Iterable[str] = (),
) -> SystemMap:
    """Work out what the map of ``graph`` says.

    ``areas`` and ``story`` are the parsed files, see ``load_map_files``.
    ``detail`` names a level of ``DETAIL_LEVELS``, and ``expand`` names the areas
    that list all their files at any level. Neither changes anything but the
    files that are listed. Raises ``ValueError`` for any invalid input.
    """
    if not isinstance(detail, str) or detail not in _LEVELS:
        raise ValueError(f"unknown detail level {detail!r}; valid: {', '.join(_LEVELS)}")

    if areas is None:
        scope_name, files = _automatic_scope(graph)
        groups = _automatic_groups(files)
    else:
        scope_name, files, groups = _groups_from_file(graph, areas)
    names = [group.name for group in groups]
    told = _Story() if story is None else _read_story(story, names, files)

    expanded = _expanded_areas(expand, names)

    imports = _count_imports(graph, groups)
    users = {name: {s for s, t in imports if t == name} for name in names}
    if areas is None and len(groups) >= _MIN_AREAS_FOR_FOUNDATIONS:
        found = _automatic_foundations(groups, imports, users)
        for group in groups:
            group.foundation = group.name in found
    foundations = [group.name for group in groups if group.foundation]
    # Foundations stand below everything, so they take no part in the order.
    ranked = [name for name in names if name not in foundations]
    clusters = _clusters(ranked, imports)

    if told.bands:
        bands = _story_bands(told, ranked, foundations, clusters)
    else:
        bands = _computed_bands(clusters, imports)

    return SystemMap(
        title=scope_name if told.subject is None else told.subject,
        sentence=told.sentence,
        detail=detail,
        focus=told.focus,
        tangles=tuple(tuple(cluster) for cluster in clusters if len(cluster) > 1),
        bands=bands,
        foundations=tuple(foundations),
        areas=tuple(
            _area(
                group,
                told.roles.get(group.name, ""),
                len(users[group.name]),
                _EXPANDED if group.name in expanded else _LEVELS[detail],
            )
            for group in groups
        ),
        connections=_connections(names, imports, bands, foundations),
        left_out_files=len(graph.modules) - sum(len(group.files) for group in groups),
    )


# -- reading untrusted files -----------------------------------------------


def _load(root: Path, filename: str) -> dict | None:
    if not os.path.lexists(root / filename):
        return None
    try:
        # The root may be reached through a link, but not one to a network share.
        path = _resolve_local(root) / filename
        if _is_link(path):
            raise ValueError("it is a link")
        with path.open("rb") as file:
            content = file.read(_MAX_FILE_BYTES + 1)
        if len(content) > _MAX_FILE_BYTES:
            raise ValueError(f"it is larger than {_MAX_FILE_BYTES} bytes")
        data = json.loads(content.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"cannot read {filename}: {error}") from error
    return _object(data, filename)


def _pyproject(root: Path) -> dict:
    """The ``[project]`` table of ``pyproject.toml``, or ``{}`` if missing or unreadable."""
    path = root / "pyproject.toml"
    try:
        # As for the other files of a repository, links are not followed out of it.
        if _is_link(path) or not path.is_file():
            return {}
        with path.open("rb") as file:
            content = file.read(_MAX_FILE_BYTES + 1)
        if len(content) > _MAX_FILE_BYTES:
            return {}
        project = tomllib.loads(content.decode("utf-8-sig")).get("project")
    except (OSError, ValueError, RecursionError):
        return {}
    return project if isinstance(project, dict) else {}


def _is_link(path: Path) -> bool:
    """Whether ``path`` is a symbolic link, a junction or a hard link."""
    info = path.lstat()
    return (
        stat.S_ISLNK(info.st_mode)
        or bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)
        or stat.S_ISREG(info.st_mode)
        and info.st_nlink > 1
    )


def _object(value: object, where: str, allowed: Iterable[str] | None = None) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a JSON object")
    unknown = set() if allowed is None else set(value) - set(allowed)
    if unknown:
        raise ValueError(f"{where} has unknown keys: {', '.join(sorted(map(repr, unknown)))}")
    return value


def _list(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list")
    return value


def _text(value: object, where: str, max_chars: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string")
    if max_chars is not None and len(value) > max_chars:
        raise ValueError(f"{where} has more than {max_chars} characters")
    if not value.isprintable():
        raise ValueError(f"{where} contains characters that cannot be printed: {value!r}")
    return value


def _optional_text(data: dict, key: str, where: str, max_chars: int) -> str:
    """The text at ``key``, which may be missing or empty."""
    if data.get(key, "") == "":
        return ""
    return _text(data[key], f"{key} of {where}", max_chars)


def _name(value: object, where: str, max_chars: int | None = None) -> str:
    name = _text(value, where, max_chars)
    if len(name.split()) > _NAME_WORDS:
        raise ValueError(f"{where} has more than {_NAME_WORDS} words: {name!r}")
    return name


def _read_story(data: object, names: list[str], files: list[_File]) -> _Story:
    """Check a story against the areas, and mark the files that it shows."""
    where = STORY_FILENAME
    # "routes" is for the Flow tab, see _main_route_steps in render.py.
    data = _object(
        data, where, ("subject", "sentence", "focus", "bands", "areas", "show", "routes")
    )

    def known_area(value: object, what: str) -> str:
        if not isinstance(value, str) or value not in names:
            raise ValueError(
                f"{what} is an unknown area: {value!r}; valid: {', '.join(names) or 'none'}"
            )
        return value

    bands: dict[str, _StoryBand] = {}
    for index, item in enumerate(_list(data.get("bands", []), f"bands in {where}"), 1):
        label = f"band {index} in {where}"
        item = _object(item, label, ("id", "name", "note"))
        band_id = _text(item.get("id"), f"id of {label}")
        if band_id in bands:
            raise ValueError(f"{where} has two bands with the id {band_id!r}")
        bands[band_id] = _StoryBand(
            band_id,
            _name(item.get("name"), f"name of {label}", _BAND_NAME_CHARS),
            _optional_text(item, "note", label, _NOTE_CHARS),
        )

    roles: dict[str, str] = {}
    band_of: dict[str, str] = {}
    for index, item in enumerate(_list(data.get("areas", []), f"areas in {where}"), 1):
        item = _object(item, f"area {index} in {where}", ("name", "role", "band"))
        name = known_area(item.get("name"), f"name of area {index} in {where}")
        label = f"area {name!r} in {where}"
        if name in roles:
            raise ValueError(f"{label} is listed twice")
        roles[name] = _optional_text(item, "role", label, _ROLE_CHARS)
        if "band" in item:
            band = item["band"]
            if not isinstance(band, str) or band not in bands:
                raise ValueError(
                    f"{label} has an unknown band {band!r}; valid: {', '.join(bands) or 'none'}"
                )
            band_of[name] = band

    by_path = {file.path: file for file in files}
    for path in _list(data.get("show", []), f"show in {where}"):
        if not isinstance(path, str) or path not in by_path:
            raise ValueError(f"show in {where} has a path that matches no file: {path!r}")
        by_path[path].shown = True

    focus = data.get("focus")
    return _Story(
        subject=(
            _text(data["subject"], f"subject of {where}", _SUBJECT_CHARS)
            if "subject" in data
            else None
        ),
        sentence=_optional_text(data, "sentence", where, _SENTENCE_CHARS),
        focus=None if focus is None else known_area(focus, f"focus of {where}"),
        bands=tuple(bands.values()),
        roles=roles,
        band_of=band_of,
    )


# -- scope -----------------------------------------------------------------


def _package_folders(graph: RepoGraph) -> list[tuple[str, str]]:
    """The package and its folder, once for each module that is in a package."""
    paths = {module.path for module in graph.modules}
    found = []
    for module in graph.modules:
        if not module.package:
            continue
        parts = module.path.split("/")[:-1]
        folders = [
            "/".join(parts[: index + 1])
            for index, part in enumerate(parts)
            if part == module.package
        ]
        if folders:
            regular = (f for f in folders if f"{f}/__init__.py" in paths)
            found.append((module.package, next(regular, folders[0])))
    return found


def _files_in(graph: RepoGraph, folder: str) -> list[_File]:
    """The files below ``folder``, or all files for ""."""
    starts = {flow.module for flow in graph.flows}
    prefix = f"{folder}/" if folder else ""
    files = [
        _File(
            module.name,
            module.path.removeprefix(prefix),
            module.lines,
            starts_flow=module.name in starts,
        )
        for module in graph.modules
        if module.path.startswith(prefix)
    ]
    return sorted(files, key=lambda file: file.path)


def _repo_name(graph: RepoGraph) -> str:
    return PurePosixPath(graph.repo_root).name or "Repository"


def _is_test(path: str) -> bool:
    *folders, filename = path.split("/")
    return (
        not _TEST_FOLDERS.isdisjoint(folders)
        or filename == "conftest.py"
        or filename.startswith("test_")
        or filename.endswith("_test.py")
    )


def _automatic_scope(graph: RepoGraph) -> tuple[str, list[_File]]:
    """The largest package that is not tests, or else all files that are not."""
    # Two packages of the same name in different folders are different packages.
    counts = Counter(
        (package, folder)
        for package, folder in _package_folders(graph)
        if _TEST_FOLDERS.isdisjoint(folder.split("/"))
    )
    if counts:
        package, folder = min(counts, key=lambda key: (-counts[key], key))
        return package, _files_in(graph, folder)

    paths = [module.path for module in graph.modules if not _is_test(module.path)]
    # A folder that holds everything, such as src, would be the only area.
    folder = "/".join(os.path.commonprefix([path.split("/")[:-1] for path in paths]))
    return _repo_name(graph), [file for file in _files_in(graph, folder) if not _is_test(file.path)]


def _named_scope(graph: RepoGraph, scope: str) -> tuple[str, list[_File]]:
    """The files of a top-level package, or of a folder of the repository."""
    if scope in (".", "./"):
        return _repo_name(graph), _files_in(graph, "")
    folder = scope.removesuffix("/")
    packages = sorted({where for package, where in _package_folders(graph) if package == scope})
    if packages and folder not in packages:
        if len(packages) > 1:
            raise ValueError(
                f"scope {scope!r} in {AREAS_FILENAME} is the name of several "
                f"packages; use one of the folders: {', '.join(packages)}"
            )
        folder = packages[0]
    files = _files_in(graph, folder) if folder else []
    if not files:
        raise ValueError(
            f"scope {scope!r} in {AREAS_FILENAME} matches no package or folder " "with Python files"
        )
    return folder.rpartition("/")[2], files


# -- grouping --------------------------------------------------------------


def _automatic_groups(files: list[_File]) -> list[_Group]:
    folders: dict[str, list[_File]] = {}
    entries: list[_File] = []
    loose: list[_File] = []
    for file in files:
        folder, slash, _ = file.path.partition("/")
        if slash:
            folders.setdefault(folder, []).append(file)
        elif file.path.removesuffix(".py") in _ENTRY_STEMS:
            entries.append(file)
        elif file.path != "__init__.py":
            loose.append(file)

    taken = {_ENTRY_POINTS, _SHARED_FILES, _OTHER}

    def unique(name: str) -> str:
        """``name``, or a numbered one if a folder is called like a joined area."""
        candidate, number = name, 2
        while candidate in taken:
            candidate, number = f"{name} {number}", number + 1
        taken.add(candidate)
        return candidate

    groups = []
    if entries:
        groups.append(_Group(_ENTRY_POINTS, [file.path for file in entries], entries))
    for folder, members in sorted(folders.items()):
        groups.append(_Group(unique(folder), [f"{folder}/"], members))
    if folders and loose:
        groups.append(_Group(_SHARED_FILES, [file.path for file in loose], loose))
    elif loose:
        groups.extend(_Group(file.path, [file.path], [file]) for file in loose)

    if len(groups) <= _LIMITS["areas"]:
        return groups
    by_lines = sorted(groups, key=lambda g: (g.name != _ENTRY_POINTS, -g.lines, g.name))
    kept = {group.name for group in by_lines[: _LIMITS["areas"] - 1]}
    rest = [group for group in groups if group.name not in kept]
    return [group for group in groups if group.name in kept] + [
        _Group(
            _OTHER,
            [path for group in rest for path in group.paths],
            [file for group in rest for file in group.files],
        )
    ]


def _groups_from_file(graph: RepoGraph, data: object) -> tuple[str, list[_File], list[_Group]]:
    where = AREAS_FILENAME
    data = _object(data, where, ("scope", "limits", "areas"))
    scope_name, files = _named_scope(graph, _text(data.get("scope"), f"scope in {where}"))

    limits = dict(_LIMITS)
    given = _object(data.get("limits", {}), f"limits in {where}", _LIMITS)
    for key, value in given.items():
        if type(value) is not int or not 1 <= value <= _LIMITS[key]:
            raise ValueError(
                f"limit {key!r} in {where} must be a whole number "
                f"from 1 to {_LIMITS[key]}: {value!r}"
            )
        limits[key] = value

    items = _list(data.get("areas"), f"areas in {where}")
    if len(items) > limits["areas"]:
        raise ValueError(
            f"{where} has {len(items)} areas, more than the limit of {limits['areas']}"
        )
    groups: dict[str, _Group] = {}
    owners: dict[str, _Group] = {}
    for index, item in enumerate(items, 1):
        item = _object(item, f"area {index} in {where}", ("name", "paths", "foundation"))
        name = _name(item.get("name"), f"name of area {index} in {where}")
        label = f"area {name!r} in {where}"
        if name in groups:
            raise ValueError(f"{label} is listed twice")
        foundation = item.get("foundation", False)
        if not isinstance(foundation, bool):
            raise ValueError(f"foundation of {label} must be true or false: {foundation!r}")
        group = groups[name] = _Group(name, [], foundation=foundation)
        for path in _list(item.get("paths"), f"paths of {label}"):
            path = _text(path, f"a path of {label}")
            if path in owners:
                raise ValueError(
                    f"path {path!r} in {where} is listed twice: in area "
                    f"{owners[path].name!r} and in area {name!r}"
                )
            if not any(_matches(path, file.path) for file in files):
                raise ValueError(
                    f"path {path!r} of {label} matches no file in the scope "
                    "(a folder ends in '/')"
                )
            owners[path] = group
            group.paths.append(path)

    for file in files:
        matching = [path for path in owners if _matches(path, file.path)]
        if matching:
            owners[max(matching, key=len)].files.append(file)
        elif file.path != "__init__.py":
            raise ValueError(f"file {file.path!r} is in no area of {where}")
    for group in groups.values():
        if not group.files:
            raise ValueError(f"area {group.name!r} in {where} has no files")
    return scope_name, files, list(groups.values())


def _matches(path: str, file: str) -> bool:
    return file.startswith(path) if path.endswith("/") else file == path


# -- relations between areas -----------------------------------------------


def _count_imports(graph: RepoGraph, groups: list[_Group]) -> dict[tuple[str, str], int]:
    """Imports for each ordered pair of areas; also notes who imports each file."""
    located = {file.module: (group.name, file) for group in groups for file in group.files}
    imports: Counter[tuple[str, str]] = Counter()
    for source, target in {(d.source, d.target) for d in graph.dependencies}:
        if source in located and target in located:
            user, (used, file) = located[source][0], located[target]
            if user != used:
                imports[user, used] += 1
                file.importers.add(user)
    return dict(imports)


def _automatic_foundations(
    groups: list[_Group], imports: Collection[tuple[str, str]], users: dict[str, set[str]]
) -> list[str]:
    """The few areas that most others use and that use few others themselves.

    Where everything imports everything, wide use alone would make nearly every area a
    foundation, and no connection between them would be drawn.
    """
    names = [group.name for group in groups if group.name != _ENTRY_POINTS]
    others = len(groups) - 1
    uses = Counter(source for source, _ in imports)
    # The area that brings the others together, the one that is used least on a tie.
    lead = max(names, key=lambda name: (uses[name], -len(users[name])))
    found = [
        name
        for name in names
        if name != lead and 3 * len(users[name]) >= 2 * others and 2 * uses[name] <= others
    ]
    found.sort(key=lambda name: (uses[name] - len(users[name]), uses[name], name))
    return found[: min(_MAX_FOUNDATIONS, len(names) // 3)]


def _clusters(names: list[str], imports: Collection[tuple[str, str]]) -> list[list[str]]:
    """Split ``names`` into tangles and single areas, in the order of ``names``."""
    reach = {}
    for start in names:
        reached: set[str] = set()
        pending = [start]
        while pending:
            area = pending.pop()
            new = {t for s, t in imports if s == area and t in names} - reached
            reached |= new
            pending.extend(new)
        reach[start] = reached

    clusters: list[list[str]] = []
    for name in names:
        for cluster in clusters:
            if name in reach[cluster[0]] and cluster[0] in reach[name]:
                cluster.append(name)
                break
        else:
            clusters.append([name])
    return clusters


def _rows(names: Collection[str], clusters: list[list[str]]) -> tuple[tuple[str, ...], ...]:
    """Lay ``names`` out in rows, with the members of a tangle side by side."""
    blocks: list[list[str]] = []
    for cluster in clusters:
        members = [name for name in cluster if name in names]
        # Only a tangle that is too long for any row is split.
        blocks.extend(
            members[start : start + _AREAS_PER_ROW]
            for start in range(0, len(members), _AREAS_PER_ROW)
        )
    rows: list[list[str]] = []
    for block in blocks:
        for row in rows:
            if len(row) + len(block) <= _AREAS_PER_ROW:
                row.extend(block)
                break
        else:
            rows.append(list(block))
    return tuple(tuple(row) for row in rows)


def _computed_bands(
    clusters: list[list[str]], imports: Collection[tuple[str, str]]
) -> tuple[Band, ...]:
    """Bands by use alone. A foundation has no band, so its own imports do not count."""
    cluster_of = {name: index for index, cluster in enumerate(clusters) for name in cluster}
    users: dict[int, set[int]] = {index: set() for index in range(len(clusters))}
    for source, target in imports:
        if source in cluster_of and target in cluster_of:
            users[cluster_of[target]].add(cluster_of[source])
    for index, using in users.items():
        using.discard(index)

    depths: dict[int, int] = {}
    while len(depths) < len(clusters):  # tangles are merged, so there are no cycles
        for index, using in users.items():
            if index not in depths and using <= depths.keys():
                depths[index] = max((depths[user] + 1 for user in using), default=0)

    bands = []
    for depth in range(max(depths.values(), default=-1) + 1):
        names = [name for name, index in cluster_of.items() if depths[index] == depth]
        bands.append(
            Band("Entry" if depth == 0 else f"Level {depth + 1}", "", _rows(names, clusters))
        )
    return tuple(bands)


def _story_bands(
    story: _Story, ranked: list[str], foundations: list[str], clusters: list[list[str]]
) -> tuple[Band, ...]:
    """The bands of the story that have areas.

    Foundations stand at the bottom, whichever band the story gives them. A band
    of nothing but foundations comes last and keeps them, so that the name and
    note that the story has for them are not lost.
    """
    for name in ranked:
        if name not in story.band_of:
            raise ValueError(f"area {name!r} has no band in {STORY_FILENAME}")
    upper, bottom = [], []
    for band in story.bands:
        members = [name for name, band_id in story.band_of.items() if band_id == band.id]
        own = [name for name in ranked if name in members]
        if own:
            upper.append(Band(band.name, band.note, _rows(own, clusters)))
        elif members:
            own = [name for name in foundations if name in members]
            bottom.append(Band(band.name, band.note, _rows(own, [[name] for name in own])))
    return (*upper, *bottom)


def _connections(
    names: list[str],
    imports: dict[tuple[str, str], int],
    bands: Iterable[Band],
    foundations: list[str],
) -> tuple[Connection, ...]:
    rows = [row for band in bands for row in band.rows]
    place = {
        name: (index, column)
        for index, row in enumerate(rows)
        for column, name in enumerate(row)
        if name not in foundations
    }

    def drawn(source: str, target: str) -> bool:
        if source not in place or target not in place:
            return False
        (row, column), (target_row, target_column) = place[source], place[target]
        return target_row == row + 1 or (target_row == row and abs(target_column - column) == 1)

    return tuple(
        Connection(source, target, imports[source, target], drawn(source, target))
        for source in names
        for target in names
        if (source, target) in imports
    )


# -- detail ----------------------------------------------------------------


def _expanded_areas(expand: object, names: list[str]) -> set[str]:
    """The areas to open up; a single name may stand without a list."""
    valid = f"valid: {', '.join(names) or 'none'}"
    if isinstance(expand, str):
        expand = (expand,)
    elif not isinstance(expand, Iterable):
        raise ValueError(f"expand must be a list of area names, not {expand!r}; {valid}")
    expanded = set()
    for name in expand:
        if not isinstance(name, str) or name not in names:
            raise ValueError(f"cannot expand unknown area {name!r}; {valid}")
        expanded.add(name)
    return expanded


def _area(group: _Group, role: str, used_by: int, level: _Level) -> Area:
    listable = sorted(
        (file for file in group.files if file.path.rpartition("/")[2] != "__init__.py"),
        key=lambda file: (-len(file.importers), file.path),
    )
    listed = [
        file
        for file in listable
        if not level.key_files_only or file.importers or file.starts_flow or file.shown
    ]
    if level.at_most is not None:
        # Files that the story shows are never cut, so they take their places first.
        room = max(level.at_most - sum(file.shown for file in listed), 0)
        others = [file.path for file in listed if not file.shown][:room]
        listed = [file for file in listed if file.shown or file.path in others]
    if level.at_most == 0:
        listed = []
    return Area(
        name=group.name,
        role=role,
        paths=tuple(group.paths),
        file_count=len(group.files),
        line_count=group.lines,
        files=tuple(MapFile(file.path, file.lines) for file in listed),
        more=0 if level.at_most == 0 else len(listable) - len(listed),
        used_by=used_by,
    )
