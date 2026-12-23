"""Command-line interface: analyze a repository and write its reports."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from repo_atlas.analyzer import analyze_repo
from repo_atlas.render import render_html, render_markdown


def _depth(value: str) -> int:
    try:
        depth = int(value)
    except ValueError:
        depth = -1
    if depth < 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer, not {value!r}")
    return depth


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas",
        description="Visualize a Python repository's architecture, flows and dependencies.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for graph.json, report.md and report.html")
    parser.add_argument("--max-depth", type=_depth, default=4, metavar="N",
                        help="how many calls deep to trace each flow (default: %(default)s)")
    return parser


def _fail(message: str) -> int:
    print(f"repo-atlas: error: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return its exit status."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as error:  # usage errors and --help
        return error.code

    # Path("") means the current directory, which an empty argument does not.
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if not args.out:
        return _fail("--out must not be empty")

    try:
        graph = analyze_repo(Path(args.target_repo), max_depth=args.max_depth)
        reports = {
            "graph.json": json.dumps(graph.to_dict(), indent=2) + "\n",
            "report.md": render_markdown(graph),
            "report.html": render_html(graph),
        }
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for name, content in reports.items():
            # Source files can name lone surrogates, which UTF-8 cannot encode.
            (out / name).write_text(content, encoding="utf-8", errors="backslashreplace")
    except OSError as error:
        return _fail(str(error))

    shown = str(out).encode("ascii", "backslashreplace").decode("ascii")
    print(f"Wrote {', '.join(reports)} to {shown}")
    return 0
