"""Export the diagrams of the report as standalone SVG figures and as PNG or JPEG images.

The panels of the report take their colors and fonts from the CSS variables of the page.
``resolve_svg_standalone`` turns one into a file of its own, for a document or a slide, and
``rasterize_svg_bytes`` has a locally installed Edge or Chrome take a picture of it. Results
are returned in memory; only the browser needs files, in a temporary directory that is
removed again.

Texts in a panel come from the analyzed repository. They are already escaped there, and the
browser gets them on a page that may neither run scripts nor load anything.
"""

from __future__ import annotations

import html
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from atlas.analysis.models import RepoGraph
from atlas.analysis.system_map import SystemMap
from atlas.analysis.views import AtlasViews, build_atlas_views
from atlas.blueprint.spec import DIAGRAM_KEYS, UNDRAWN_DIAGRAM_KEYS
from atlas.common.checks import check_positive
from atlas.common.text import escape_text
from atlas.output.arch_view import build_architecture_diagram, render_architecture_panel
from atlas.output.design import DesignProfile, _colors, _shared_variables
from atlas.output.flow_view import (
    build_flowchart,
    chart_title,
    numbered_details,
    render_flowchart_panel,
)
from atlas.output.html_report import optional_panels, with_hints
from atlas.output.map_view import docstring_hints
from atlas.output.notes import (
    NOTES_CSS,
    DiagramNotes,
    NotesDrawing,
    architecture_notes,
    draw_notes,
    flowchart_notes,
)
from atlas.output.svg import Swatch, paths_of
from atlas.project.brief import AtlasBrief
from atlas.project.content import AtlasContent, Origin

THEMES = ("light", "dark")
# Pixels of an image per pixel of the figure: 1 for a preview, 2 to stay sharp.
SCALES = (1, 2)
BROWSER_VARIABLE = "ATLAS_BROWSER"
# Width and height of a figure for each target; None for the height that the drawing needs.
TARGET_SIZES: dict[str, tuple[int, int | None]] = {
    "design-doc": (1200, None),
    "slides": (1600, 900),
}
_DEFAULT_SIZE = TARGET_SIZES["design-doc"]
# Where the notes stand on a figure of a fixed size, as parts of its height or of its width.
_NOTES_BELOW, _NOTES_BESIDE = 1 / 4, 1 / 4
_FIXED_ZOOM = 1.1  # of the notes there, which is seen from further away
_TITLE_HEIGHT = 44  # of the band above a drawing with a title
_TITLE_CSS = ".canvas-card .n-title { font-size: 16px; font-weight: 600; }"


class ExportError(RuntimeError):
    """A figure could not be exported."""


# -- Standalone SVG --------------------------------------------------------

_SVG = re.compile(r"<svg\b([^>]*)>(.*?)</svg>", re.DOTALL)
_STYLE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.DOTALL)
_TAG = re.compile(r"<[a-zA-Z][^<>]*>")
_VIEW_BOX = re.compile(r'\bviewBox="([^"]*)"')
_NAME = re.compile(r'\baria-label="([^"]*)"')
_SIZE = re.compile(r'<svg\b[^>]* width="(\d+)" height="(\d+)"')
_VARIABLE = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)")
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
# Rules for the card around the drawing, and for a pointer or a keyboard.
_PAGE_RULE = re.compile(
    r"\.canvas-card$|\.diagram-svg|\.legend-bar|\.f-note|\[data-area\]|\ba\[href\]"
)
_BUTTON = re.compile(r' data-area="[^"]*" tabindex="0" role="button" aria-label="[^"]*"')


def _tokens(profile: DesignProfile, theme: str) -> dict[str, str]:
    """The CSS variables of ``design.render_tokens_css`` as they are in one theme."""
    colors = _colors(getattr(profile, theme).filled(theme))
    return dict([*colors, *_shared_variables(profile)])


def _resolve(text: str, tokens: dict[str, str]) -> str:
    def value(match: re.Match) -> str:
        found = tokens.get(match[1], match[2])
        if found is None:
            raise ExportError(f"the design profile has no value for {match[1]}")
        return found.strip()

    return _VARIABLE.sub(value, text)


def _view_box(attributes: str) -> tuple[float, float, float, float]:
    match = _VIEW_BOX.search(attributes)
    if match is None:
        raise ExportError("the <svg> of the panel has no valid viewBox")
    try:
        left, top, width, height = map(float, match[1].replace(",", " ").split())
    except (TypeError, ValueError):
        raise ExportError("the <svg> of the panel has no valid viewBox") from None
    if not (width > 0 and height > 0):
        raise ExportError("the <svg> of the panel is empty")
    return left, top, width, height


@dataclass(frozen=True)
class _Placed:
    """Where notes stand on a figure, and the size of what is left for the drawing."""

    width: float
    height: float
    notes: NotesDrawing
    x: float
    y: float
    border: str  # the end of the line between the two, which starts where the notes do
    zoom: float = 1

    def markup(self, left: float, top: float, scale: float) -> str:
        """The notes in the units of the drawing, whose view starts at ``left`` and ``top``."""
        x, y = _short(left + self.x / scale), _short(top + self.y / scale)
        return (
            f'<g transform="translate({x} {y}) scale({self.zoom / scale:.6f})">\n'
            f'<path class="n-frame" d="M0 0L{self.border}"/>\n{self.notes.markup}\n</g>'
        )


def _place_notes(
    notes: DiagramNotes,
    width: int,
    height: int | None,
    view_width: float,
    view_height: float,
    header: float,
) -> _Placed:
    """Below the drawing, or beside it if that leaves more room in a fixed ``height``.

    The first ``header`` pixels, for a title, are above the drawing and not a part of it.
    """
    if height is None:
        drawing = max(1, round(width * view_height / view_width))
        return _Placed(width, drawing, draw_notes(notes, width), 0, header + drawing, f"{width} 0")
    zoom = _FIXED_ZOOM
    below = draw_notes(notes, width / zoom, height * _NOTES_BELOW / zoom)
    room = height - header - below.height * zoom
    across = width * _NOTES_BESIDE
    beside = draw_notes(notes, across / zoom, height / zoom)
    options = (
        _Placed(width, room, below, 0, header + room, f"{_short(width / zoom)} 0", zoom),
        _Placed(
            width - across, height - header, beside, width - across, 0, f"0 {_short(height)}", zoom
        ),
    )
    return max(
        options,
        key=lambda placed: (
            round(min(placed.width / view_width, placed.height / view_height), 2),
            placed.notes.shown,
        ),
    )


def _short(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def resolve_svg_standalone(
    panel_html: str,
    profile: DesignProfile,
    *,
    theme: str = "light",
    width: int | None = None,
    height: int | None = None,
    notes: DiagramNotes | None = None,
    title: str = "",
) -> str:
    """The drawing of a rendered architecture or flowchart panel as an SVG file.

    It has the values of ``profile`` in ``theme`` instead of CSS variables, and a background.
    If only one of ``width`` and ``height`` is given, the other follows from the drawing;
    without both, the figure has the size for a design document. A drawing of other
    proportions is centered. Raises ``ExportError`` if the panel has no usable drawing.

    ``notes`` stand below the drawing. If ``height`` is not given, the figure grows by them and
    the drawing keeps its scale. Otherwise they get a quarter of the height or of the width,
    whichever leaves the drawing larger, and show fewer items if they need more. A ``title``
    stands above the drawing.
    """
    _check_theme(theme)
    for name, size in (("width", width), ("height", height)):
        if size is not None:
            check_positive(name, size)
    found = _SVG.search(panel_html)
    if not found:
        raise ExportError("the panel has no <svg>")
    attributes, content = found.groups()
    left, top, view_width, view_height = _view_box(attributes)

    if width is None and height is None:
        width, height = _DEFAULT_SIZE
    if width is None:
        assert height is not None
        width = max(1, round(height * view_width / view_height))
    zoom = 1 if height is None else _FIXED_ZOOM
    header = _TITLE_HEIGHT * zoom if title else 0
    placed = (
        None
        if notes is None
        else _place_notes(notes, width, height, view_width, view_height, header)
    )
    if height is None:
        height = max(1, round(width * view_height / view_width)) + math.ceil(header)
        if placed is not None:
            height += math.ceil(placed.notes.height)
    room = (width, height - header) if placed is None else (placed.width, placed.height)
    # Extend the view to the proportions of the figure, so that the background fills it.
    scale = min(room[0] / view_width, room[1] / view_height)
    left -= (room[0] / scale - view_width) / 2
    top -= (room[1] / scale - view_height) / 2 + header / scale
    x, y, across, down = map(_short, (left, top, width / scale, height / scale))

    tokens = _tokens(profile, theme)
    css = "\n".join(
        f"{' '.join(selector.split())} {{ {' '.join(_resolve(body, tokens).split())} }}"
        for style in [
            *_STYLE.findall(panel_html),
            "" if notes is None else NOTES_CSS,
            _TITLE_CSS if title else "",
        ]
        for selector, body in _RULE.findall(style)
        if not _PAGE_RULE.search(selector.strip())
    )
    # Only in tags: a text that mentions a variable is not a reference to it.
    quoted = {name: html.escape(value) for name, value in tokens.items()}
    content = _TAG.sub(lambda tag: _resolve(tag[0], quoted), _BUTTON.sub("", content))
    if title:
        content = (
            f"{content.strip()}\n"
            f'<g transform="translate({_short(left)} {_short(top)}) scale({zoom / scale:.6f})">'
            f'<text class="n-title" x="32" y="30">{escape_text(title)}</text></g>'
        )
    if placed is not None:
        content = f"{content.strip()}\n{placed.markup(left, top, scale)}"
    name_match = _NAME.search(attributes)
    label = f' aria-label="{name_match[1]}"' if name_match else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" class="canvas-card" width="{width}" '
        f'height="{height}" viewBox="{x} {y} {across} {down}" role="img"{label}>\n'
        f"<style>\n{html.escape(css, quote=False)}\n</style>\n"
        f'<rect x="{x}" y="{y}" width="{across}" height="{down}" fill="{tokens["--paper"]}"/>\n'
        f"{content.strip()}\n</svg>\n"
    )


def _check_scale(scale: int) -> None:
    if type(scale) is not int or scale not in SCALES:
        raise ValueError(f"scale must be {' or '.join(map(str, SCALES))}: {scale!r}")


def _check_theme(theme: str) -> None:
    if theme not in THEMES:
        raise ValueError(f"unknown theme {theme!r}; valid: {', '.join(THEMES)}")


# -- Browser ---------------------------------------------------------------

_WINDOWS_BROWSERS = (
    "Microsoft/Edge/Application/msedge.exe",
    "Google/Chrome/Application/chrome.exe",
    "Chromium/Application/chrome.exe",
)
_MAC_BROWSERS = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Chromium.app/Contents/MacOS/Chromium",
)
_LINUX_BROWSERS = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
)


def _browser_places() -> Iterator[Path]:
    if sys.platform == "win32":
        # Not by name: Windows would look in the current directory, maybe that of a
        # repository to analyze, before anywhere else.
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if root := os.environ.get(variable):
                yield from (Path(root, name) for name in _WINDOWS_BROWSERS)
    elif sys.platform == "darwin":
        for root in (Path("/Applications"), Path(os.path.expanduser("~/Applications"))):
            yield from (root / name for name in _MAC_BROWSERS)
    else:
        for name in _LINUX_BROWSERS:
            if found := shutil.which(name):
                yield Path(found)
        yield Path("/opt/google/chrome/chrome")
        yield Path("/opt/microsoft/msedge/msedge")


def find_headless_browser() -> Path | None:
    """An installed Edge, Chrome or Chromium, or None.

    The path in the environment variable ``ATLAS_BROWSER`` replaces the search, also if
    there is no such file.
    """
    if chosen := os.environ.get(BROWSER_VARIABLE):
        path = Path(chosen)
        return path if path.is_file() else None
    return next((path for path in _browser_places() if path.is_file()), None)


# File extension and first bytes of each format.
_IMAGES = {
    "png": ("png", b"\x89PNG\r\n\x1a\n"),
    "jpeg": ("jpg", b"\xff\xd8\xff"),
    "jpg": ("jpg", b"\xff\xd8\xff"),
}
_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>html, body {{ margin: 0; overflow: hidden; }}
body > svg {{ display: block; width: {width}px; height: {height}px; }}</style>
</head><body>{svg}</body></html>
"""
_CLEANUP_SECONDS = 5.0


@contextmanager
def _temporary_directory() -> Iterator[Path]:
    """A directory that is removed, even if a closing browser still holds on to its files."""
    path = Path(tempfile.mkdtemp(prefix="atlas-"))
    try:
        yield path
    finally:
        deadline = time.monotonic() + _CLEANUP_SECONDS
        while True:
            try:
                shutil.rmtree(path)
                break
            except FileNotFoundError:  # the browser removed a file at the same time
                if not path.exists():
                    break
            except OSError as error:
                if time.monotonic() > deadline:
                    raise ExportError(
                        f"cannot remove temporary files in {path}: {error}"
                    ) from error
            time.sleep(0.1)


def rasterize_svg_bytes(
    svg_text: str,
    *,
    fmt: str = "png",
    width: int = 1200,
    height: int = 750,
    scale: int = 2,
    image_format: str | None = None,
    browser: Path | None = None,
    timeout_seconds: float = 30.0,
) -> bytes:
    """``svg_text`` as a PNG or JPEG of ``width`` and ``height`` times ``scale`` pixels.

    ``scale`` is 1, for a small preview, or 2. Raises ``ValueError`` for any other.
    ``image_format`` is ``fmt`` by its name in ``export_figures``, and replaces it if given.
    ``browser`` is the one to use instead of that of ``find_headless_browser``. Raises
    ``ExportError`` if there is none or if it does not deliver an image in time.
    """
    fmt = fmt if image_format is None else image_format
    if fmt not in _IMAGES:
        raise ValueError(f"unknown image format {fmt!r}; valid: {', '.join(_IMAGES)}")
    for name, value in (("width", width), ("height", height)):
        check_positive(name, value)
    _check_scale(scale)
    browser = browser or find_headless_browser()
    if browser is None:
        raise ExportError(
            f"a {fmt.upper()} image needs Edge or Chrome, and none was found; "
            f"install one or set {BROWSER_VARIABLE} to the path of its program"
        )

    extension, signature = _IMAGES[fmt]
    svg = re.sub(r"\A\s*<\?xml.*?\?>\s*", "", svg_text, flags=re.DOTALL)
    with _temporary_directory() as directory:
        page, image = directory / "figure.html", directory / f"figure.{extension}"
        page.write_text(_PAGE.format(width=width, height=height, svg=svg), encoding="utf-8")
        command = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            # Without its own profile, it would hand over to a browser that is already open.
            f"--user-data-dir={directory / 'profile'}",
            f"--force-device-scale-factor={scale}",
            f"--window-size={width},{height}",
            f"--screenshot={image}",
            page.as_uri(),
        ]
        try:
            # No pipes: child processes could keep them open after a timeout.
            status = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_seconds,
                check=False,
            ).returncode
        except subprocess.TimeoutExpired as error:
            raise ExportError(f"{browser} took longer than {timeout_seconds:g} seconds") from error
        except OSError as error:
            raise ExportError(f"cannot start {browser}: {error}") from error
        try:
            data = image.read_bytes()
        except OSError:
            data = b""
    if status or not data.startswith(signature):
        raise ExportError(f"{browser} did not write a {fmt.upper()} image (exit status {status})")
    return data


# -- Figures ---------------------------------------------------------------

# Of the diagrams that only some blueprints have. Those that ``spec`` still calls undrawn are
# drawn by now.
OPTIONAL_FIGURES = tuple(key.replace("_", "-") for key in (*DIAGRAM_KEYS, *UNDRAWN_DIAGRAM_KEYS))
_OPTIONAL_FILE = re.compile(rf"(?:flowchart-[2-9]|{'|'.join(OPTIONAL_FIGURES)})\.(?:svg|png|jpg)")
_SWATCH = re.compile(  # see ``Swatch.to_html``
    r'<span><svg class="([^"]*)" width="(\d+)" height="(\d+)" aria-hidden="true">(.*?)</svg>'
    r"([^<]*)</span>",
    re.DOTALL,
)


def _legend_of(panel: str) -> tuple[Swatch, ...]:
    """The legend below the drawing of ``panel``, which a figure has in its notes."""
    return tuple(
        Swatch(style, int(width), int(height), shape, html.unescape(text))
        for style, width, height, shape, text in _SWATCH.findall(panel)
    )


def export_static_artifacts(
    graph: RepoGraph,
    system_map: SystemMap,
    *,
    profile: DesignProfile,
    brief: AtlasBrief,
    arch_spec: dict | None = None,
    views: AtlasViews | None = None,
    theme: str = "light",
    formats: Sequence[str] = ("svg",),
    scale: int = 2,
    browser: Path | None = None,
    origin: Origin | None = None,
) -> dict[str, bytes]:
    """``architecture.svg`` and ``flowchart.svg``, and an image of each per other format.

    Each detail chart of the flow is a figure too: ``flowchart-2.svg``, ``flowchart-3.svg`` and
    so on, in the order of the blueprint. So are the optional diagrams that ``arch_spec`` has:
    ``swimlane.svg``, ``sequence.svg``, ``data-model.svg``, ``db-schema.svg``,
    ``state-machine.svg``, ``service-blueprint.svg`` and ``layers.svg``.

    ``formats`` may have "svg", which is always included, "png" and "jpeg". The figures have
    the size for the target of ``brief``, and the images ``scale`` times as many pixels, 1 or 2.
    Notes on each figure say what it leaves out, and by ``origin`` what was checked and the
    commit; without it, they claim neither.
    Raises ``ValueError`` for invalid settings and ``ExportError`` if an image is asked for and
    cannot be made.
    """
    _check_scale(scale)
    formats = (formats,) if isinstance(formats, str) else tuple(formats)
    for fmt in formats:
        if fmt != "svg" and fmt not in _IMAGES:
            raise ValueError(f"unknown format {fmt!r}; valid: svg, {', '.join(_IMAGES)}")
    if views is None:
        views = build_atlas_views(graph, system_map, brief=brief)
    # The same content as in the report.
    hints = docstring_hints(system_map, views.areas)
    architecture = build_architecture_diagram(graph, system_map, arch_spec=arch_spec)
    flow = build_flowchart(with_hints(views.main_route, hints), arch_spec=arch_spec)
    paths = paths_of(flow, arch_spec)
    origin = Origin() if origin is None else origin
    panels = {
        "architecture": (
            render_architecture_panel(architecture, paths_of(architecture, arch_spec)),
            architecture_notes(architecture, system_map, arch_spec, origin),
            "",
        ),
        "flowchart": (
            render_flowchart_panel(flow, paths),
            flowchart_notes(flow, arch_spec, origin),
            "",
        ),
    }
    details = numbered_details(flow)
    for number, detail in details:
        title = chart_title(number, detail)
        panels[f"flowchart-{number}"] = (
            render_flowchart_panel(detail.diagram, paths, details=details, name=title),
            flowchart_notes(detail.diagram, arch_spec, origin, is_detail=True),
            title,
        )
    for optional in optional_panels(arch_spec, origin):
        notes = replace(optional.notes, legend=_legend_of(optional.panel))
        panels[optional.key] = (optional.panel, notes, "")
    width, height = TARGET_SIZES.get(brief.target, _DEFAULT_SIZE)
    figures = {
        name: resolve_svg_standalone(
            panel, profile, theme=theme, width=width, height=height, notes=notes, title=title
        )
        for name, (panel, notes, title) in panels.items()
    }
    files = {f"{name}.svg": svg.encode("utf-8") for name, svg in figures.items()}
    images = {_IMAGES[fmt][0]: fmt for fmt in formats if fmt != "svg"}
    for extension, fmt in images.items():
        for name, svg in figures.items():
            size_match = _SIZE.match(svg)
            assert size_match is not None
            across, down = map(int, size_match.groups())
            files[f"{name}.{extension}"] = rasterize_svg_bytes(
                svg, fmt=fmt, width=across, height=down, scale=scale, browser=browser
            )
    return files


def older_charts(out: Path, names: Iterable[str]) -> str:
    """A notice on the figures in ``out`` that a run that wrote ``names`` did not write.

    Only on those that not every run writes: detail charts and optional diagrams.
    Nothing is removed. It is "" if there are none, or if the run wrote no flowchart.
    """
    written = set(names)
    if "flowchart.svg" not in written or not out.is_dir():
        return ""
    older = sorted(
        path.name
        for path in out.iterdir()
        if _OPTIONAL_FILE.fullmatch(path.name) and path.name not in written
    )
    if not older:
        return ""
    return f"not from this run, but of an older one in the same directory: {', '.join(older)}"


def export_figures(
    content: AtlasContent,
    profile: DesignProfile,
    *,
    theme: str = "light",
    png: bool = True,
    image_format: str = "png",
    scale: int = 2,
) -> tuple[dict[str, bytes], str | None]:
    """The SVG figures of ``content``, and with ``png`` an image of each in ``image_format``.

    The images have ``scale`` times the pixels of the figure, 1 or 2: others are a ``ValueError``.
    Returns ``(artifacts, notice)``. If no image can be made, there are only the SVG figures,
    and ``notice`` says why.
    """

    def export(*formats: str, browser: Path | None = None) -> dict[str, bytes]:
        return export_static_artifacts(
            content.graph,
            content.system_map,
            profile=profile,
            brief=content.brief,
            arch_spec=content.arch_spec,
            views=content.views,
            origin=content.origin,
            theme=theme,
            formats=formats,
            scale=scale,
            browser=browser,
        )

    if not png:
        return export("svg"), None
    browser = find_headless_browser()
    if browser is None:
        reason = (
            f"no Edge or Chrome was found; install one or set {BROWSER_VARIABLE} to the path "
            "of its program"
        )
    else:
        try:
            return export("svg", image_format, browser=browser), None
        except ExportError as error:
            reason = str(error)
    return export("svg"), f"only SVG figures, no {image_format.upper()}: {reason}"
