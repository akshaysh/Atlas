"""What changed in the architecture of a repository between two Git refs.

``diff_repo_refs`` compares two commits, or a commit with the working tree. The commits are
read with ``git archive`` into a temporary folder, so neither the working tree nor the index of
the repository is ever touched. ``render_diff_markdown`` and ``render_diff_html`` write the
result down.

Refs, names and paths are untrusted: refs are checked before Git sees them, and everything is
escaped for the format that it is written into. Nothing here prints, asks or exits.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from repo_atlas.analysis.analyzer import analyze_repo
from repo_atlas.analysis.models import RepoGraph
from repo_atlas.analysis.system_map import (
    AREAS_FILENAME,
    SystemMap,
    _automatic_scope,
    _File,
    _matches,
    _named_scope,
    build_map,
)
from repo_atlas.analysis.views import _is_test_or_doc, _locate_areas, _plain
from repo_atlas.blueprint.spec import ARCH_FILENAME
from repo_atlas.common.checks import as_text, check_choice
from repo_atlas.common.files import read_repo_json
from repo_atlas.common.text import escape_text
from repo_atlas.output.design import DesignProfile, render_tokens_css
from repo_atlas.output.html_report import _CSS, _MARK, _row, _table
from repo_atlas.output.markdown import _ids, _label, _md
from repo_atlas.project.brief import SCOPES

WORKTREE = "WORKTREE"  # the head ref that is shown for the working tree

# All that the analysis reads, besides Python files.
_CONFIG_FILES = {".gitignore", "pyproject.toml", AREAS_FILENAME, ARCH_FILENAME}
# Set while a Git hook runs, these would lead Git to another repository or index.
_GIT_LOCATION = {"GIT_COMMON_DIR", "GIT_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE"}
_MAX_ERROR_CHARS = 500
_MAX_MARKDOWN_ROWS = 50  # of each table, as the comments of a pull request have a limit


@dataclass(frozen=True)
class AreaDelta:
    """The size of an area that is in both snapshots."""

    name: str
    base_files: int
    head_files: int
    base_lines: int
    head_lines: int


@dataclass(frozen=True)
class ArchDiff:
    """The changes from ``base_ref`` to ``head_ref``, each of them sorted."""

    base_ref: str
    head_ref: str
    areas_added: tuple[str, ...]
    areas_removed: tuple[str, ...]
    areas_changed: tuple[AreaDelta, ...]  # with another number of files or lines
    modules_added: tuple[str, ...]
    modules_removed: tuple[str, ...]
    area_edges_added: tuple[tuple[str, str], ...]  # the area that imports, the imported one
    area_edges_removed: tuple[tuple[str, str], ...]
    cycles_added: tuple[tuple[str, ...], ...]  # names of modules
    cycles_removed: tuple[tuple[str, ...], ...]
    unmapped_files: tuple[str, ...]  # of the head, relative to the repository

    @property
    def has_new_cycles(self) -> bool:
        return bool(self.cycles_added)

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        plain = _plain(asdict(self))
        assert isinstance(plain, dict)
        return plain


def diff_repo_refs(
    repo_root: Path, base_ref: str, head_ref: str | None = None, *, scope: str = "package"
) -> ArchDiff:
    """Compare the architecture at ``base_ref`` with that at ``head_ref``.

    Without ``head_ref``, the working tree as it is now is the head, with its untracked files.
    Unless ``scope`` is "full-repo", tests and docs that are not on the map are left out. Each
    side has the areas of its own ``.atlas-areas.json``, if any. A file that is in none of them
    is no error here: ``unmapped_files`` has those of the head. If there is only a blueprint,
    they are the files of the areas that it does not mention.

    A cycle is a whole group of modules that import each other, so one that grows or shrinks
    counts as removed and as added. As ``git archive`` does, commits leave out submodules and
    whatever ``.gitattributes`` marks as ``export-ignore``.

    Raises ``ValueError`` for an invalid ref, scope or areas file, and ``OSError`` if the
    repository cannot be read or Git is not installed.
    """
    _check_ref("base ref", base_ref)
    if head_ref is not None:
        _check_ref("head ref", head_ref)
    check_choice("scope", scope, SCOPES)
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {repo_root}")

    with tempfile.TemporaryDirectory(prefix="atlas-diff-") as temporary:
        folder = Path(temporary).resolve()
        base = _read_snapshot(_extract_ref(root, base_ref, folder / "base"), base_ref, scope)
        if head_ref is None:
            head_ref = WORKTREE
        else:
            root = _extract_ref(root, head_ref, folder / "head")
        head = _read_snapshot(root, head_ref, scope)

    return ArchDiff(
        base_ref=base_ref,
        head_ref=head_ref,
        areas_added=_only_in(head.areas, base.areas),
        areas_removed=_only_in(base.areas, head.areas),
        areas_changed=tuple(
            AreaDelta(
                name,
                base_files=base.areas[name][0],
                head_files=head.areas[name][0],
                base_lines=base.areas[name][1],
                head_lines=head.areas[name][1],
            )
            for name in sorted(base.areas.keys() & head.areas.keys())
            if base.areas[name] != head.areas[name]
        ),
        modules_added=_only_in(head.modules, base.modules),
        modules_removed=_only_in(base.modules, head.modules),
        area_edges_added=_only_in(head.edges, base.edges),
        area_edges_removed=_only_in(base.edges, head.edges),
        cycles_added=_only_in(head.cycles, base.cycles),
        cycles_removed=_only_in(base.cycles, head.cycles),
        unmapped_files=head.unmapped,
    )


def _only_in[Item: (str, tuple[str, str], tuple[str, ...])](
    these: Iterable[Item], others: Iterable[Item]
) -> tuple[Item, ...]:
    return tuple(sorted(set(these) - set(others)))


# -- reading a commit ------------------------------------------------------


def _check_ref(what: str, ref: object) -> None:
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError(f"{what} must be a non-empty string")
    if ref.startswith("-"):  # Git would take it for an option
        raise ValueError(f"{what} must not start with '-': {ref!r}")


def _find_git() -> str:
    """The full path of Git.

    Not left to Windows, which would look in the current directory, maybe that of the
    repository, before anywhere else.
    """
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(folder) and (found := shutil.which(os.path.join(folder, "git"))):
            return found
    raise FileNotFoundError("git is not in PATH")


def _extract_ref(repo: Path, ref: str, target: Path) -> Path:
    """Write what the analysis needs of ``ref`` into the new folder ``target``."""
    _check_ref("ref", ref)
    target.mkdir()
    with tempfile.TemporaryFile() as archive:
        done = subprocess.run(
            [_find_git(), "archive", "--format=tar", ref],
            cwd=repo,
            env={key: value for key, value in os.environ.items() if key not in _GIT_LOCATION},
            stdin=subprocess.DEVNULL,
            stdout=archive,
            stderr=subprocess.PIPE,
            check=False,
        )
        if done.returncode:
            detail = done.stderr.decode("utf-8", errors="replace").strip()[:_MAX_ERROR_CHARS]
            raise ValueError(f"git cannot read {ref!r}: {detail or 'unknown error'}")
        archive.seek(0)
        try:
            with tarfile.open(fileobj=archive, mode="r:") as tar:
                _extract_sources(tar, target)
        except tarfile.TarError as error:
            raise ValueError(f"cannot read the archive of {ref!r}: {error}") from error
    return target


def _extract_sources(tar: tarfile.TarFile, target: Path) -> None:
    """Write the files that the analysis reads, and no links, into ``target``.

    Raises ``ValueError`` for any member whose path leads out of ``target``.
    """
    for member in tar:
        path = Path(os.path.abspath(target / member.name))
        if not path.is_relative_to(target):
            raise ValueError(f"unsafe path in the archive: {member.name!r}")
        is_source = path.suffix == ".py" and (member.isfile() or member.issym())
        if not is_source and not (member.isfile() and path.name in _CONFIG_FILES):
            continue
        try:
            # A link to another file of the archive is read as that file, as the analysis
            # of a working tree does. Any other one leads nowhere.
            content = tar.extractfile(member)
        except (KeyError, RecursionError):
            continue
        if content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with content, path.open("wb") as file:
                shutil.copyfileobj(content, file)


# -- one side of the comparison --------------------------------------------


@dataclass(frozen=True)
class _Snapshot:
    areas: dict[str, tuple[int, int]]  # number of files and lines by name
    edges: frozenset[tuple[str, str]]
    modules: frozenset[str]
    cycles: frozenset[tuple[str, ...]]
    unmapped: tuple[str, ...]


def _read_snapshot(root: Path, ref: str, scope: str) -> _Snapshot:
    graph = analyze_repo(root)
    try:
        declared = read_repo_json(root, AREAS_FILENAME)
        blueprint = read_repo_json(root, ARCH_FILENAME)
        files = _scope_files(graph, declared)
        system_map, area_of = _map_areas(graph, declared, files)
    except ValueError as error:
        raise ValueError(f"cannot map the areas of {ref}: {error}") from error

    covered = {
        module.name: module.path
        for module in graph.modules
        if scope == "full-repo" or module.name in area_of or not _is_test_or_doc(module.path)
    }
    areas = () if system_map is None else system_map.areas
    connections = () if system_map is None else system_map.connections
    names = _declared_names(system_map, declared, blueprint)
    # Like the map, do not ask for an area for the __init__.py of the scope itself.
    exempt = {file.module for file in files if file.path == "__init__.py"}
    return _Snapshot(
        areas={area.name: (area.file_count, area.line_count) for area in areas},
        edges=frozenset((c.source, c.target) for c in connections),
        modules=frozenset(covered),
        cycles=frozenset(
            _canonical_cycle(cycle)
            for cycle in graph.cycles
            if any(name in covered for name in cycle)
        ),
        unmapped=(
            ()
            if names is None
            else tuple(
                sorted(
                    path
                    for name, path in covered.items()
                    if area_of.get(name) not in names and name not in exempt
                )
            )
        ),
    )


def _canonical_cycle(cycle: tuple[str, ...]) -> tuple[str, ...]:
    """``cycle`` rotated to start at its first name in the alphabet."""
    if not cycle:
        return cycle
    start = cycle.index(min(cycle))
    return cycle[start:] + cycle[:start]


def _scope_files(graph: RepoGraph, declared: dict | None) -> list[_File]:
    """The files that the map is about, with paths relative to its scope."""
    if declared is None:
        return _automatic_scope(graph)[1]
    return _named_scope(graph, as_text(declared.get("scope"), f"scope in {AREAS_FILENAME}"))[1]


def _map_areas(
    graph: RepoGraph, declared: dict | None, files: list[_File]
) -> tuple[SystemMap | None, dict[str, str]]:
    """The map, or None without any area, and the area of each module on it.

    ``build_map`` rejects an areas file that does not fit the code exactly. A commit under
    review may well have one, so it only gets the files and areas that do belong together.
    """
    if declared is not None:
        items = declared.get("areas")
        listed = [path for item in _items(items) for path in _texts(item.get("paths"))]
        owner_of = {
            file.module: max(matching, key=len)
            for file in files
            if (matching := [path for path in listed if _matches(path, file.path)])
        }
        if isinstance(items, list):
            items = [
                kept
                for item in items
                if (kept := _without_stale_paths(item, files, set(owner_of.values()))) is not None
            ]
            if not items:
                return None, {}
        # If nothing fits, what is left is malformed, and the error should say so.
        left_out = {file.module for file in files if owner_of and file.module not in owner_of}
        # Fixed here, as the package may not be found without the files that are left out.
        declared = {**declared, "scope": _scope_folder(graph, files), "areas": items}
        graph = replace(graph, modules=tuple(m for m in graph.modules if m.name not in left_out))
    system_map = build_map(graph, areas=declared)
    return system_map, _locate_areas(graph, system_map)


def _items(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _texts(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _without_stale_paths(item: object, files: list[_File], used: set[str]) -> object:
    """An area of the areas file with only the paths that exist, or None if it has no files.

    Whatever is malformed stays as it is, for ``build_map`` to reject.
    """
    if not isinstance(item, dict) or not isinstance(item.get("paths"), list):
        return item
    paths = item["paths"]
    if len(_texts(paths)) < len(paths):
        return item
    if used.isdisjoint(paths):
        return None
    return {**item, "paths": [p for p in paths if any(_matches(p, file.path) for file in files)]}


def _scope_folder(graph: RepoGraph, files: list[_File]) -> str:
    """The folder that the paths of ``files`` are relative to, as an areas file names it."""
    paths = {module.name: module.path for module in graph.modules}
    # The slash at the end tells it from a package of that name.
    return paths[files[0].module].removesuffix(files[0].path) or "." if files else "."


def _declared_names(
    system_map: SystemMap | None, declared: dict | None, blueprint: dict | None
) -> set[str] | None:
    """The areas that the repository declares, or None if it does not declare any.

    Without an areas file, they are those of the nodes in the blueprint. It may leave out the
    foundations, as ``validate_arch_spec`` lets it.
    """
    if declared is not None:
        return set() if system_map is None else {area.name for area in system_map.areas}
    names = set(_texts([node.get("area") for node in _items((blueprint or {}).get("nodes"))]))
    if not names or system_map is None:
        return None
    return names | set(system_map.foundations)


# -- rendering -------------------------------------------------------------


@dataclass(frozen=True)
class _Section:
    """A table of the report, in plain text."""

    title: str
    headings: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _sections(diff: ArchDiff) -> list[_Section]:
    """The tables that have something to say."""
    edges = [(*edge, "added") for edge in diff.area_edges_added]
    edges += [(*edge, "removed") for edge in diff.area_edges_removed]
    cycles = [(", ".join(cycle), "introduced") for cycle in diff.cycles_added]
    cycles += [(", ".join(cycle), "resolved") for cycle in diff.cycles_removed]
    areas = [(name, "added", "", "") for name in diff.areas_added]
    areas += [(name, "removed", "", "") for name in diff.areas_removed]
    areas += [
        (
            area.name,
            "changed",
            _numbers(area.base_files, area.head_files),
            _numbers(area.base_lines, area.head_lines),
        )
        for area in diff.areas_changed
    ]
    modules = [(name, "added") for name in diff.modules_added]
    modules += [(name, "removed") for name in diff.modules_removed]
    sections = [
        _Section("Import cycles", ("Modules", "Change"), tuple(cycles)),
        _Section("Areas", ("Area", "Change", "Files", "Lines"), tuple(areas)),
        _Section("Cross-area imports", ("From", "To", "Change"), tuple(edges)),
        _Section("Modules", ("Module", "Change"), tuple(modules)),
        _Section("Unmapped files", ("File",), tuple((path,) for path in diff.unmapped_files)),
    ]
    return [section for section in sections if section.rows]


def _numbers(base: int, head: int) -> str:
    return str(head) if base == head else f"{base} → {head} ({head - base:+d})"


def _counts(diff: ArchDiff) -> list[tuple[str, int, int]]:
    """What was compared, and how many of it were added and removed."""
    return [
        ("Areas", len(diff.areas_added), len(diff.areas_removed)),
        ("Modules", len(diff.modules_added), len(diff.modules_removed)),
        ("Cross-area imports", len(diff.area_edges_added), len(diff.area_edges_removed)),
        ("Import cycles", len(diff.cycles_added), len(diff.cycles_removed)),
    ]


def _render_delta_mermaid(diff: ArchDiff) -> str:
    """The areas and the imports between them that were added or removed."""
    lines = ["flowchart LR"]
    changes = dict.fromkeys(diff.areas_added, "added")
    changes |= dict.fromkeys(diff.areas_removed, "removed")
    edges = [(edge, "added") for edge in diff.area_edges_added]
    edges += [(edge, "removed") for edge in diff.area_edges_removed]
    node_ids = _ids("a", [*changes, *(name for edge, _ in edges for name in edge)])
    if not node_ids:
        return "\n".join([*lines, '    empty["No areas or imports between them changed"]'])

    for name, node in node_ids.items():
        label = f"{name} ({changes[name]})" if name in changes else name
        lines.append(f"    {node}[{_label(label)}]")
    for (source, target), change in edges:
        arrow = "==>" if change == "added" else "-.->"
        lines.append(f"    {node_ids[source]} {arrow}|{change}| {node_ids[target]}")
    for change, style, color in (
        ("added", "fill:#e3f4e8,stroke:#1e7d3c,stroke-width:2px,color:#143d22", "#1e7d3c"),
        (
            "removed",
            "fill:#fde2e2,stroke:#c0392b,stroke-width:2px,stroke-dasharray:4 3,color:#611",
            "#c0392b",
        ),
    ):
        nodes = [node for name, node in node_ids.items() if changes.get(name) == change]
        if nodes:
            lines.append(f"    classDef {change} {style}")
            lines.append(f"    class {','.join(nodes)} {change}")
        # linkStyle counts edges in order.
        links = [str(index) for index, (_, what) in enumerate(edges) if what == change]
        if links:
            lines.append(f"    linkStyle {','.join(links)} stroke:{color},stroke-width:2px")
    return "\n".join(lines)


def render_diff_markdown(diff: ArchDiff) -> str:
    """A report for a comment on a pull request, with a Mermaid diagram of the changes.

    Of long tables only the first rows are shown, with the number of the others.
    """
    lines = [
        f"# Architecture diff: {_md(diff.base_ref)} → {_md(diff.head_ref)}",
        "",
        "| | Added | Removed | Changed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name, added, removed in _counts(diff):
        changed = len(diff.areas_changed) if name == "Areas" else ""
        lines.append(f"| {name} | {added} | {removed} | {changed} |")
    lines += ["", f"Unmapped files: {len(diff.unmapped_files)}"]
    lines += ["", "## Area changes", "", "```mermaid", _render_delta_mermaid(diff), "```"]
    for section in _sections(diff):
        lines += ["", f"## {section.title}", ""]
        lines.append(f"| {' | '.join(section.headings)} |")
        lines.append(f"|{' --- |' * len(section.headings)}")
        lines += [f"| {' | '.join(map(_md, row))} |" for row in section.rows[:_MAX_MARKDOWN_ROWS]]
        more = len(section.rows) - _MAX_MARKDOWN_ROWS
        if more > 0:
            lines += ["", f"… and {more} more"]
    return "\n".join(lines) + "\n"


# Added to the style sheet of the reports.
_DIFF_CSS = """
.chips { grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); margin: 0; }
.card-box + .card-box { margin-top: 0; }
"""


def render_diff_html(diff: ArchDiff, profile: DesignProfile) -> str:
    """A single-file report without script or network access, in the design of ``profile``."""
    title = f"Architecture diff: {escape_text(diff.base_ref)} → {escape_text(diff.head_ref)}"
    chips = [
        (f"+{added} / −{removed}", name, name == "Import cycles" and diff.has_new_cycles)
        for name, added, removed in _counts(diff)
    ]
    chips.append((str(len(diff.areas_changed)), "Areas changed in size", False))
    chips.append((str(len(diff.unmapped_files)), "Unmapped files", bool(diff.unmapped_files)))
    summary = "\n".join(
        f'<li class="chip{" alert" if alert else ""}"><strong>{number}</strong>{name}</li>'
        for number, name, alert in chips
    )
    sections = "\n".join(
        f'<section class="card-box">\n<h2>{section.title}</h2>\n'
        + _table(section.headings, [_row(map(escape_text, row)) for row in section.rows])
        + "\n</section>"
        for section in _sections(diff)
    )
    if not sections:
        sections = '<p class="note">The architecture did not change.</p>'
    footer = (
        f"<footer>{escape_text(profile.brand.footer)}</footer>\n"
        if profile.brand.footer.strip()
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{render_tokens_css(profile)}{_CSS}{_DIFF_CSS}</style>
</head>
<body>
<header class="topbar">
{_MARK}
<h1 title="{title}">{title}</h1>
</header>
<main>
<ul class="chips">
{summary}
</ul>
{sections}
</main>
{footer}</body>
</html>
"""
