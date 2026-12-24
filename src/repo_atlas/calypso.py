"""Calypso: discovery and context.

One place to import from for what is known about a repository, and ``build_llm_context``,
which condenses it for whoever writes the blueprint of the architecture. All of that comes
from static analysis. ``import_mermaid`` makes a blueprint of a flowchart that already
exists, and ``diff_repo_refs`` compares two commits. Nothing here prints, asks or exits.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import warnings
from collections import defaultdict
from pathlib import Path

from repo_atlas.analyzer import analyze_repo
from repo_atlas.arch_view import arch_schema
from repo_atlas.design import _resolve_local

# The names of the diff and the import are not in ``__all__``, whose list of names is fixed.
from repo_atlas.diff import ArchDiff as ArchDiff
from repo_atlas.diff import AreaDelta as AreaDelta
from repo_atlas.diff import diff_repo_refs as diff_repo_refs
from repo_atlas.diff import render_diff_html as render_diff_html
from repo_atlas.diff import render_diff_markdown as render_diff_markdown
from repo_atlas.map_view import _clean, docstring_hints
from repo_atlas.mermaid_import import import_mermaid as import_mermaid
from repo_atlas.models import Module, RepoGraph
from repo_atlas.render import _mapped, _pyproject_project
from repo_atlas.session import AtlasSession
from repo_atlas.system_map import SystemMap, _is_link, build_map
from repo_atlas.views import _areas_passed, _is_test_or_doc, _locate_areas, build_atlas_views

__all__ = [
    "RepoGraph",
    "SystemMap",
    "analyze_repo",
    "build_atlas_views",
    "build_llm_context",
    "build_map",
]

_MAX_CONNECTIONS = 20
_MAX_SIGNAL_FILES = 5
_MAX_README_CHARS = 500
_MAX_FILE_BYTES = 256 * 1024
_README_NAMES = ("readme.md", "readme.rst", "readme.txt", "readme")

# Top-level packages that reach beyond the process, by what they reach.
_SIGNALS = {
    "cli": {"argparse", "click", "docopt", "fire", "optparse", "typer"},
    "db": {
        "MySQLdb",
        "aiosqlite",
        "alembic",
        "asyncpg",
        "duckdb",
        "motor",
        "mysql",
        "peewee",
        "psycopg",
        "psycopg2",
        "pymongo",
        "pymysql",
        "redis",
        "sqlalchemy",
        "sqlite3",
    },
    "git": {"dulwich", "git", "github", "gitlab", "pygit2"},
    "http": {
        "aiohttp",
        "bottle",
        "django",
        "fastapi",
        "flask",
        "grpc",
        "http",
        "httpx",
        "requests",
        "sanic",
        "socket",
        "socketserver",
        "starlette",
        "tornado",
        "urllib",
        "urllib3",
        "uvicorn",
        "websockets",
    },
    "subprocess": {"pexpect", "plumbum", "pty", "sh", "subprocess"},
}
_OTHER = "other"  # third-party packages of no category
_CATEGORY_OF = {package: name for name, packages in _SIGNALS.items() for package in packages}


def build_llm_context(
    repo_root: Path,
    *,
    max_depth: int = 4,
    session: AtlasSession | None = None,
    graph: RepoGraph | None = None,
) -> dict:
    """What an author of ``.atlas-arch.json`` has to know, as a small JSON-serializable dict.

    The same repository always gives the same dict. ``areas`` has the only names that a
    blueprint may use, with paths relative to the package or folder that is mapped; every
    other path is relative to the repository. Tests and docs are left out of
    ``entrypoints`` and ``external_signals``. ``max_depth`` is how many calls deep the
    areas that an entrypoint reaches are followed. With a ``session``, what it excludes is
    left out, and the areas have the names that it gives them. Raises ``ValueError`` for an
    invalid areas or story file and ``OSError`` if the repository cannot be read.
    """
    root = Path(repo_root)
    raw = analyze_repo(root, max_depth=max_depth) if graph is None else graph
    graph, system_map, _ = _mapped(root, raw, session)
    area_of = _locate_areas(graph, system_map)
    views = build_atlas_views(graph, system_map)
    hints = docstring_hints(system_map, {area.name: area.files for area in views.areas})
    production = [module for module in graph.modules if not _is_test_or_doc(module.path)]
    paths = {module.name: module.path for module in production}
    connections = sorted(system_map.connections, key=lambda c: (-c.imports, c.source, c.target))
    return {
        "project": _project(root),
        "areas": [
            {
                "name": area.name,
                "files": area.file_count,
                "lines": area.line_count,
                "doc": area.role or hints.get(area.name, ""),
                "paths": list(area.paths),
                "is_foundation": area.name in system_map.foundations,
            }
            for area in system_map.areas
        ],
        "top_connections": [
            {"source": c.source, "target": c.target, "imports": c.imports}
            for c in connections[:_MAX_CONNECTIONS]
        ],
        "entrypoints": [
            {
                "kind": flow.kind,
                "label": flow.label,
                "entrypoint": flow.entrypoint,
                "path": paths[flow.module],
                "areas": list(_areas_passed(flow, area_of)),
            }
            for flow in graph.flows
            if flow.module in paths
        ],
        "external_signals": _external_signals(root, production),
        "arch_schema": arch_schema(),
    }


# -- project ---------------------------------------------------------------


def _project(root: Path) -> dict[str, str]:
    project = _pyproject_project(root)

    def told(key: str) -> str:
        value = project.get(key)
        return _clean(value) if isinstance(value, str) else ""

    return {
        "name": told("name") or _clean(root.resolve().name),
        "description": told("description"),
        "readme": _first_paragraph(_readme(root)),
    }


def _read(root: Path, name: str) -> str:
    """The start of a text file of the repository, or "" if it cannot be read.

    As for the other files of a repository, links are not followed out of it.
    """
    try:
        path = _resolve_local(root) / name
        if _is_link(path) or not path.is_file():
            return ""
        with path.open("rb") as file:
            content = file.read(_MAX_FILE_BYTES)
    except (OSError, ValueError):
        return ""
    return content.decode("utf-8-sig", errors="replace")


def _readme(root: Path) -> str:
    names = {name.lower(): name for name in sorted(os.listdir(root))}
    return next((_read(root, names[name]) for name in _README_NAMES if name in names), "")


def _first_paragraph(text: str) -> str:
    """The first paragraph of prose: no heading, badge, markup, list, table or code."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", text, flags=re.DOTALL | re.MULTILINE)
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines: list[str] = []
        for line in block.splitlines():
            if re.fullmatch(r"\s*([=\-~*_#^])\1{2,}\s*", line):
                lines.clear()  # the lines before an underline are a heading
            elif not re.match(r"\s*(#{1,6}\s|<|\[?!\[|\||\.\. |[-*+]\s|\d+\.\s)", line):
                lines.append(line)
        paragraph = _clean(" ".join(lines))
        if paragraph:
            if len(paragraph) > _MAX_README_CHARS:
                paragraph = paragraph[: _MAX_README_CHARS - 1].rstrip() + "…"
            return paragraph
    return ""


# -- external signals ------------------------------------------------------


def _external_signals(root: Path, modules: list[Module]) -> dict[str, list[dict]]:
    """The packages that reach beyond the code, by category, and the files that use them.

    Every category is there, even if it is empty. The standard library only counts where
    it is a boundary. Of many files only the first are listed; ``file_count`` has them all.
    """
    users: dict[tuple[str, str], list[str]] = defaultdict(list)
    for module in sorted(modules, key=lambda module: module.path):
        found = {
            (_CATEGORY_OF.get(package, _OTHER), package)
            for package in module.external_imports
            if package in _CATEGORY_OF or package not in sys.stdlib_module_names
        }
        if "subprocess" in module.external_imports and _runs_git(root / module.path):
            found.add(("git", "git"))
        for signal in found:
            users[signal].append(module.path)
    signals: dict[str, list[dict]] = {name: [] for name in (*_SIGNALS, _OTHER)}
    for (category, package), files in sorted(
        users.items(), key=lambda item: (-len(item[1]), item[0])
    ):
        signals[category].append(
            {"name": package, "file_count": len(files), "files": files[:_MAX_SIGNAL_FILES]}
        )
    return signals


def _runs_git(path: Path) -> bool:
    """Whether a file has a command line, as a list or tuple, that starts with ``git``."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return any(
        isinstance(node, (ast.List, ast.Tuple))
        and node.elts
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == "git"
        for node in ast.walk(tree)
    )
