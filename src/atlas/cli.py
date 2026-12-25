"""Command-line interface: analyze a repository and write its reports.

``init-profile`` and ``export-style`` manage the design profiles of the reports,
and ``check-style`` checks an artifact against one. ``check-layout`` checks the geometry of
the diagrams in a report or a figure. ``session`` keeps the choices behind
the reports in a file, so that they can be refined step by step. ``context`` prints what
the author of a blueprint has to know, and ``validate-arch`` checks the blueprint.
``import-mermaid`` makes a blueprint of a Mermaid flowchart.
``diff`` compares the architecture of two commits, or of a commit and the working tree.
``export-images`` writes the diagrams as figures for a document or for slides.
``agent`` has Claude or Codex write the blueprint, and makes the reports of it.
``catalog`` manages an optional shared catalog of design profiles, see ``--design-ref``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict, replace
from pathlib import Path

from atlas import __version__
from atlas.analysis.system_map import AREAS_FILENAME, DETAIL_LEVELS, STORY_FILENAME
from atlas.blueprint.mermaid_import import MODES
from atlas.blueprint.spec import ARCH_FILENAME
from atlas.cartographer import (
    BACKENDS,
    AgentRunError,
    AgentRunResult,
    LocalDirPublisher,
    load_agent_config,
    run_atlas_agent,
)
from atlas.cartographer.config import _BOUNDS, _ENVIRONMENT, CONFIG_FILENAME, AgentConfig
from atlas.cartographer.publish import encode_artifact
from atlas.catalog import (
    DESIGN_SYSTEM_KIND,
    LocalCatalogResolver,
    S3CatalogResolver,
    create_catalog_resolver,
    resolve_design_profile,
)
from atlas.catalog_admin import (
    ALLOWED_REGIONS_ENV,
    REGION_ENV,
    block_catalog_artifact,
    catalog_config,
    publish_design_bundle,
    validate_design_bundle,
)
from atlas.common.files import read_repo_json, resolve_local
from atlas.datum import validate_arch_spec
from atlas.output.design import (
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
from atlas.output.export import (
    SCALES,
    TARGET_SIZES,
    THEMES,
    ExportError,
    export_figures,
    older_charts,
)
from atlas.output.layout_check import check_layout
from atlas.output.reports import atlas_profile, render_reports
from atlas.output.style_lint import lint_file
from atlas.project.brief import (
    AREA_PREFIX,
    AUDIENCES,
    BRIEF_FILENAME,
    SCOPES,
    TARGETS,
    AtlasBrief,
    load_brief,
)
from atlas.project.content import AtlasContent, load_content
from atlas.project.session import (
    AtlasSession,
    create_session,
    export_repo_config,
    load_session,
    refine_session,
    save_session,
)
from atlas.runtime_config import (
    AGENTCORE_BACKEND,
    BEDROCK_BACKEND,
    LOCAL_BACKENDS,
    RUNTIME_FILENAME,
    RuntimeConfig,
    enforce_atlas_runtime,
    is_in_git,
    load_runtime_config,
)
from atlas.survey import (
    build_llm_context,
    diff_repo_refs,
    import_mermaid,
    render_diff_html,
    render_diff_markdown,
)

# In the current directory, as is any relative path that --out names.
DEFAULT_OUT = "atlas-out"
SESSION_FILENAME = "atlas-session.json"
CATALOG_ENV = "ATLAS_CATALOG_SOURCE"
_AGENTCORE_OPTIONS = ("agentcore_runtime_arn", "agentcore_region", "agentcore_allowed_regions")


def _depth(value: str) -> int:
    try:
        depth = int(value)
    except ValueError:
        depth = -1
    if depth < 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer, not {value!r}")
    return depth


def _add_out(parser: argparse.ArgumentParser, contents: str) -> None:
    parser.add_argument(
        "--out",
        default=DEFAULT_OUT,
        metavar="DIR",
        help=f"directory for {contents} (default: %(default)s in the current directory)",
    )


def _add_design(parser: argparse.ArgumentParser, default: str) -> None:
    parser.add_argument(
        "--design",
        metavar="PRESET|PATH",
        help=f"design profile: {', '.join(BUILTIN_PRESETS)} or a JSON file "
        f"(default: {default})",
    )


def _add_catalog(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--catalog",
        metavar="SOURCE",
        help="catalog of design profiles: a directory or s3://<bucket>[/<prefix>], which needs "
        f"boto3, {REGION_ENV} and {ALLOWED_REGIONS_ENV} (default: {CATALOG_ENV})",
    )


def _add_design_ref(parser: argparse.ArgumentParser) -> None:
    _add_catalog(parser)
    parser.add_argument(
        "--design-ref",
        metavar="REF",
        help="design profile <namespace>/<name>@<X.Y.Z> of the catalog, instead of --design",
    )
    parser.add_argument(
        "--expected-design-sha256",
        metavar="HEX",
        help="fail unless the profile of --design-ref has this digest",
    )


def _add_runtime(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--runtime-config",
        metavar="PATH",
        help=f"{RUNTIME_FILENAME} with the mode and the permissions of 'atlas agent', outside of "
        "any Git repository (default: RUNEWRIGHT_MODE and its related variables, else the file "
        "in RUNEWRIGHT_CONFIG_DIR or the user's config directory, if any)",
    )


def _keep_abbreviations(parser: argparse.ArgumentParser, option: str, shortest: str) -> None:
    """Let ``option`` be shortened down to ``shortest``, although others start like it too."""
    action = next(a for a in parser._actions if option in a.option_strings)
    parser.add_argument(
        *(option[:length] for length in range(len(shortest), len(option))),
        dest=action.dest,
        action="append" if action.default == [] else "store",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )


def _add_brief(parser: argparse.ArgumentParser, default: str) -> None:
    # AtlasBrief checks the values, as it does for those that come from a file.
    parser.add_argument(
        "--audience",
        metavar="AUDIENCE",
        help=f"who the report is for: {', '.join(AUDIENCES)} (default: {default})",
    )
    parser.add_argument(
        "--target",
        metavar="TARGET",
        help=f"where the atlas is shown: {', '.join(TARGETS)} (default: {default})",
    )
    parser.add_argument(
        "--scope",
        metavar="SCOPE",
        help=f"what it is about: {', '.join(SCOPES)} or {AREA_PREFIX}<name> "
        f"(default: {default})",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas",
        description="Visualize a Python repository's architecture, flows and dependencies.",
        epilog="Other commands: 'atlas init-profile' writes a starter design profile, "
        "'atlas export-style' writes a profile's CSS and style guide, "
        "'atlas check-style' checks a file against a profile, "
        "'atlas check-layout' checks the geometry of the diagrams in a file, "
        "'atlas export-images' writes the diagrams as SVG, PNG or JPEG figures, "
        "'atlas session' refines the reports step by step, "
        "'atlas agent' has Claude, Codex or Bedrock write the blueprint, "
        "'atlas context' prints the facts for a blueprint, "
        "'atlas import-mermaid' makes one of a Mermaid flowchart, "
        "'atlas validate-arch' checks one, "
        "'atlas diff' compares the architecture of two commits and "
        "'atlas catalog' manages a shared catalog of design profiles. "
        "Use a path such as ./init-profile to analyze a directory of that name.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "target_repo",
        help="directory of the repository to analyze; its files "
        f"{AREAS_FILENAME} and {STORY_FILENAME}, if any, set the areas "
        "and the words of the system map, and "
        f"{ARCH_FILENAME} the architecture and flow diagrams",
    )
    _add_out(
        parser,
        "graph.json, report.md and report.html; for the "
        f"targets {' and '.join(TARGET_SIZES)} also architecture.svg, "
        "flowchart.svg and flowchart-2.svg and so on for the detail charts of a "
        "blueprint, and a PNG of each if Edge or Chrome is installed",
    )
    parser.add_argument(
        "--max-depth",
        type=_depth,
        default=4,
        metavar="N",
        help="how many calls deep to trace each flow (default: %(default)s)",
    )
    # build_map checks both names: a wrong one is an error in the content, not in the usage.
    parser.add_argument(
        "--detail",
        default=DETAIL_LEVELS[0],
        metavar="LEVEL",
        help="how much the system map lists in each area: "
        f"{', '.join(DETAIL_LEVELS)} (default: %(default)s)",
    )
    parser.add_argument(
        "--expand",
        action="append",
        default=[],
        metavar="AREA",
        help="list all files of this area on the system map; may be repeated",
    )
    parser.add_argument(
        "--brief",
        metavar="PATH",
        help="JSON file with the audience, target, scope and design; a path "
        "of a design in it is relative to the repository "
        f"(default: the repository's {BRIEF_FILENAME}, if any)",
    )
    _add_brief(parser, "that of the brief")
    _add_design(
        parser,
        f"that of the brief, else the repository's {PROFILE_FILENAME}, else {DEFAULT_PRESET}",
    )
    _add_design_ref(parser)
    _add_runtime(parser)
    _keep_abbreviations(parser, "--design", "--des")
    _keep_abbreviations(parser, "--expand", "--e")
    return parser


def _init_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas init-profile", description="Write a starter design profile."
    )
    parser.add_argument(
        "path", help=f"JSON file to create, or a directory to create {PROFILE_FILENAME} in"
    )
    parser.add_argument(
        "--name", default="custom", help="name of the profile (default: %(default)s)"
    )
    parser.add_argument(
        "--extends",
        default=DEFAULT_PRESET,
        metavar="PRESET|PATH",
        help="profile to inherit from; a path is relative to the new file "
        "(default: %(default)s)",
    )
    return parser


def _export_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas export-style",
        description="Write a design profile as CSS tokens, a style guide and JSON.",
    )
    _add_out(parser, "tokens.css, STYLE-GUIDE.md and profile.json")
    _add_design(parser, DEFAULT_PRESET)
    _add_design_ref(parser)
    _keep_abbreviations(parser, "--design", "--d")
    return parser


def _check_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas check-style",
        description="Check an HTML, SVG or CSS file against a design profile. "
        "The exit status is 1 if there are violations.",
    )
    parser.add_argument("file", help="file to check")
    _add_design(parser, DEFAULT_PRESET)
    _add_design_ref(parser)
    _keep_abbreviations(parser, "--design", "--d")
    parser.add_argument("--json", action="store_true", help="print the violations as a JSON list")
    return parser


def _layout_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas check-layout",
        description="Check the diagrams in a report.html or an SVG file for boxes, lines and "
        "labels that overlap, do not fit or are cut off, for text that is too small to read, and "
        "for an architecture or a flow chart whose arrows cross too often. The exit status is 1 "
        "if there are errors.",
    )
    parser.add_argument("artifact_path", help="HTML or SVG file to check")
    parser.add_argument(
        "--strict", action="store_true", help="the exit status is 1 for warnings as well"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the result as a JSON object, also with how often the arrows of each "
        "diagram cross",
    )
    return parser


def _images_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas export-images",
        description="Write the architecture and the flow of a repository as standalone "
        "figures: architecture.svg, flowchart.svg and flowchart-2.svg and so on for the "
        "detail charts of a blueprint, and a PNG of each.",
    )
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    _add_out(parser, "the figures")
    parser.add_argument(
        "--format",
        choices=("svg", "png", "jpeg"),
        help="svg for the SVG files only, png or jpeg for raster images as well, "
        "which needs Edge or Chrome (default: png if --target or the brief "
        "names a target for figures and a browser is installed, else svg)",
    )
    parser.add_argument(
        "--target",
        choices=tuple(TARGET_SIZES),
        help="what the figures are sized for (default: that of the "
        f"repository's {BRIEF_FILENAME}, else design-doc)",
    )
    parser.add_argument(
        "--theme",
        choices=THEMES,
        default=THEMES[0],
        help="colors of the figures (default: %(default)s)",
    )
    parser.add_argument(
        "--scale",
        type=int,
        choices=SCALES,
        default=2,
        help="pixels of a PNG or JPEG per pixel of the figure: 1 for a small preview, "
        "2 to stay sharp (default: %(default)s)",
    )
    _add_design(
        parser,
        f"that of the brief, else the repository's {PROFILE_FILENAME}, else {DEFAULT_PRESET}",
    )
    return parser


def _context_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas context",
        description=f"Print what the author of {ARCH_FILENAME} has to know: the project, its "
        "areas and their connections, entrypoints and external signals.",
    )
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument(
        "--json",
        action="store_true",
        help=f"print everything as a JSON object, with the schema of {ARCH_FILENAME}",
    )
    return parser


def _validate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas validate-arch",
        description="Check the blueprint of a repository's architecture and flow. "
        "The exit status is 1 if it is not valid.",
    )
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    parser.add_argument(
        "--arch",
        metavar="FILE",
        help=f"blueprint to check (default: the repository's {ARCH_FILENAME})",
    )
    parser.add_argument(
        "--strict", action="store_true", help="a blueprint with warnings is not valid either"
    )
    parser.add_argument("--json", action="store_true", help="print the result as a JSON object")
    return parser


def _import_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas import-mermaid",
        description=f"Convert a Mermaid flowchart into a blueprint, see {ARCH_FILENAME}.",
    )
    parser.add_argument("file", help="Mermaid file (.mmd) with a flowchart or graph")
    parser.add_argument(
        "--out",
        metavar="PATH",
        help="JSON file to write, which replaces an existing one (default: print the JSON)",
    )
    parser.add_argument(
        "--mode",
        choices=MODES,
        default=MODES[0],
        help="arch for an architecture, flow for a flow, auto for a flow if the "
        "chart has a decision, or runs from top to bottom and has an oval, "
        "else an architecture (default: %(default)s)",
    )
    return parser


def _diff_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas diff",
        description="Compare the architecture of a repository at two Git refs: its areas, "
        "modules, imports between areas and import cycles. The repository is only read.",
    )
    parser.add_argument("target_repo", metavar="repo", help="directory of the repository")
    parser.add_argument("base_ref", help="commit, branch or tag to compare with")
    parser.add_argument(
        "head_ref",
        nargs="?",
        help="commit, branch or tag with the changes (default: the working tree)",
    )
    parser.add_argument(
        "--scope",
        choices=SCOPES,
        default=SCOPES[0],
        help="full-repo includes tests and docs that are not on the map (default: %(default)s)",
    )
    _add_design(
        parser,
        f"that of the brief, else the repository's {PROFILE_FILENAME}, else {DEFAULT_PRESET}; "
        "for html only",
    )
    parser.add_argument(
        "--out",
        metavar="FILE",
        help="file to write, which replaces an existing one (default: print the report)",
    )
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument(
        "--format",
        choices=("md", "html", "json"),
        default="md",
        help="md for Markdown with a Mermaid diagram, html for a page in the design profile, "
        "or json (default: %(default)s)",
    )
    formats.add_argument(
        "--json", action="store_const", const="json", dest="format", help="same as --format json"
    )
    parser.add_argument(
        "--fail-on-new-cycles",
        action="store_true",
        help="the exit status is 1 if there are import cycles that the base does not have",
    )
    return parser


def _rename(value: str) -> tuple[str, str]:
    old, equals, new = value.partition("=")
    if not equals or not old.strip() or not new.strip():
        raise argparse.ArgumentTypeError(f"must be OLD=NEW, not {value!r}")
    return old.strip(), new.strip()


def _session_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas session",
        description="Refine the reports of a repository step by step. A session file keeps "
        "the choices and the feedback, and never the reports themselves.",
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    start = commands.add_parser("start", help="write the reports and a new session file")
    start.add_argument("target_repo", help="directory of the repository to analyze")
    start.add_argument(
        "--session-file",
        metavar="PATH",
        help=f"session file to create (default: {SESSION_FILENAME} in the --out directory)",
    )
    start.set_defaults(run=_start_session)

    refine = commands.add_parser(
        "refine", help="change the choices of a session and write the reports again"
    )
    refine.add_argument("session_file", help="session file to update")
    refine.add_argument(
        "--feedback",
        required=True,
        metavar="TEXT",
        help="why the reports change; kept in the session",
    )
    refine.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="leave out this file or folder of the repository; may be repeated",
    )
    refine.add_argument(
        "--rename",
        action="append",
        default=[],
        type=_rename,
        metavar="OLD=NEW",
        help="rename an area; may be repeated",
    )
    refine.add_argument("--focus", metavar="AREA", help="mark this area as where to start")
    refine.set_defaults(run=_refine_session)

    for command, default in (
        (start, f"that of the repository's {BRIEF_FILENAME}, if any"),
        (refine, "that of the session"),
    ):
        _add_out(
            command,
            "graph.json, report.md and report.html, and for "
            f"the targets {' and '.join(TARGET_SIZES)} the figures",
        )
        _add_brief(command, default)
        _add_design(command, default)

    export = commands.add_parser("export", help="write the choices of a session into a repository")
    export.add_argument("session_file", help="session file to read")
    export.add_argument(
        "--repo",
        required=True,
        metavar="DIR",
        help=f"directory for {BRIEF_FILENAME} and {STORY_FILENAME}",
    )
    export.set_defaults(run=_export_session)
    return parser


def _agent_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas agent",
        description="Have an agent write the blueprint of a repository, check it, and write "
        "the reports. The local backends use the subscription that their command "
        "line is logged in to, and never an API key.",
    )
    parser.add_argument("target_repo", help="directory of the repository to analyze")
    _add_out(
        parser,
        "the reports, the blueprint and, for the targets "
        f"{' and '.join(TARGET_SIZES)}, the figures",
    )
    parser.add_argument(
        "--backend",
        choices=BACKENDS,
        help=f"what runs the agent (default: that of the agent config, else {BACKENDS[0]})",
    )
    parser.add_argument(
        "--profile",
        metavar="DIR",
        help="configuration directory of the command line of the backend, for "
        "another login (default: that of the agent config, if any)",
    )
    parser.add_argument(
        "--agentcore-runtime-arn",
        metavar="ARN",
        help="AgentCore Runtime of the backend agentcore, which gets facts about the "
        "repository but no access to it (default: that of the agent config)",
    )
    parser.add_argument(
        "--agentcore-region",
        metavar="REGION",
        help="region of that runtime (default: that of the agent config, else AWS_REGION)",
    )
    parser.add_argument(
        "--agentcore-allowed-regions",
        metavar="REGIONS",
        help="regions that may be used for it, with commas between them; required, unless the "
        "agent config or the runtime config has them",
    )
    default = f"that of the session, else of the repository's {BRIEF_FILENAME}, if any"
    _add_brief(parser, default)
    _keep_abbreviations(parser, "--audience", "--a")
    _add_design(parser, default)
    _add_design_ref(parser)
    _add_runtime(parser)
    _keep_abbreviations(parser, "--design", "--d")
    parser.add_argument(
        "--session-file",
        metavar="PATH",
        help="session file to continue, or to create if there is none; in the "
        "--out directory, the agent improves its last blueprint",
    )
    parser.add_argument("--feedback", metavar="TEXT", help="what the agent should change")
    parser.add_argument(
        "--write-blueprint",
        action="store_true",
        help=f"also save the blueprint as the repository's {ARCH_FILENAME}, "
        "which replaces an existing one",
    )
    parser.add_argument("--json", action="store_true", help="print the result as a JSON object")
    return parser


def _catalog_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas catalog",
        description="Manage a shared catalog of design profiles, which --design-ref uses.",
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    validate = commands.add_parser("validate", help="check a bundle without publishing it")
    validate.set_defaults(run=_validate_bundle)
    publish = commands.add_parser("publish", help="check a bundle and add it to the catalog")
    publish.set_defaults(run=_publish_bundle)
    for command in (validate, publish):
        command.add_argument(
            "bundle_dir", help="directory with manifest.toml, design.json and any other files"
        )

    block = commands.add_parser("block", help="keep a published version from being used")
    block.add_argument("ref", help="version to block: <namespace>/<name>@<X.Y.Z>")
    block.add_argument(
        "--status-code", required=True, metavar="CODE", help="short reason, such as WITHDRAWN"
    )
    block.add_argument(
        "--status-message", required=True, metavar="TEXT", help="what users should do instead"
    )
    block.set_defaults(run=_block_artifact)

    listing = commands.add_parser("list", help="list the design profiles of the catalog")
    listing.add_argument(
        "--include-blocked",
        action="store_true",
        help="also list those that are blocked, or extend one that is",
    )
    listing.add_argument("--json", action="store_true", help="print the entries as a JSON list")
    listing.set_defaults(run=_list_artifacts)

    for command in (validate, publish, block, listing):
        _add_catalog(command)
    return parser


def _warn_contrast(profile: DesignProfile) -> None:
    """Warn about colors that are faint or alike, unless ``profile`` is a preset itself."""
    if any(profile is preset for preset in BUILTIN_PRESETS.values()):
        return
    for message in weak_contrast(profile):
        print(f"atlas: warning: {message}", file=sys.stderr)


def _printable(text: object) -> str:
    """``text`` with anything a terminal may not print, or may obey, escaped."""
    return "".join(c if " " <= c <= "~" else ascii(c)[1:-1] for c in str(text))


def _fail(message: object) -> int:
    # It may quote names and contents from the repository.
    print(f"atlas: error: {_printable(message)}", file=sys.stderr)
    return 1


def _repository(path: str) -> Path:
    # Path("") means the current directory, which an empty argument does not.
    if not path or not Path(path).is_dir():
        raise ValueError(f"target is not a directory: {path!r}")
    return Path(path)


def _check_given(args: argparse.Namespace, *options: str) -> None:
    """Raise ``ValueError`` if one of ``options`` is there without a value."""
    for option in options:
        if getattr(args, option) == "":
            raise ValueError(f"--{option.replace('_', '-')} must not be empty")


def _chosen_profile(args: argparse.Namespace, repo: Path, brief: AtlasBrief) -> DesignProfile:
    return atlas_profile(repo, brief) if args.design is None else load_profile(args.design)


def _catalog_source(args: argparse.Namespace) -> str | None:
    _check_given(args, "catalog")
    return args.catalog if args.catalog is not None else os.environ.get(CATALOG_ENV) or None


def _required_catalog(args: argparse.Namespace) -> str:
    source = _catalog_source(args)
    if source is None:
        raise ValueError(f"no catalog given; use --catalog or set {CATALOG_ENV}")
    return source


def _catalog_resolver(source: str) -> LocalCatalogResolver | S3CatalogResolver:
    return create_catalog_resolver(catalog_config(source), tool_version=__version__)


def _catalog_profile(args: argparse.Namespace) -> DesignProfile | None:
    """The profile of ``--design-ref``, or None if no option asks for a catalog.

    Whatever goes wrong is an error, so that no other profile is used in its place.
    """
    _check_given(args, "catalog", "design_ref", "expected_design_sha256")
    if args.design_ref is None:
        for option, value in (
            ("--catalog", args.catalog),
            ("--expected-design-sha256", args.expected_design_sha256),
        ):
            if value is not None:
                raise ValueError(f"{option} needs --design-ref")
        return None
    if args.design is not None:
        raise ValueError("--design and --design-ref cannot be used together")
    profile, _, warnings = resolve_design_profile(
        _catalog_resolver(_required_catalog(args)),
        args.design_ref,
        expected_sha256=args.expected_design_sha256,
    )
    for warning in warnings:
        print(f"atlas: warning: {_printable(warning)}", file=sys.stderr)
    return profile


def _report(names: str, path: Path) -> int:
    print(f"Wrote {names} to {_printable(path)}")
    return 0


def _json(data: dict | list) -> str:
    return json.dumps(data, indent=2) + "\n"


def _write(out: Path, files: Mapping[str, str | bytes]) -> int:
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (out / name).write_bytes(encode_artifact(content))
    if notice := older_charts(out, files):
        print(f"atlas: notice: {_printable(notice)}", file=sys.stderr)
    return _report(", ".join(files), out)


def _brief_options(args: argparse.Namespace) -> dict[str, str]:
    """The fields of the brief that were given as options, except for the design."""
    return {
        key: getattr(args, key)
        for key in ("audience", "target", "scope")
        if getattr(args, key) is not None
    }


def _runtime(args: argparse.Namespace) -> RuntimeConfig | None:
    _check_given(args, "runtime_config")
    return load_runtime_config(config_path=args.runtime_config)


def _analyze(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "out")
    runtime = _runtime(args)  # not needed here, but a mistake in it should not go unnoticed
    brief = replace(load_brief(args.brief, repo_root=repo), **_brief_options(args))
    profile = _catalog_profile(args) or _chosen_profile(args, repo, brief)
    content = load_content(
        repo, brief=brief, max_depth=args.max_depth, detail=args.detail, expand=args.expand
    )
    files: dict[str, str | bytes] = {**render_reports(content, profile)}
    if brief.target in TARGET_SIZES:
        files |= _figures(content, profile)
    _warn_contrast(profile)
    status = _write(Path(args.out), files)
    if runtime is None:
        print(f"atlas: notice: no {RUNTIME_FILENAME} found; using the defaults", file=sys.stderr)
    return status


def _figures(
    content: AtlasContent,
    profile: DesignProfile,
    *,
    theme: str = THEMES[0],
    png: bool = True,
    image_format: str = "png",
    scale: int = 2,
) -> dict[str, bytes]:
    """The figures of ``content``; only the SVG files, with a notice, if no image can be made."""
    files, notice = export_figures(
        content,
        profile,
        theme=theme,
        png=png,
        image_format=image_format,
        scale=scale,
    )
    if notice:
        print(f"atlas: notice: {_printable(notice)}", file=sys.stderr)
    return files


def _export_images(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "out")
    brief = load_brief(repo_root=repo)
    if args.target is not None:
        brief = replace(brief, target=args.target)
    profile = _chosen_profile(args, repo, brief)
    files = _figures(
        load_content(repo, brief=brief),
        profile,
        theme=args.theme,
        png=brief.target in TARGET_SIZES if args.format is None else args.format != "svg",
        image_format="jpeg" if args.format == "jpeg" else "png",
        scale=args.scale,
    )
    _warn_contrast(profile)
    return _write(Path(args.out), files)


def _init_profile(args: argparse.Namespace) -> int:
    if not args.path:
        return _fail("path must not be empty")
    path = Path(args.path)
    if path.is_dir():
        path /= PROFILE_FILENAME
    content = _json(create_profile_template(args.name, extends=args.extends))
    if args.extends not in BUILTIN_PRESETS:
        load_profile(path.parent / args.extends)  # check it before writing
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(content)
    except FileExistsError:
        return _fail(f"file already exists: {str(path)!r}")
    return _report("design profile", path)


def _export_style(args: argparse.Namespace) -> int:
    _check_given(args, "out")
    profile = _catalog_profile(args) or load_profile(args.design)
    _warn_contrast(profile)
    exported = profile.filled()
    if profile.extends not in BUILTIN_PRESETS:
        # The export is complete, and a relative parent path would not resolve there.
        exported = replace(exported, extends=None)
    return _write(
        Path(args.out),
        {
            "tokens.css": render_tokens_css(profile),
            "STYLE-GUIDE.md": render_style_guide_md(profile),
            "profile.json": _json(exported.to_dict()),
        },
    )


def _check_style(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not args.file or not path.is_file():
        return _fail(f"not a file: {args.file!r}")
    profile = _catalog_profile(args) or load_profile(args.design)
    try:
        violations = lint_file(path, profile)
    except UnicodeDecodeError as error:
        return _fail(f"{args.file!r} is not UTF-8 text: {error}")
    if args.json:
        print(_json([violation.to_dict() for violation in violations]), end="")
    else:
        for found in violations:
            print(
                _printable(f"{path}:{found.line}: [{found.rule}] {found.message}: {found.snippet}")
            )
        print(
            _printable(
                f"{len(violations) or 'No'} style violation(s) in {path} "
                f"(profile: {profile.name})"
            )
        )
    return 1 if violations else 0


def _check_layout(args: argparse.Namespace) -> int:
    path = Path(args.artifact_path)
    if not args.artifact_path or not path.is_file():
        return _fail(f"not a file: {args.artifact_path!r}")
    try:
        report = check_layout(path)
    except UnicodeDecodeError as error:
        return _fail(f"{args.artifact_path!r} is not UTF-8 text: {error}")
    if args.json:
        print(_json(report.to_dict()), end="")
    else:
        for issue in report.issues:
            print(_printable(f"{issue.severity}: {issue.diagram}: [{issue.rule}] {issue.message}"))
            print(_printable(f"  fix: {issue.suggested_fix}"))
        errors = sum(issue.severity == "error" for issue in report.issues)
        print(
            _printable(
                f"{errors} error(s), {len(report.issues) - errors} warning(s) in "
                f"{report.diagrams_checked} diagram(s) of {path}"
            )
        )
    return 0 if (report.strict_valid if args.strict else report.valid) else 1


def _context(args: argparse.Namespace) -> int:
    context = build_llm_context(_repository(args.target_repo))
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
            + (f" - {area['doc']}" if area["doc"] else "")
            for area in context["areas"]
        ],
        "Top connections": [
            f"{c['source']} -> {c['target']}: {c['imports']} import(s)"
            for c in context["top_connections"]
        ],
        "Entrypoints": [f"{entry['label']} in {entry['path']}" for entry in context["entrypoints"]],
        "External signals": [
            f"{category}: "
            + ", ".join(f"{signal['name']} ({signal['file_count']} file(s))" for signal in signals)
            for category, signals in context["external_signals"].items()
            if signals
        ],
    }
    for title, items in sections.items():
        lines += ["", f"{title}:", *(f"  {item}" for item in items or ["none"])]
    return [*lines, "", f"Use --json for everything, with the schema of {ARCH_FILENAME}."]


def _validate_arch(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "arch")
    result = validate_arch_spec(
        repo, arch_path=None if args.arch is None else Path(args.arch), strict=args.strict
    )
    if args.json:
        print(_json(result.to_dict()), end="")
    else:
        for issue in (*result.errors, *result.warnings, *result.advice):
            print(_printable(f"{issue.level}: [{issue.rule}] {issue.message}"))
        print(
            f"The blueprint is {'valid' if result.valid else 'not valid'}: "
            f"{len(result.errors)} error(s), {len(result.warnings)} warning(s)"
            + (f", {len(result.advice)} piece(s) of advice" if result.advice else "")
        )
    return 0 if result.valid else 1


def _import_mermaid(args: argparse.Namespace) -> int:
    if not args.file or not Path(args.file).is_file():
        return _fail(f"not a file: {args.file!r}")
    _check_given(args, "out")
    try:
        text = Path(args.file).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        return _fail(f"{args.file!r} is not UTF-8 text: {error}")
    content = _json(import_mermaid(text, mode=args.mode))
    if args.out is None:
        print(content, end="")
        return 0
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_artifact(content))
    return _report("blueprint", path)


def _diff(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "out")
    # Before the comparison, which takes longer, so that a wrong design fails at once.
    profile = (
        _chosen_profile(args, repo, load_brief(repo_root=repo)) if args.format == "html" else None
    )
    diff = diff_repo_refs(repo, args.base_ref, args.head_ref, scope=args.scope)
    if profile is not None:
        _warn_contrast(profile)
        content = render_diff_html(diff, profile)
    elif args.format == "json":
        content = _json(diff.to_dict())
    else:
        content = render_diff_markdown(diff)
    if args.out is None:
        _print_artifact(content)
    else:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encode_artifact(content))
        _report("architecture diff", path)
    if args.fail_on_new_cycles and diff.has_new_cycles:
        return _fail(f"{len(diff.cycles_added)} new import cycle(s)")
    return 0


def _print_artifact(content: str) -> None:
    """Print a document as UTF-8, whatever the encoding of a redirected output is."""
    encoded = encode_artifact(content)
    binary = getattr(sys.stdout, "buffer", None)
    if binary is None:  # replaced by a stream of text
        sys.stdout.write(encoded.decode("utf-8"))
        return
    sys.stdout.flush()
    binary.write(encoded)
    binary.flush()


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
    files = {name: encode_artifact(text) for name, text in render_reports(content, profile).items()}
    if session.brief.target in TARGET_SIZES:
        files |= _figures(content, profile)
    _warn_contrast(profile)
    return files


def _start_session(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "out", "session_file")
    out = Path(args.out)
    path = out / SESSION_FILENAME if args.session_file is None else Path(args.session_file)
    if os.path.lexists(path):  # it may hold the history of another session
        return _fail(
            f"session file already exists: {path}; use "
            "'atlas session refine' or another --session-file"
        )
    changes = _brief_options(args)
    if args.design is not None:
        changes["design"] = _design_for(repo, args.design)
    session = create_session(repo, brief=replace(load_brief(repo_root=repo), **changes))
    _write(out, _render_session(session))
    save_session(session, path)
    return _report("session", path)


def _refine_session(args: argparse.Namespace) -> int:
    _check_given(args, "out")
    path = Path(args.session_file)
    session = load_session(args.session_file)
    repo = Path(session.repo_root)
    if not repo.is_dir():
        return _fail(f"the session's repository is not a directory: {repo}")
    brief: dict[str, str] = _brief_options(args)
    if args.design is not None:
        brief["design"] = _design_for(repo, args.design)
    # A patch replaces a whole value, so these start from what the session has.
    overrides: dict[str, object] = {}
    if args.exclude:
        overrides["exclude_paths"] = list(
            dict.fromkeys((*session.overrides.exclude_paths, *args.exclude))
        )
    if args.rename:
        overrides["rename_areas"] = _merged_renames(
            dict(session.overrides.rename_areas), args.rename
        )
    if args.focus is not None:
        overrides["focus_area"] = args.focus

    def refined(hashes: dict[str, str]) -> AtlasSession:
        return refine_session(
            session,
            feedback=args.feedback,
            brief_patch=brief,
            overrides_patch=overrides,
            artifact_hashes=hashes,
        )

    files = _render_session(refined({}))
    result = refined({name: hashlib.sha256(content).hexdigest() for name, content in files.items()})
    _write(Path(args.out), files)
    save_session(result, path)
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
    session = load_session(args.session_file)
    overrides = session.overrides
    # Renames are not exported, so an area has its own name again.
    originals = {new: old for old, new in dict(overrides.rename_areas).items()}
    area = session.brief.scope.removeprefix(AREA_PREFIX)
    if session.brief.scope.startswith(AREA_PREFIX) and area in originals:
        session = replace(
            session, brief=replace(session.brief, scope=AREA_PREFIX + originals[area])
        )
    written = export_repo_config(session, Path(args.repo))
    kept = [
        name
        for name, value in (
            ("excluded paths", overrides.exclude_paths),
            ("renamed areas", overrides.rename_areas),
            ("focus", overrides.focus_area),
        )
        if value
    ]
    if kept:
        print(f"Only in the session, as the exported files cannot hold them: {', '.join(kept)}")
    return _report(", ".join(path.name for path in written), Path(args.repo))


def _runtime_agent_config(
    runtime: RuntimeConfig, options: Mapping[str, str], env: Mapping[str, str]
) -> AgentConfig:
    """The settings of the agent within ``runtime``, or an error if it does not allow them.

    The settings of ``runtime`` come first, then ``options``, ``env`` and the agent config. One
    that is in a Git repository can only lower the limits, as whoever wrote it may be anyone.
    """
    load_agent_config(env=env)  # refuses an invalid file, whatever is used of it
    local = read_repo_json(resolve_local(Path()), CONFIG_FILENAME) or {}
    limits = {key: local[key] for key in _BOUNDS if key in local}
    if local.keys() - limits.keys() and is_in_git(Path()):
        ignored = ", ".join(sorted(local.keys() - limits.keys()))
        print(
            f"atlas: notice: {CONFIG_FILENAME} is in a Git repository, so the runtime config "
            f"does not let it set: {ignored}",
            file=sys.stderr,
        )
        local = limits
    bedrock = runtime.bedrock
    chosen = {
        "backend": BEDROCK_BACKEND if runtime.mode == "bedrock" else LOCAL_BACKENDS[0],
        **local,
        **{key: env[name] for name, key in _ENVIRONMENT.items() if env.get(name)},
        **options,
    }
    for key, value in (
        ("bedrock_model_id", bedrock.model_id),
        ("aws_region", bedrock.region),
        ("aws_profile", bedrock.aws_profile),
    ):
        if value is not None:
            chosen[key] = value
    config = AgentConfig.from_dict(chosen)
    region = config.aws_region
    if config.backend == AGENTCORE_BACKEND:
        region = config.agentcore_region or region
        if not config.agentcore_allowed_regions:
            allowed = bedrock.allowed_regions or tuple(filter(None, (bedrock.region,)))
            config = replace(config, agentcore_allowed_regions=allowed)
    permissions = enforce_atlas_runtime(
        runtime,
        backend=config.backend,
        bedrock_model_id=config.bedrock_model_id,
        aws_region=region,
    )
    ceilings = {key: getattr(permissions, key) for key in _BOUNDS}
    return replace(
        config, **{key: min(most, limits.get(key, most)) for key, most in ceilings.items()}
    )


def _agent(args: argparse.Namespace) -> int:
    repo = _repository(args.target_repo)
    _check_given(args, "out", "session_file", *_AGENTCORE_OPTIONS)
    session_path = None if args.session_file is None else Path(args.session_file)
    options = {
        key: getattr(args, key)
        for key in ("backend", "profile", *_AGENTCORE_OPTIONS)
        if getattr(args, key) is not None
    }
    runtime = _runtime(args)
    if runtime is None:
        config = replace(load_agent_config(), **options)
    else:
        config = _runtime_agent_config(runtime, options, os.environ)
    if session_path is not None and os.path.lexists(session_path):
        brief = load_session(session_path).brief
    else:
        brief = load_brief(repo_root=repo)
    changes = _brief_options(args)
    if args.design is not None:
        changes["design"] = _design_for(repo, args.design)
    brief = replace(brief, **changes)
    profile = _catalog_profile(args) or atlas_profile(repo, brief)
    _warn_contrast(profile)
    result = run_atlas_agent(
        repo,
        brief=brief,
        config=config,
        publisher=LocalDirPublisher(Path(args.out)),
        session_path=session_path,
        feedback=args.feedback,
        profile=profile,
        write_blueprint=args.write_blueprint,
    )
    if args.json:
        print(_json(result.to_dict()), end="")
        return 0
    return _report_agent(result, Path(args.out), session_path)


def _report_agent(result: AgentRunResult, out: Path, session_path: Path | None) -> int:
    for issue in result.summary["warnings"]:
        print(_printable(f"atlas: warning: [{issue['rule']}] {issue['message']}"), file=sys.stderr)
    for notice in result.summary["notices"]:
        print(f"atlas: notice: {_printable(notice)}", file=sys.stderr)
    print(f"{result.backend} wrote a valid blueprint in {result.validation_rounds} round(s)")
    print(f"it lists {result.summary['omitted']} omission(s)")
    _report(", ".join(result.artifacts), out)
    if session_path is not None:
        _report(f"session {result.rev_id}", session_path)
    return 0


def _validate_bundle(args: argparse.Namespace) -> int:
    source = _catalog_source(args)
    entry, _ = validate_design_bundle(
        _bundle_dir(args), resolver=None if source is None else _catalog_resolver(source)
    )
    print(f"{entry.ref} is valid (sha256: {entry.sha256})")
    if entry.extends is not None and source is None:
        print(
            f"atlas: notice: {entry.extends}, which it extends, was not checked without a catalog",
            file=sys.stderr,
        )
    return 0


def _publish_bundle(args: argparse.Namespace) -> int:
    source = _required_catalog(args)
    entry = publish_design_bundle(_bundle_dir(args), source)
    print(_printable(f"Published {entry.ref} to {source} (sha256: {entry.sha256})"))
    return 0


def _bundle_dir(args: argparse.Namespace) -> Path:
    if not args.bundle_dir or not Path(args.bundle_dir).is_dir():
        raise ValueError(f"bundle is not a directory: {args.bundle_dir!r}")
    return Path(args.bundle_dir)


def _block_artifact(args: argparse.Namespace) -> int:
    source = _required_catalog(args)
    entry, dependants = block_catalog_artifact(
        args.ref, source, status_code=args.status_code, status_message=args.status_message
    )
    print(_printable(f"Blocked {entry.ref} in {source}"))
    if dependants:
        print(
            f"atlas: warning: these extend it and cannot be used either: {', '.join(dependants)}",
            file=sys.stderr,
        )
    return 0


def _list_artifacts(args: argparse.Namespace) -> int:
    entries = _catalog_resolver(_required_catalog(args)).list_artifacts(
        kind=DESIGN_SYSTEM_KIND, include_blocked=args.include_blocked
    )
    if args.json:
        print(_json([asdict(entry) for entry in entries]), end="")
        return 0
    for entry in entries:
        reason = ": ".join(filter(None, (entry.status_code, entry.status_message)))
        extends = f", extends {entry.extends}" if entry.extends else ""
        print(
            _printable(f"{entry.ref} [{entry.status}{extends}]" + (f" {reason}" if reason else ""))
        )
    if not entries:
        print("No design profiles found")
    return 0


def _run_subcommand(args: argparse.Namespace) -> int:
    return args.run(args)


_COMMANDS = {
    "init-profile": (_init_parser, _init_profile),
    "export-style": (_export_parser, _export_style),
    "export-images": (_images_parser, _export_images),
    "check-style": (_check_parser, _check_style),
    "check-layout": (_layout_parser, _check_layout),
    "session": (_session_parser, _run_subcommand),
    "context": (_context_parser, _context),
    "import-mermaid": (_import_parser, _import_mermaid),
    "validate-arch": (_validate_parser, _validate_arch),
    "diff": (_diff_parser, _diff),
    "agent": (_agent_parser, _agent),
    "catalog": (_catalog_parser, _run_subcommand),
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
        return error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
    try:
        return run(args)
    except (OSError, ValueError, ExportError, AgentRunError) as error:
        return _fail(error)
    except RecursionError:  # what an unusual file asks for must not end in a traceback
        return _fail("something in the repository is nested too deeply")
