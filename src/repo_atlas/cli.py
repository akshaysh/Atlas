"""Command-line interface: analyze a repository and write its reports.

``init-profile`` and ``export-style`` manage the design profiles of the reports,
and ``check-style`` checks an artifact against one. ``session`` keeps the choices behind
the reports in a file, so that they can be refined step by step. ``context`` prints what
the author of a blueprint has to know, and ``validate-arch`` checks the blueprint.
``import-mermaid`` makes a blueprint of a Mermaid flowchart.
``export-images`` writes the diagrams as figures for a document or for slides.
``agent`` has Claude or Codex write the blueprint, and makes the reports of it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

from repo_atlas.arch_view import ARCH_FILENAME
from repo_atlas.brief import AUDIENCES, BRIEF_FILENAME, SCOPES, TARGETS, load_brief
from repo_atlas.calypso import build_llm_context, import_mermaid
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
from repo_atlas.dione import validate_arch_spec
from repo_atlas.export import (
    TARGET_SIZES,
    THEMES,
    ExportError,
    export_static_artifacts,
    find_headless_browser,
)
from repo_atlas.gif import render_architecture_gif, render_flow_gif
from repo_atlas.hesperia import (
    BACKENDS,
    AgentRunError,
    AgentRunResult,
    LocalDirPublisher,
    load_agent_config,
    run_atlas_agent,
)
from repo_atlas.mermaid_import import MODES
from repo_atlas.render import (
    AtlasContent,
    atlas_profile,
    load_content,
    render_reports,
)
from repo_atlas.session import (
    AtlasSession,
    create_session,
    export_repo_config,
    load_session,
    refine_session,
    save_session,
)
from repo_atlas.style_lint import lint_file
from repo_atlas.system_map import AREAS_FILENAME, DETAIL_LEVELS, STORY_FILENAME

SESSION_FILENAME = "atlas-session.json"
_AREA_SCOPE = "area:"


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


def _add_brief(parser: argparse.ArgumentParser, default: str) -> None:
    # AtlasBrief checks the values, as it does for those that come from a file.
    parser.add_argument("--audience", metavar="AUDIENCE",
                        help=f"who the report is for: {', '.join(AUDIENCES)} "
                             f"(default: {default})")
    parser.add_argument("--target", metavar="TARGET",
                        help=f"where the atlas is shown: {', '.join(TARGETS)} "
                             f"(default: {default})")
    parser.add_argument("--scope", metavar="SCOPE",
                        help=f"what it is about: {', '.join(SCOPES)} or {_AREA_SCOPE}<name> "
                             f"(default: {default})")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas",
        description="Visualize a Python repository's architecture, flows and dependencies.",
        epilog="Other commands: 'repo-atlas init-profile' writes a starter design profile, "
               "'repo-atlas export-style' writes a profile's CSS and style guide, "
               "'repo-atlas check-style' checks a file against a profile, "
               "'repo-atlas export-images' writes the diagrams as SVG or PNG figures, "
               "'repo-atlas session' refines the reports step by step, "
               "'repo-atlas agent' has Claude or Codex write the blueprint, "
               "'repo-atlas context' prints the facts for a blueprint, "
               "'repo-atlas import-mermaid' makes one of a Mermaid flowchart and "
               "'repo-atlas validate-arch' checks one. "
               "Use a path such as ./init-profile to analyze a directory of that name.")
    parser.add_argument("target_repo",
                        help="directory of the repository to analyze; its files "
                             f"{AREAS_FILENAME} and {STORY_FILENAME}, if any, set the areas "
                             "and the words of the system map, and "
                             f"{ARCH_FILENAME} the architecture and flow diagrams")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for graph.json, report.md and report.html; for the "
                             f"targets {' and '.join(TARGET_SIZES)} also architecture.svg "
                             "and flowchart.svg, and a PNG of each if Edge or Chrome is "
                             "installed")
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
    parser.add_argument("--brief", metavar="PATH",
                        help="JSON file with the audience, target, scope and design; a path "
                             "of a design in it is relative to the repository "
                             f"(default: the repository's {BRIEF_FILENAME}, if any)")
    _add_brief(parser, "that of the brief")
    _add_design(parser, "that of the brief, else the repository's "
                        f"{PROFILE_FILENAME}, else {DEFAULT_PRESET}")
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


def _images_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas export-images",
        description="Write the architecture and the flow of a repository as standalone "
                    "figures: architecture.svg and flowchart.svg, and a PNG of each.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--out", required=True, metavar="DIR", help="directory for the figures")
    parser.add_argument("--format", choices=("svg", "png"),
                        help="svg for the SVG files only, png for a PNG of each as well, which "
                             "needs Edge or Chrome (default: png if --target or the brief names "
                             "a target for figures and a browser is installed, else svg)")
    parser.add_argument("--target", choices=tuple(TARGET_SIZES),
                        help="what the figures are sized for (default: that of the "
                             f"repository's {BRIEF_FILENAME}, else design-doc)")
    parser.add_argument("--theme", choices=THEMES, default=THEMES[0],
                        help="colors of the figures (default: %(default)s)")
    _add_design(parser, f"that of the brief, else the repository's {PROFILE_FILENAME}, "
                        f"else {DEFAULT_PRESET}")
    return parser


def _context_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas context",
        description=f"Print what the author of {ARCH_FILENAME} has to know: the project, its "
                    "areas and their connections, entrypoints and external signals.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--json", action="store_true",
                        help="print everything as a JSON object, with the schema of "
                             f"{ARCH_FILENAME}")
    return parser


def _validate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas validate-arch",
        description="Check the blueprint of a repository's architecture and flow. "
                    "The exit status is 1 if it is not valid.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--arch", metavar="FILE",
                        help=f"blueprint to check (default: the repository's {ARCH_FILENAME})")
    parser.add_argument("--strict", action="store_true",
                        help="a blueprint with warnings is not valid either")
    parser.add_argument("--json", action="store_true",
                        help="print the result as a JSON object")
    return parser


def _import_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas import-mermaid",
        description=f"Convert a Mermaid flowchart into a blueprint, see {ARCH_FILENAME}.")
    parser.add_argument("file", help="Mermaid file (.mmd) with a flowchart or graph")
    parser.add_argument("--out", metavar="PATH",
                        help="JSON file to write, which replaces an existing one "
                             "(default: print the JSON)")
    parser.add_argument("--mode", choices=MODES, default=MODES[0],
                        help="arch for an architecture, flow for a flow, auto for a flow if the "
                             "chart has a decision, or runs from top to bottom and has an oval, "
                             "else an architecture (default: %(default)s)")
    return parser


def _rename(value: str) -> tuple[str, str]:
    old, equals, new = value.partition("=")
    if not equals or not old.strip() or not new.strip():
        raise argparse.ArgumentTypeError(f"must be OLD=NEW, not {value!r}")
    return old.strip(), new.strip()


def _session_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas session",
        description="Refine the reports of a repository step by step. A session file keeps "
                    "the choices and the feedback, and never the reports themselves.")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    start = commands.add_parser("start", help="write the reports and a new session file")
    start.add_argument("target_repo", help="directory of the repository to analyze")
    start.add_argument("--session-file", metavar="PATH",
                       help="session file to create "
                            f"(default: {SESSION_FILENAME} in the --out directory)")
    start.set_defaults(run=_start_session)

    refine = commands.add_parser(
        "refine", help="change the choices of a session and write the reports again")
    refine.add_argument("session_file", help="session file to update")
    refine.add_argument("--feedback", required=True, metavar="TEXT",
                        help="why the reports change; kept in the session")
    refine.add_argument("--exclude", action="append", default=[], metavar="PATH",
                        help="leave out this file or folder of the repository; "
                             "may be repeated")
    refine.add_argument("--rename", action="append", default=[], type=_rename,
                        metavar="OLD=NEW", help="rename an area; may be repeated")
    refine.add_argument("--focus", metavar="AREA", help="mark this area as where to start")
    refine.set_defaults(run=_refine_session)

    for command, default in ((start, f"that of the repository's {BRIEF_FILENAME}, if any"),
                             (refine, "that of the session")):
        command.add_argument("--out", required=True, metavar="DIR",
                             help="directory for graph.json, report.md and report.html, and for "
                                  f"the targets {' and '.join(TARGET_SIZES)} the figures")
        _add_brief(command, default)
        _add_design(command, default)

    export = commands.add_parser(
        "export", help="write the choices of a session into a repository")
    export.add_argument("session_file", help="session file to read")
    export.add_argument("--repo", required=True, metavar="DIR",
                        help=f"directory for {BRIEF_FILENAME} and {STORY_FILENAME}")
    export.set_defaults(run=_export_session)
    return parser


def _agent_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-atlas agent",
        description="Have an agent write the blueprint of a repository, check it, and write "
                    "the reports. The local backends use the subscription that their command "
                    "line is logged in to, and never an API key.")
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="directory for the reports, the blueprint and, for the targets "
                             f"{' and '.join(TARGET_SIZES)}, the figures")
    parser.add_argument("--backend", choices=BACKENDS,
                        help="what runs the agent (default: that of the agent config, else "
                             f"{BACKENDS[0]})")
    parser.add_argument("--profile", metavar="DIR",
                        help="configuration directory of the command line of the backend, for "
                             "another login (default: that of the agent config, if any)")
    default = f"that of the session, else of the repository's {BRIEF_FILENAME}, if any"
    _add_brief(parser, default)
    _add_design(parser, default)
    parser.add_argument("--session-file", metavar="PATH",
                        help="session file to continue, or to create if there is none; in the "
                             "--out directory, the agent improves its last blueprint")
    parser.add_argument("--feedback", metavar="TEXT", help="what the agent should change")
    parser.add_argument("--write-blueprint", action="store_true",
                        help=f"also save the blueprint as the repository's {ARCH_FILENAME}, "
                             "which replaces an existing one")
    parser.add_argument("--json", action="store_true", help="print the result as a JSON object")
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
        (out / name).write_bytes(_encode(content))
    return _report(", ".join(files), out)


def _encode(content: str) -> bytes:
    # Source files can name lone surrogates, which UTF-8 cannot encode.
    return content.encode("utf-8", errors="backslashreplace")


def _brief_options(args: argparse.Namespace) -> dict[str, str]:
    """The fields of the brief that were given as options, except for the design."""
    return {key: getattr(args, key) for key in ("audience", "target", "scope")
            if getattr(args, key) is not None}


def _analyze(args: argparse.Namespace) -> int:
    # Path("") means the current directory, which an empty argument does not.
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if not args.out:
        return _fail("--out must not be empty")

    repo = Path(args.target_repo)
    try:
        brief = replace(load_brief(args.brief, repo_root=repo), **_brief_options(args))
        profile = atlas_profile(repo, brief) if args.design is None else load_profile(args.design)
        content = load_content(repo, brief=brief, max_depth=args.max_depth,
                               detail=args.detail, expand=args.expand)
        files: dict[str, str | bytes] = {**render_reports(content, profile)}
        if brief.target in TARGET_SIZES:
            files |= _figures(content, profile)
    except ValueError as error:
        return _fail(_printable(error))  # it may quote names from the repository
    _warn_contrast(profile)
    if args.gif:
        graph = content.graph
        files["architecture.gif"] = render_architecture_gif(graph, profile=profile)
        files["flow.gif"] = render_flow_gif(graph, profile=profile)
    return _write(Path(args.out), files)


def _figures(content: AtlasContent, profile: DesignProfile, *, theme: str = THEMES[0],
             png: bool = True) -> dict[str, bytes]:
    """The figures of ``content``; only the SVG files, with a notice, if no PNG can be made."""
    def export(*formats: str, browser: Path | None = None) -> dict[str, bytes]:
        return export_static_artifacts(
            content.graph, content.system_map, profile=profile, brief=content.brief,
            arch_spec=content.arch_spec, views=content.views, theme=theme, formats=formats,
            browser=browser)

    if not png:
        return export("svg")
    browser = find_headless_browser()
    if browser is None:
        reason = ("no Edge or Chrome was found; install one or set ATLAS_BROWSER to the path "
                  "of its program")
    else:
        try:
            return export("svg", "png", browser=browser)
        except ExportError as error:
            reason = str(error)
    print(f"repo-atlas: notice: only SVG figures, no PNG: {_printable(reason)}", file=sys.stderr)
    return export("svg")


def _export_images(args: argparse.Namespace) -> int:
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if not args.out:
        return _fail("--out must not be empty")
    repo = Path(args.target_repo)
    try:
        brief = load_brief(repo_root=repo)
        if args.target is not None:
            brief = replace(brief, target=args.target)
        profile = atlas_profile(repo, brief) if args.design is None else load_profile(args.design)
        png = brief.target in TARGET_SIZES if args.format is None else args.format == "png"
        files = _figures(load_content(repo, brief=brief), profile, theme=args.theme, png=png)
    except (ValueError, ExportError) as error:
        return _fail(_printable(error))
    _warn_contrast(profile)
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


def _context(args: argparse.Namespace) -> int:
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    try:
        context = build_llm_context(Path(args.target_repo))
    except ValueError as error:
        return _fail(_printable(error))
    if args.json:
        print(_json(context), end="")
    else:
        for line in _context_lines(context):
            print(_printable(line))
    return 0


def _context_lines(context: dict) -> list[str]:
    """``context`` for a reader at a terminal, without the schema."""
    project = context["project"]
    lines = [f"Project: {project['name']}"]
    lines += [f"  {project[key]}" for key in ("description", "readme") if project[key]]
    sections = {
        "Areas": [
            f"{area['name']}: {area['files']} file(s), {area['lines']} line(s)"
            + (", foundation" if area["is_foundation"] else "")
            + (f" - {area['doc']}" if area["doc"] else "") for area in context["areas"]],
        "Top connections": [f"{c['source']} -> {c['target']}: {c['imports']} import(s)"
                            for c in context["top_connections"]],
        "Entrypoints": [f"{entry['label']} in {entry['path']}"
                        for entry in context["entrypoints"]],
        "External signals": [
            f"{category}: " + ", ".join(
                f"{signal['name']} ({signal['file_count']} file(s))" for signal in signals)
            for category, signals in context["external_signals"].items() if signals],
    }
    for title, items in sections.items():
        lines += ["", f"{title}:", *(f"  {item}" for item in items or ["none"])]
    return [*lines, "", f"Use --json for everything, with the schema of {ARCH_FILENAME}."]


def _validate_arch(args: argparse.Namespace) -> int:
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if args.arch == "":
        return _fail("--arch must not be empty")
    try:
        result = validate_arch_spec(
            Path(args.target_repo), arch_path=None if args.arch is None else Path(args.arch),
            strict=args.strict)
    except ValueError as error:
        return _fail(_printable(error))
    if args.json:
        print(_json(result.to_dict()), end="")
    else:
        for issue in (*result.errors, *result.warnings):
            print(_printable(f"{issue.level}: [{issue.rule}] {issue.message}"))
        print(f"The blueprint is {'valid' if result.valid else 'not valid'}: "
              f"{len(result.errors)} error(s), {len(result.warnings)} warning(s)")
    return 0 if result.valid else 1


def _import_mermaid(args: argparse.Namespace) -> int:
    if not args.file or not Path(args.file).is_file():
        return _fail(f"not a file: {args.file!r}")
    if args.out == "":
        return _fail("--out must not be empty")
    try:
        content = _json(import_mermaid(Path(args.file).read_text(encoding="utf-8"),
                                       mode=args.mode))
    except UnicodeDecodeError as error:
        return _fail(f"{args.file!r} is not UTF-8 text: {error}")
    except ValueError as error:
        return _fail(_printable(error))
    if args.out is None:
        print(content, end="")
        return 0
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_encode(content))
    return _report("blueprint", path)


def _design_for(repo: Path, design: str) -> str:
    """``design`` as a brief has it: a path is relative to ``repo`` if it is inside."""
    if not design or design in BUILTIN_PRESETS:
        return design
    path, root = Path(os.path.abspath(design)), Path(os.path.abspath(repo))
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def _render_session(session: AtlasSession) -> dict[str, bytes]:
    repo = Path(session.repo_root)
    profile = atlas_profile(repo, session.brief)
    content = load_content(repo, brief=session.brief, session=session)
    files = {name: _encode(text) for name, text in render_reports(content, profile).items()}
    if session.brief.target in TARGET_SIZES:
        files |= _figures(content, profile)
    _warn_contrast(profile)
    return files


def _start_session(args: argparse.Namespace) -> int:
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    if not args.out:
        return _fail("--out must not be empty")
    if args.session_file == "":
        return _fail("--session-file must not be empty")
    repo, out = Path(args.target_repo), Path(args.out)
    path = out / SESSION_FILENAME if args.session_file is None else Path(args.session_file)
    if os.path.lexists(path):  # it may hold the history of another session
        return _fail(f"session file already exists: {_printable(path)}; use "
                     "'repo-atlas session refine' or another --session-file")
    try:
        changes = _brief_options(args)
        if args.design is not None:
            changes["design"] = _design_for(repo, args.design)
        session = create_session(repo, brief=replace(load_brief(repo_root=repo), **changes))
        _write(out, _render_session(session))
        save_session(session, path)
    except (ValueError, ExportError) as error:
        return _fail(_printable(error))
    return _report("session", path)


def _refine_session(args: argparse.Namespace) -> int:
    if not args.out:
        return _fail("--out must not be empty")
    path = Path(args.session_file)
    try:
        session = load_session(args.session_file)
        repo = Path(session.repo_root)
        if not repo.is_dir():
            return _fail(f"the session's repository is not a directory: {_printable(repo)}")
        brief: dict[str, str] = _brief_options(args)
        if args.design is not None:
            brief["design"] = _design_for(repo, args.design)
        # A patch replaces a whole value, so these start from what the session has.
        overrides: dict[str, object] = {}
        if args.exclude:
            overrides["exclude_paths"] = list(dict.fromkeys(
                (*session.overrides.exclude_paths, *args.exclude)))
        if args.rename:
            overrides["rename_areas"] = _merged_renames(
                dict(session.overrides.rename_areas), args.rename)
        if args.focus is not None:
            overrides["focus_area"] = args.focus

        def refined(hashes: dict[str, str]) -> AtlasSession:
            return refine_session(session, feedback=args.feedback, brief_patch=brief,
                                  overrides_patch=overrides, artifact_hashes=hashes)

        files = _render_session(refined({}))
        result = refined({name: hashlib.sha256(content).hexdigest()
                          for name, content in files.items()})
        _write(Path(args.out), files)
        save_session(result, path)
    except (ValueError, ExportError) as error:
        return _fail(_printable(error))
    return _report(f"session {result.revisions[-1].rev_id}", path)


def _merged_renames(renames: dict[str, str], added: list[tuple[str, str]]) -> dict[str, str]:
    """``renames`` with more of them, which may use the names that areas have by now."""
    renames = dict(renames)
    for old, new in added:
        original = next((key for key, value in renames.items() if value == old), old)
        renames[original] = new
    return renames


def _export_session(args: argparse.Namespace) -> int:
    if not args.repo or not Path(args.repo).is_dir():
        return _fail(f"--repo is not a directory: {args.repo!r}")
    try:
        session = load_session(args.session_file)
        overrides = session.overrides
        # Renames are not exported, so an area has its own name again.
        originals = {new: old for old, new in overrides.rename_areas}
        area = session.brief.scope.removeprefix(_AREA_SCOPE)
        if session.brief.scope.startswith(_AREA_SCOPE) and area in originals:
            session = replace(session, brief=replace(
                session.brief, scope=_AREA_SCOPE + originals[area]))
        written = export_repo_config(session, Path(args.repo))
    except ValueError as error:
        return _fail(_printable(error))
    kept = [name for name, value in (("excluded paths", overrides.exclude_paths),
                                     ("renamed areas", overrides.rename_areas),
                                     ("focus", overrides.focus_area)) if value]
    if kept:
        print(f"Only in the session, as the exported files cannot hold them: {', '.join(kept)}")
    return _report(", ".join(path.name for path in written), Path(args.repo))


def _agent(args: argparse.Namespace) -> int:
    if not args.target_repo or not Path(args.target_repo).is_dir():
        return _fail(f"target is not a directory: {args.target_repo!r}")
    for option in ("out", "session_file"):
        if getattr(args, option) == "":
            return _fail(f"--{option.replace('_', '-')} must not be empty")
    repo = Path(args.target_repo)
    session_path = None if args.session_file is None else Path(args.session_file)
    try:
        config = replace(load_agent_config(), **{
            key: getattr(args, key) for key in ("backend", "profile")
            if getattr(args, key) is not None})
        if session_path is not None and os.path.lexists(session_path):
            brief = load_session(session_path).brief
        else:
            brief = load_brief(repo_root=repo)
        changes = _brief_options(args)
        if args.design is not None:
            changes["design"] = _design_for(repo, args.design)
        brief = replace(brief, **changes)
        profile = atlas_profile(repo, brief)
        _warn_contrast(profile)
        result = run_atlas_agent(
            repo, brief=brief, config=config, publisher=LocalDirPublisher(Path(args.out)),
            session_path=session_path, feedback=args.feedback, profile=profile,
            write_blueprint=args.write_blueprint)
    except (ValueError, AgentRunError) as error:
        return _fail(_printable(error))
    if args.json:
        print(_json(result.to_dict()), end="")
        return 0
    return _report_agent(result, Path(args.out), session_path)


def _report_agent(result: AgentRunResult, out: Path, session_path: Path | None) -> int:
    for issue in result.summary["warnings"]:
        print(_printable(f"repo-atlas: warning: [{issue['rule']}] {issue['message']}"),
              file=sys.stderr)
    for notice in result.summary["notices"]:
        print(f"repo-atlas: notice: {_printable(notice)}", file=sys.stderr)
    print(f"{result.backend} wrote a valid blueprint in {result.validation_rounds} round(s)")
    _report(", ".join(result.artifacts), out)
    if session_path is not None:
        _report(f"session {result.rev_id}", session_path)
    return 0


def _session(args: argparse.Namespace) -> int:
    return args.run(args)


_COMMANDS = {
    "init-profile": (_init_parser, _init_profile),
    "export-style": (_export_parser, _export_style),
    "export-images": (_images_parser, _export_images),
    "check-style": (_check_parser, _check_style),
    "session": (_session_parser, _session),
    "context": (_context_parser, _context),
    "import-mermaid": (_import_parser, _import_mermaid),
    "validate-arch": (_validate_parser, _validate_arch),
    "agent": (_agent_parser, _agent),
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
