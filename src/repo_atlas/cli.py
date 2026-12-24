"""Command-line interface: analyze a repository and write its reports.

``init-profile`` and ``export-style`` manage the design profiles of the reports,
and ``check-style`` checks an artifact against one.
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
    weak_contrast,
)
from repo_atlas.gif import render_architecture_gif, render_flow_gif
from repo_atlas.render import render_html, render_markdown
from repo_atlas.style_lint import lint_file
from repo_atlas.system_map import (
    AREAS_FILENAME,
    DETAIL_LEVELS,
    STORY_FILENAME,
    build_map,
    load_map_files,
)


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
        epilog="Other commands: 'repo-atlas init-profile' writes a starter design profile, "
               "'repo-atlas export-style' writes a profile's CSS and style guide and "
               "'repo-atlas check-style' checks a file against a profile. "
               "Use a path such as ./init-profile to analyze a directory of that name.")
    parser.add_argument("target_repo",
                        help="directory of the repository to analyze; its files "
                             f"{AREAS_FILENAME} and {STORY_FILENAME}, if any, set the areas "
                             "and the words of the system map")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for graph.json, report.md and report.html")
    parser.add_argument("--max-depth", type=_depth, default=4, metavar="N",
                        help="how many calls deep to trace each flow (default: %(default)s)")
    # build_map checks both names: a wrong one is an error in the content, not in the usage.
    parser.add_argument("--detail", default=DETAIL_LEVELS[0], metavar="LEVEL",
                        help="how much the system map lists in each area: "
                             f"{', '.join(DETAIL_LEVELS)} (default: %(default)s)")
    parser.add_argument("--expand", action="append", default=[], metavar="AREA",
                        help="list all files of this area on the system map; "
                             "may be repeated")
    parser.add_argument("--gif", action="store_true",
                        help="also write architecture.gif and flow.gif, animated images "
                             "for a README, chat or slides")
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


def _check_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas check-style",
        description="Check an HTML, SVG or CSS file against a design profile. "
                    "The exit status is 1 if there are violations.")
    parser.add_argument("file", help="file to check")
    _add_design(parser, DEFAULT_PRESET)
    parser.add_argument("--json", action="store_true",
                        help="print the violations as a JSON list")
    return parser


def _fail(message: object) -> int:
    print(f"repo-atlas: error: {message}", file=sys.stderr)
    return 1


def _warn_contrast(profile: DesignProfile) -> None:
    """Warn about faint colors, unless ``profile`` is a preset itself and not a file."""
    if any(profile is preset for preset in BUILTIN_PRESETS.values()):
        return
    for message in weak_contrast(profile):
        print(f"repo-atlas: warning: {message}", file=sys.stderr)


def _printable(text: object) -> str:
    """``text`` with anything a terminal may not print, or may obey, escaped."""
    return "".join(c if " " <= c <= "~" else ascii(c)[1:-1] for c in str(text))


def _report(names: str, path: Path) -> int:
    print(f"Wrote {names} to {_printable(path)}")
    return 0


def _json(data: dict | list) -> str:
    return json.dumps(data, indent=2) + "\n"


def _write(out: Path, files: dict[str, str | bytes]) -> int:
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        if isinstance(content, bytes):
            (out / name).write_bytes(content)
            continue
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
        areas, story = load_map_files(repo)
    except ValueError as error:
        return _fail(error)
    graph = analyze_repo(repo, max_depth=args.max_depth)
    try:
        system_map = build_map(graph, areas=areas, story=story,
                               detail=args.detail, expand=args.expand)
    except ValueError as error:
        return _fail(_printable(error))  # it may quote names from the repository
    _warn_contrast(profile)
    files: dict[str, str | bytes] = {
        "graph.json": _json(graph.to_dict()),
        "report.md": render_markdown(graph),
        "report.html": render_html(graph, profile=profile, system_map=system_map),
    }
    if args.gif:
        files["architecture.gif"] = render_architecture_gif(graph, profile=profile)
        files["flow.gif"] = render_flow_gif(graph, profile=profile)
    return _write(Path(args.out), files)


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
    _warn_contrast(profile)
    exported = profile.filled()
    if profile.extends not in BUILTIN_PRESETS:
        # The export is complete, and a relative parent path would not resolve there.
        exported = replace(exported, extends=None)
    return _write(Path(args.out), {
        "tokens.css": render_tokens_css(profile),
        "STYLE-GUIDE.md": render_style_guide_md(profile),
        "profile.json": _json(exported.to_dict()),
    })


def _check_style(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not args.file or not path.is_file():
        return _fail(f"not a file: {args.file!r}")
    try:
        profile = load_profile(args.design)
        violations = lint_file(path, profile)
    except UnicodeDecodeError as error:
        return _fail(f"{args.file!r} is not UTF-8 text: {error}")
    except ValueError as error:
        return _fail(error)
    if args.json:
        print(_json([violation.to_dict() for violation in violations]), end="")
    else:
        for found in violations:
            print(_printable(f"{path}:{found.line}: [{found.rule}] {found.message}: "
                             f"{found.snippet}"))
        print(_printable(f"{len(violations) or 'No'} style violation(s) in {path} "
                         f"(profile: {profile.name})"))
    return 1 if violations else 0


_COMMANDS = {
    "init-profile": (_init_parser, _init_profile),
    "export-style": (_export_parser, _export_style),
    "check-style": (_check_parser, _check_style),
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
