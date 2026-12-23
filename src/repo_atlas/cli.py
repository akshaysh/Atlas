"""Command-line interface: analyze a repository and write its reports.

``init-profile`` and ``export-style`` manage the design profiles of the reports.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

from repo_atlas.analyzer import analyze_repo
from repo_atlas.design import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET,
    PROFILE_FILENAME,
    DesignProfile,
    create_profile_template,
    load_profile,
    render_style_guide_md,
    render_tokens_css,
)
from repo_atlas.render import render_html, render_markdown


def _depth(value: str) -> int:
    try:
        depth = int(value)
    except ValueError:
        depth = -1
    if depth < 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer, not {value!r}")
    return depth


def _add_design(parser: argparse.ArgumentParser, default: str) -> None:
    parser.add_argument("--design", metavar="PRESET|PATH",
                        help=f"design profile: {', '.join(BUILTIN_PRESETS)} or a JSON file "
                             f"(default: {default})")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas",
        description="Visualize a Python repository's architecture, flows and dependencies.",
        epilog="Other commands: 'repo-atlas init-profile' writes a starter design profile "
               "and 'repo-atlas export-style' writes a profile's CSS and style guide. "
               "Use a path such as ./init-profile to analyze a directory of that name.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for graph.json, report.md and report.html")
    parser.add_argument("--max-depth", type=_depth, default=4, metavar="N",
                        help="how many calls deep to trace each flow (default: %(default)s)")
    _add_design(parser, f"the repository's {PROFILE_FILENAME}, else {DEFAULT_PRESET}")
    return parser


def _init_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas init-profile", description="Write a starter design profile.")
    parser.add_argument("path", help=f"JSON file to create, or a directory to create "
                                     f"{PROFILE_FILENAME} in")
    parser.add_argument("--name", default="custom",
                        help="name of the profile (default: %(default)s)")
    parser.add_argument("--extends", default=DEFAULT_PRESET, metavar="PRESET|PATH",
                        help="profile to inherit from; a path is relative to the new file "
                             "(default: %(default)s)")
    return parser


def _export_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas export-style",
        description="Write a design profile as CSS tokens, a style guide and JSON.")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for tokens.css, STYLE-GUIDE.md and profile.json")
    _add_design(parser, DEFAULT_PRESET)
    return parser


def _fail(message: object) -> int:
    print(f"repo-atlas: error: {message}", file=sys.stderr)
    return 1


def _report(names: str, path: Path) -> int:
    shown = str(path).encode("ascii", "backslashreplace").decode("ascii")
    print(f"Wrote {names} to {shown}")
    return 0


def _json(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _write(out: Path, files: dict[str, str]) -> int:
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        # Source files can name lone surrogates, which UTF-8 cannot encode.
        (out / name).write_text(content, encoding="utf-8", errors="backslashreplace")
    return _report(", ".join(files), out)


def _repo_profile(repo: Path) -> DesignProfile:
    # Only a repository with a profile needs the loader's stricter path checks,
    # which reject network locations.
    if os.path.lexists(repo / PROFILE_FILENAME):
        return load_profile(repo_root=repo)
    return load_profile()


def _analyze(args: argparse.Namespace) -> int:
    # Path("") means the current directory, which an empty argument does not.
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if not args.out:
        return _fail("--out must not be empty")

    repo = Path(args.target_repo)
    try:
        profile = _repo_profile(repo) if args.design is None else load_profile(args.design)
    except ValueError as error:
        return _fail(error)
    graph = analyze_repo(repo, max_depth=args.max_depth)
    return _write(Path(args.out), {
        "graph.json": _json(graph.to_dict()),
        "report.md": render_markdown(graph),
        "report.html": render_html(graph, profile=profile),
    })


def _init_profile(args: argparse.Namespace) -> int:
    if not args.path:
        return _fail("path must not be empty")
    path = Path(args.path)
    if path.is_dir():
        path /= PROFILE_FILENAME
    try:
        content = _json(create_profile_template(args.name, extends=args.extends))
        if args.extends not in BUILTIN_PRESETS:
            load_profile(path.parent / args.extends)  # check it before writing
    except ValueError as error:
        return _fail(error)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(content)
    except FileExistsError:
        return _fail(f"file already exists: {str(path)!r}")
    return _report("design profile", path)


def _export_style(args: argparse.Namespace) -> int:
    if not args.out:
        return _fail("--out must not be empty")
    try:
        profile = load_profile(args.design)
    except ValueError as error:
        return _fail(error)
    exported = profile
    if profile.extends not in BUILTIN_PRESETS:
        # The export is complete, and a relative parent path would not resolve there.
        exported = replace(profile, extends=None)
    return _write(Path(args.out), {
        "tokens.css": render_tokens_css(profile),
        "STYLE-GUIDE.md": render_style_guide_md(profile),
        "profile.json": _json(exported.to_dict()),
    })


_COMMANDS = {
    "init-profile": (_init_parser, _init_profile),
    "export-style": (_export_parser, _export_style),
}


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return its exit status."""
    argv = sys.argv[1:] if argv is None else argv
    parser, run = _parser, _analyze
    if argv and argv[0] in _COMMANDS:
        parser, run = _COMMANDS[argv[0]]
        argv = argv[1:]
    try:
        args = parser().parse_args(argv)
    except SystemExit as error:  # usage errors and --help
        return error.code
    try:
        return run(args)
    except OSError as error:
        return _fail(error)
