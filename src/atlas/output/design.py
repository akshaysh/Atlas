"""Design language profiles: schema, presets, inheritance and compilers.

A profile is loaded from a built-in preset or a JSON file and compiled into
``tokens.css`` or a model-agnostic ``STYLE-GUIDE.md``. Profile files may come
from an analyzed repository and are therefore untrusted: every value is
validated when its dataclass is constructed, so no profile can hold a string
that escapes the CSS declaration it is written into.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from atlas.common.checks import as_object
from atlas.common.files import read_json, reject_network, resolve_local
from atlas.output.assets import read_asset

SCHEMA_VERSION = 2
_VERSIONS = (1, 2)
# The look of a run without a profile, and the parent of a file that names none.
DEFAULT_PRESET = "yggdrasil"
PROFILE_FILENAME = ".atlas-design.json"

# -- Validation ------------------------------------------------------------

_HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_NUMBER = r"(?:\d{1,3}(?:\.\d{1,6})?|\.\d{1,6})%?"
_RGB = re.compile(
    rf"rgba?\( *(?:"
    rf"({_NUMBER}) *, *({_NUMBER}) *, *({_NUMBER})(?: *, *({_NUMBER}))?"
    rf"|({_NUMBER}) +({_NUMBER}) +({_NUMBER})(?: */ *({_NUMBER}))?"
    rf") *\)",
    re.ASCII,
)
# CSS and markup syntax that has no place in any profile string.
_UNSAFE_TEXT = ("{", "}", ";", "<", ">", "\\", "/*", "*/")
# Font lists are written unquoted into CSS and into Markdown code spans.
_UNSAFE_FONT = ("(", ")", "[", "]", "@", "!", ":", "`", "|")
# A family is a quoted string or a run of CSS identifiers; anything unusual
# (a leading digit, punctuation, non-ASCII letters) has to be quoted.
_IDENT = r"-?[A-Za-z_][A-Za-z0-9_-]*"
_FAMILY = rf"""(?:" *[^" ][^"]*"|' *[^' ][^']*'|{_IDENT}(?: +{_IDENT})*)"""
_FONT_LIST = re.compile(rf" *{_FAMILY}(?: *, *{_FAMILY})* *")
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")
# Reserved words that invalidate a font-family declaration unless quoted.
_RESERVED_FAMILIES = {"inherit", "initial", "unset", "revert", "revert-layer", "default"}


def _check_text(key: str, value: object, *, required: bool = False) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    if required and not value.strip():
        raise ValueError(f"{key} must not be empty")
    if not value.isprintable() or any(bad in value for bad in _UNSAFE_TEXT):
        raise ValueError(f"{key} contains unsafe characters: {value!r}")


def _check_font(key: str, value: object) -> None:
    _check_text(key, value, required=True)
    assert isinstance(value, str)
    if any(bad in value for bad in _UNSAFE_FONT) or not _FONT_LIST.fullmatch(value):
        raise ValueError(f"{key} is not a valid font list: {value!r}")
    words = _QUOTED.sub("", value).replace(",", " ").lower().split()
    if not _RESERVED_FAMILIES.isdisjoint(words):
        raise ValueError(f"{key} uses a reserved CSS keyword: {value!r}")


def _check_color(key: str, value: object) -> None:
    if isinstance(value, str):
        if _HEX.fullmatch(value):
            return
        match = _RGB.fullmatch(value)
        if match:
            parts = [part for part in match.groups() if part is not None]
            limits = [255, 255, 255, 1]
            # The comma syntax takes three numbers or three percentages, no mix.
            mixed = "," in value and len({part.endswith("%") for part in parts[:3]}) > 1
            if not mixed and all(
                float(part.rstrip("%")) <= (100 if part.endswith("%") else limit)
                for part, limit in zip(parts, limits, strict=False)
            ):
                return
    raise ValueError(f"{key} is not a safe CSS color: {value!r}")


def _rgba(color: str) -> tuple[float, ...]:
    """Red, green and blue from 0 to 255 and opacity from 0 to 1 of a valid color."""
    if color.startswith("#"):
        digits = color[1:]
        if len(digits) == 3:
            digits = "".join(digit * 2 for digit in digits)
        red, green, blue, alpha = bytes.fromhex(digits.ljust(8, "f"))
        return red, green, blue, alpha / 255
    match = _RGB.fullmatch(color)
    assert match is not None
    parts = [part for part in match.groups() if part is not None]
    return tuple(
        float(part[:-1]) * full / 100 if part.endswith("%") else float(part)
        for part, full in zip([*parts, "1"], (255, 255, 255, 1), strict=False)
    )


def _check_number(
    key: str, value: object, valid, rule: str, types: tuple[type, ...] = (int, float)
) -> None:
    # bool is an int subclass, but "true" is not a length or a count.
    if (
        isinstance(value, bool)
        or not isinstance(value, types)
        or (isinstance(value, float) and not math.isfinite(value))
        or not valid(value)
    ):
        raise ValueError(f"{key} must be {rule}: {value!r}")


# -- Schema ----------------------------------------------------------------

# Format 2 colors that follow another color unless a profile sets them.
_FOLLOWS = {
    "structure": "muted",
    "focus": "accent_tint",
    "focus_edge": "accent",
    "on_focus_muted": "muted",
    "on_focus_change": "change",
    "action": "ink",
    "on_action": "paper",
    "heat_1": "surface",
    "heat_2": "paper_alt",
    "heat_3": "rule",
    "heat_4": "muted",
    "on_heat_4": "paper",
    "path_1": "ink",
}
# Format 2 colors with no older color to follow.
_FIXED = {
    "light": {
        "change": "#2c6a70",
        "change_fill": "#dcebea",
        "warning": "#795522",
        "warning_fill": "#f5ead7",
    },
    "dark": {
        "change": "#7abbc0",
        "change_fill": "#17323a",
        "warning": "#d0b081",
        "warning_fill": "#32291e",
    },
}
# The colors of the paths in the default preset. The first is its ink, which is only used
# where the ink of a profile, which that path follows, is too faint on its paper.
_FIXED_PATHS = {
    "light": {"path_1": "#14202a", "path_2": "#a87400", "path_3": "#2a78d6", "path_4": "#6b2fa0"},
    "dark": {"path_1": "#f2f0e8", "path_2": "#8f7a1e", "path_3": "#6c9af6", "path_4": "#8f5fc0"},
}
PATH_COLORS = tuple(_FIXED_PATHS["light"])
_FORMAT_2_COLORS = frozenset(_FOLLOWS) | frozenset(_FIXED["light"]) | frozenset(PATH_COLORS)
# Colors that a profile file decides together with the one they follow, so that a
# partial palette fits together. An accent also decides its tint, at this opacity.
_LINKED = ("focus", "focus_edge", "on_focus_change")
_TINT_OPACITY = {"light": "0.10", "dark": "0.16"}


@dataclass(frozen=True)
class ColorTokens:
    paper: str
    paper_alt: str
    surface: str
    ink: str
    ink_strong: str
    muted: str
    soft: str
    rule: str
    rule_solid: str
    accent: str
    accent_tint: str
    danger: str
    danger_tint: str
    # Format 2. None means "not set": filled() works it out from the colors above.
    structure: str | None = None
    focus: str | None = None
    focus_edge: str | None = None
    on_focus_muted: str | None = None
    on_focus_change: str | None = None
    change: str | None = None
    change_fill: str | None = None
    warning: str | None = None
    warning_fill: str | None = None
    heat_1: str | None = None
    heat_2: str | None = None
    heat_3: str | None = None
    heat_4: str | None = None
    on_heat_4: str | None = None
    action: str | None = None
    on_action: str | None = None
    path_1: str | None = None
    path_2: str | None = None
    path_3: str | None = None
    path_4: str | None = None

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if value is None and field.name in _FORMAT_2_COLORS:
                # Keep vars() to the colors that are set; reading this one still gives None.
                object.__delattr__(self, field.name)
            else:
                _check_color(field.name, value)

    def filled(self, theme: str) -> ColorTokens:
        """These colors with every format 2 color set; ``theme`` is "light" or "dark"."""
        colors = {name: value for name, value in asdict(self).items() if value is not None}
        colors = {**_FIXED[theme], **colors}
        unset = [name for name in PATH_COLORS if name not in colors]
        colors = {**_FIXED_PATHS[theme], "path_1": colors["ink"], **colors}
        colors |= _readable_paths(colors, unset, theme)
        for name, source in _FOLLOWS.items():
            colors.setdefault(name, colors[source])
        return ColorTokens(**colors)


@dataclass(frozen=True)
class TypographyTokens:
    display: str
    body: str
    mono: str

    def __post_init__(self) -> None:
        for field in fields(self):
            _check_font(field.name, getattr(self, field.name))


@dataclass(frozen=True)
class LayoutTokens:
    grid_unit: int
    radius: float
    stroke_width: float
    max_accents: int
    allow_shadows: bool
    line_widths: tuple[float, ...] = (1.5, 3, 5)  # 1 to 2, 3 to 5, 6 or more imports

    def __post_init__(self) -> None:
        _check_number("grid_unit", self.grid_unit, lambda v: v >= 1, "an integer >= 1", (int,))
        _check_number("radius", self.radius, lambda v: v >= 0, "a number >= 0")
        _check_number("stroke_width", self.stroke_width, lambda v: v > 0, "a number > 0")
        _check_number("max_accents", self.max_accents, lambda v: v >= 1, "an integer >= 1", (int,))
        if not isinstance(self.allow_shadows, bool):
            raise ValueError(f"allow_shadows must be a boolean: {self.allow_shadows!r}")
        widths = self.line_widths
        if not isinstance(widths, (list, tuple)) or len(widths) != 3:
            raise ValueError(f"line_widths must be three numbers: {widths!r}")
        for width in widths:
            _check_number("line_widths", width, lambda v: v > 0, "numbers > 0")
        if not widths[0] < widths[1] < widths[2]:
            raise ValueError(f"line_widths must increase: {widths!r}")
        object.__setattr__(self, "line_widths", tuple(widths))


@dataclass(frozen=True)
class BrandMeta:
    label: str
    footer: str
    subtitle: str = ""

    def __post_init__(self) -> None:
        _check_text("label", self.label)
        _check_text("footer", self.footer)
        _check_text("subtitle", self.subtitle)


@dataclass(frozen=True)
class DesignProfile:
    schema_version: int
    name: str
    description: str
    extends: str | None
    brand: BrandMeta
    light: ColorTokens
    dark: ColorTokens
    typography: TypographyTokens
    layout: LayoutTokens

    def __post_init__(self) -> None:
        _check_version(self.schema_version)
        _check_text("name", self.name, required=True)
        _check_text("description", self.description)
        if self.extends is not None:
            # A path, never written into CSS or Markdown.
            if not isinstance(self.extends, str) or not self.extends:
                raise ValueError("extends must be a non-empty string")

    def filled(self) -> DesignProfile:
        """This profile with every color of both themes set."""
        return replace(self, light=self.light.filled("light"), dark=self.dark.filled("dark"))

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict without the colors that are not set."""
        data = asdict(self)
        for theme in ("light", "dark"):
            data[theme] = {key: value for key, value in data[theme].items() if value is not None}
        data["layout"]["line_widths"] = list(self.layout.line_widths)
        return data


def _check_version(value: object) -> None:
    if type(value) is not int or value not in _VERSIONS:
        raise ValueError(f"schema_version must be 1 or 2: {value!r}")


# -- Presets ---------------------------------------------------------------

_CLAUDE = DesignProfile(
    schema_version=SCHEMA_VERSION,
    name="claude-editorial",
    description="Warm parchment editorial style with a terracotta accent.",
    extends=None,
    brand=BrandMeta(label="Atlas", footer=""),
    light=ColorTokens(
        paper="#f5f4ed",
        paper_alt="#f0eee6",
        surface="#faf9f5",
        ink="#141413",
        ink_strong="#000000",
        muted="#5e5d59",
        soft="#87867f",
        rule="#e8e6dc",
        rule_solid="#d4d1c5",
        accent="#c96442",
        accent_tint="rgba(201, 100, 66, 0.10)",
        danger="#b83a2d",
        danger_tint="rgba(184, 58, 45, 0.10)",
        path_2="#a37f00",
        path_3="#2a78d6",
        path_4="#6b2fa0",
    ),
    dark=ColorTokens(
        paper="#141413",
        paper_alt="#1f1f1d",
        surface="#1a1a18",
        ink="#f5f4ed",
        ink_strong="#ffffff",
        muted="#b0aea5",
        soft="#87867f",
        rule="#30302e",
        rule_solid="#45443f",
        accent="#d97757",
        accent_tint="rgba(217, 119, 87, 0.16)",
        danger="#e06c60",
        danger_tint="rgba(224, 108, 96, 0.16)",
        path_2="#e0b020",
        path_3="#3b86e0",
        path_4="#d9a0f2",
    ),
    typography=TypographyTokens(
        display='"Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif',
        body='Seravek, "Gill Sans Nova", "Segoe UI", Calibri, system-ui, sans-serif',
        mono='ui-monospace, "Cascadia Code", Consolas, Menlo, monospace',
    ),
    layout=LayoutTokens(
        grid_unit=4, radius=4, stroke_width=1.25, max_accents=2, allow_shadows=False
    ),
)

_COOL = replace(
    _CLAUDE,
    name="cool-editorial",
    description="Neutral grey and slate editorial style with a burnt orange accent.",
    light=ColorTokens(
        paper="#f5f5f5",
        paper_alt="#ececec",
        surface="#fafafa",
        ink="#2d3142",
        ink_strong="#1b1e2b",
        muted="#4f5d75",
        soft="#7d869a",
        rule="#e0e0e0",
        rule_solid="#c8c9cf",
        accent="#bf4520",
        accent_tint="rgba(191, 69, 32, 0.10)",
        danger="#b3261e",
        danger_tint="rgba(179, 38, 30, 0.10)",
        path_2="#a87400",
        path_3="#2a78d6",
        path_4="#6b2fa0",
    ),
    dark=ColorTokens(
        paper="#2d3142",
        paper_alt="#393e53",
        surface="#33384b",
        ink="#f5f5f5",
        ink_strong="#ffffff",
        muted="#c3c7d6",
        soft="#9298ad",
        rule="#444a61",
        rule_solid="#585f79",
        accent="#f08a59",
        accent_tint="rgba(240, 138, 89, 0.16)",
        danger="#ff8a80",
        danger_tint="rgba(255, 138, 128, 0.16)",
        path_2="#f2d24a",
        path_3="#3f92f5",
        path_4="#dcb0f5",
    ),
)


def _packaged(name: str) -> DesignProfile:
    """A complete profile that ships as ``atlas/assets/<name>.json``."""
    data = read_asset(f"{name}.json")
    for key, section in _SECTIONS.items():
        data[key] = section(**data[key])
    return DesignProfile(**data)


_SECTIONS = {
    "brand": BrandMeta,
    "light": ColorTokens,
    "dark": ColorTokens,
    "typography": TypographyTokens,
    "layout": LayoutTokens,
}

BUILTIN_PRESETS: dict[str, DesignProfile] = {
    p.name: p for p in (_CLAUDE, _COOL, _packaged("yggdrasil"), _packaged("parchment"))
}

# -- Loading ---------------------------------------------------------------


def _read(path: Path) -> dict:
    """Read one profile file and check its shape (values are checked later)."""
    return _check_shape(read_json(path, "design profile"), path)


def _check_shape(data: dict, path: Path | str) -> dict:
    """``data`` itself if it has the shape of a profile; ``path`` says where it is from."""
    unknown = set(data) - {field.name for field in fields(DesignProfile)}
    for key, section in _SECTIONS.items():
        if key in data:
            if not isinstance(data[key], dict):
                raise ValueError(f"{key} in {path} must be a JSON object")
            known = {field.name for field in fields(section)}
            unknown.update(f"{key}.{name}" for name in set(data[key]) - known)
    if unknown:
        raise ValueError(f"unknown keys in {path}: {', '.join(sorted(unknown))}")

    if "schema_version" in data:
        _check_version(data["schema_version"])
        if data["schema_version"] == 1:
            newer = {
                f"{theme}.{key}"
                for theme in ("light", "dark")
                for key in _FORMAT_2_COLORS & set(data.get(theme, ()))
            }
            newer |= {"layout.line_widths"} & {f"layout.{key}" for key in data.get("layout", ())}
            if newer:
                raise ValueError(f"{path} needs schema_version 2 for: {', '.join(sorted(newer))}")
    extends = data.get("extends")
    if extends is not None and (not isinstance(extends, str) or not extends):
        raise ValueError(f"extends in {path} must be a non-empty string")
    return data


def _find(spec: str, base: Path) -> Path:
    """The local profile file named by ``spec``, relative to ``base``."""
    reject_network(spec)
    try:
        path = resolve_local(base / spec)
        if path.is_file():
            return path
    except (OSError, ValueError, RuntimeError) as error:
        raise ValueError(f"invalid design profile path {spec!r}: {error}") from error
    raise ValueError(f"unknown preset or missing profile file: {spec!r}")


def _with_linked(colors: dict, theme: str) -> dict:
    """The colors that one file sets for ``theme``, and those that they decide."""
    colors = dict(colors)
    if "accent" in colors and "accent_tint" not in colors:
        _check_color("accent", colors["accent"])
        red, green, blue, _ = _rgba(colors["accent"])
        colors["accent_tint"] = f"rgba({red:.0f}, {green:.0f}, {blue:.0f}, {_TINT_OPACITY[theme]})"
    for name in _LINKED:
        if _FOLLOWS[name] in colors:
            colors.setdefault(name, colors[_FOLLOWS[name]])
    return colors


def _with_own_colors(parent: dict, own: dict, theme: str) -> dict:
    """All colors of a profile for ``theme``: those of its ``parent`` and its ``own``.

    A path color that is null is not set. The first path follows the ink for as long as no
    profile gives it another color. On a new paper on which an inherited path color is too
    faint, every path that the profile does not set itself gets a default color; the first
    one only if the ink is too faint as well.
    """
    if "ink" in own:
        _check_color("ink", own["ink"])
    own = {key: value for key, value in own.items() if key not in PATH_COLORS or value is not None}
    colors = {**parent, **_with_linked(own, theme)}
    unset = [name for name in PATH_COLORS if name not in own]
    if "path_1" in unset and ("ink" in own or "paper" in own) and _follows_ink(parent, theme):
        colors["path_1"] = colors["ink"]
    if "paper" in own:
        for name in ("paper", *unset):
            _check_color(name, colors[name])
        colors |= _readable_paths(colors, unset, theme)
    return colors


def _follows_ink(colors: dict, theme: str) -> bool:
    """Whether the first path has the ink, or a default color because the ink is too faint."""
    return colors["path_1"] == colors["ink"] or (
        colors["path_1"] in (paths["path_1"] for paths in _FIXED_PATHS.values())
        and _is_faint(colors["ink"], colors["paper"], theme)
    )


def _load_file(path: Path) -> DesignProfile:
    """Follow ``extends`` up to a preset, then apply the overrides back down."""
    chain: list[dict] = []
    seen: set[Path] = set()
    while True:
        if path in seen:
            raise ValueError(f"circular extends at {path}")
        seen.add(path)
        data = _read(path)
        chain.append(data)
        # A file that names no parent overrides the default preset.
        parent = data.get("extends")
        parent = DEFAULT_PRESET if parent is None else parent
        if parent in BUILTIN_PRESETS:
            break
        path = _find(parent, path.parent)

    return _merge(BUILTIN_PRESETS[parent], chain)


def _merge(parent: DesignProfile, chain: list[dict]) -> DesignProfile:
    """``parent`` with the overrides of ``chain``, whose first item is applied last."""
    # Every color of the parent, so that only linked colors follow an override.
    merged = parent.filled().to_dict()
    for data in reversed(chain):
        for key, value in data.items():
            if key in _TINT_OPACITY:
                merged[key] = _with_own_colors(merged[key], value, key)
            elif key in _SECTIONS:
                merged[key].update(value)
            else:
                merged[key] = value
    merged["extends"] = chain[0].get("extends")
    # A parent may be newer than its child, and an export has to load again.
    merged["schema_version"] = SCHEMA_VERSION
    for key, section in _SECTIONS.items():
        merged[key] = section(**merged[key])
    return DesignProfile(**merged)


def load_profile(spec: str | Path | None = None, *, repo_root: Path | None = None) -> DesignProfile:
    """Load a profile.

    ``spec`` is a preset name or a JSON file path. Without it, the repository's
    ``.atlas-design.json`` is used if present, else the default preset. A file may
    be partial: what it leaves out comes from the profile it extends, or from the
    default preset, except for the colors linked to an accent or change color, and for path
    colors that would be too faint on a new paper, see ``_with_own_colors``. Raises
    ``ValueError`` for anything that cannot be loaded or fails validation,
    including network (UNC) paths, which are rejected without being accessed.
    """
    if spec is None:
        if repo_root is not None:
            root = resolve_local(Path(repo_root))
            # A broken link or a directory is an error, not a reason to ignore it.
            if os.path.lexists(root / PROFILE_FILENAME):
                return _load_file(_find(PROFILE_FILENAME, root))
        spec = DEFAULT_PRESET
    if isinstance(spec, str):
        if spec in BUILTIN_PRESETS:
            return BUILTIN_PRESETS[spec]
        if not spec:
            raise ValueError("design profile spec must not be empty")
    return _load_file(_find(str(spec), Path()))


def load_profile_bytes(content: bytes, *, parent: DesignProfile | None = None) -> DesignProfile:
    """Load a profile from the JSON ``content`` of a profile file.

    It is validated and completed like a file, see ``load_profile``, but never reads one.
    What it leaves out comes from ``parent`` if that is given, whatever ``extends`` says.
    Otherwise it comes from the built-in preset that ``extends`` names, or from the default
    preset. Raises ``ValueError`` for anything that cannot be loaded or fails validation,
    including an ``extends`` that would be needed and is not a built-in preset.
    """
    what = "design profile"
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"cannot read {what}: {error}") from error
    data = _check_shape(as_object(data, what), what)
    if parent is None:
        extends = data.get("extends")
        extends = DEFAULT_PRESET if extends is None else extends
        if extends not in BUILTIN_PRESETS:
            raise ValueError(f"extends in {what} is not a built-in preset: {extends!r}")
        parent = BUILTIN_PRESETS[extends]
    return _merge(parent, [data])


def create_profile_template(name: str, *, extends: str = DEFAULT_PRESET) -> dict:
    """A new profile dict inheriting from ``extends``, with sections to fill in."""
    _check_text("name", name, required=True)
    if not isinstance(extends, str) or not extends:
        raise ValueError("extends must be a non-empty string")
    return {
        "schema_version": SCHEMA_VERSION,
        "name": name,
        "description": f"{name} design profile.",
        "extends": extends,
        "brand": {"label": name, "footer": ""},
        # Offered, but not set: null stands for the color of the profile that it extends.
        "light": dict.fromkeys(PATH_COLORS),
        "dark": dict.fromkeys(PATH_COLORS),
        "typography": {},
        "layout": {},
    }


# -- Contrast --------------------------------------------------------------

# Color, background and lowest contrast ratio: 4.5 for text, 3 for lines and frames.
# The same list as ``contrast`` in the design language.
_CONTRAST = (
    *(
        (color, on, 4.5)
        for color, backgrounds in (
            (
                "ink",
                (
                    "paper",
                    "paper_alt",
                    "surface",
                    "focus",
                    "change_fill",
                    "warning_fill",
                    "heat_1",
                    "heat_2",
                    "heat_3",
                ),
            ),
            ("muted", ("paper", "paper_alt", "surface", "change_fill", "warning_fill")),
            ("accent", ("paper",)),
            ("danger", ("paper", "surface")),
            ("change", ("paper", "change_fill")),
            ("warning", ("paper", "warning_fill")),
            ("on_focus_muted", ("focus",)),
            ("on_focus_change", ("focus",)),
            ("on_heat_4", ("heat_4",)),
            ("on_action", ("action",)),
        )
        for on in backgrounds
    ),
    ("structure", "paper", 3),
    ("focus_edge", "paper", 3),
    *((name, "paper", 3) for name in PATH_COLORS),
)
_CANVAS = {"light": (255.0, 255.0, 255.0), "dark": (0.0, 0.0, 0.0)}  # below the paper


def _over(color: str, backdrop: tuple[float, ...]) -> tuple[float, ...]:
    """``color`` as opaque red, green and blue, on top of ``backdrop``."""
    *channels, alpha = _rgba(color)
    return tuple(
        top * alpha + below * (1 - alpha) for top, below in zip(channels, backdrop, strict=False)
    )


def _luminance(channels: tuple[float, ...]) -> float:
    """The WCAG relative luminance of an opaque color."""
    red, green, blue = _linear(channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _linear(channels: tuple[float, ...]) -> tuple[float, ...]:
    """Linear RGB from 0 to 1 of an opaque color."""
    return tuple(
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in (channel / 255 for channel in channels)
    )


def _contrast(color: str, background: tuple[float, ...]) -> float:
    """The WCAG contrast ratio of ``color`` on an opaque background."""
    low, high = sorted((_luminance(background), _luminance(_over(color, background))))
    return (high + 0.05) / (low + 0.05)


def _is_faint(color: str, paper: str, theme: str) -> bool:
    """Whether a line in ``color`` is hard to see on ``paper``."""
    return _contrast(color, _over(paper, _CANVAS[theme])) < 3


def _readable_paths(colors: dict[str, str], unset: list[str], theme: str) -> dict[str, str]:
    """New colors for all paths in ``unset`` if one of them is too faint in ``colors``.

    They are the default ones of the other theme, unless only those of ``theme`` can be seen.
    The first path has the ink instead if that can be seen.
    """
    paper = colors["paper"]
    if not any(_is_faint(colors[name], paper, theme) for name in unset):
        return {}
    first = {}
    if "path_1" in unset and not _is_faint(colors["ink"], paper, theme):
        first["path_1"] = colors["ink"]
    names = [name for name in unset if name not in first]
    other = _FIXED_PATHS["dark" if theme == "light" else "light"]
    options = (other, _FIXED_PATHS[theme])
    chosen = next(
        (o for o in options if not any(_is_faint(o[name], paper, theme) for name in names)), other
    )
    return first | {name: chosen[name] for name in names}


# Machado, Oliveira and Fernandes (2009) at full severity, for linear RGB.
_COLOR_VISION = {
    "": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    " with protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    " with deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
}
_LEAST_DISTANCE = 8  # of two lines, in OKLab times 100


def _product(matrix: tuple[tuple[float, ...], ...], vector: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(sum(a * b for a, b in zip(row, vector, strict=True)) for row in matrix)


def _oklab(linear: tuple[float, ...]) -> tuple[float, ...]:
    cones = _product(
        (
            (0.4122214708, 0.5363325363, 0.0514459929),
            (0.2119034982, 0.6806995451, 0.1073969566),
            (0.0883024619, 0.2817188376, 0.6299787005),
        ),
        linear,
    )
    return _product(
        (
            (0.2104542553, 0.7936177850, -0.0040720468),
            (1.9779984951, -2.4285922050, 0.4505937099),
            (0.0259040371, 0.7827717662, -0.8086757660),
        ),
        tuple(math.cbrt(cone) for cone in cones),
    )


def _least_distance(first: tuple[float, ...], second: tuple[float, ...]) -> tuple[float, str]:
    """How far apart two opaque colors are for whoever sees the least of it, and who that is."""
    distances = []
    for seen, matrix in _COLOR_VISION.items():
        labs = [
            _oklab(tuple(min(1.0, max(0.0, c)) for c in _product(matrix, _linear(color))))
            for color in (first, second)
        ]
        distances.append((100 * math.dist(*labs), seen))
    return min(distances)


def _alike(colors: dict[str, str], paper: tuple[float, ...]) -> list[str]:
    """One message for each two lines whose colors are hard to tell apart on ``paper``."""
    messages = []
    for first, second in combinations((*PATH_COLORS, "danger"), 2):
        distance, seen = _least_distance(_over(colors[first], paper), _over(colors[second], paper))
        if distance < _LEAST_DISTANCE:
            messages.append(
                f"{first} ({colors[first]}) and {second} ({colors[second]}) look alike{seen}: "
                f"they are {math.floor(distance * 100) / 100:.2f} apart, below {_LEAST_DISTANCE}"
            )
    return messages


def weak_contrast(profile: DesignProfile) -> list[str]:
    """One message for each pair of colors that is too faint to read, in either theme.

    So is one for each two colors of paths, or of a path and danger, that look alike.
    """
    weak = []
    for theme, tokens in (("light", profile.light), ("dark", profile.dark)):
        colors = asdict(tokens.filled(theme))
        # Cards lie on the paper, which shows through a translucent fill.
        paper = _over(colors["paper"], _CANVAS[theme])
        for name, on, at_least in _CONTRAST:
            background = paper if on == "paper" else _over(colors[on], paper)
            ratio = _contrast(colors[name], background)
            if ratio < at_least:
                # Rounded down, so that it never reads as the lowest value itself.
                weak.append(
                    f"{theme} theme: {name} ({colors[name]}) on {on} ({colors[on]}) has "
                    f"a contrast of {math.floor(ratio * 100) / 100:.2f}:1, "
                    f"below {at_least}:1"
                )
        weak += [f"{theme} theme: {message}" for message in _alike(colors, paper)]
    return weak


# -- Compilers -------------------------------------------------------------


def _length(value: float) -> str:
    """A pixel length, never in exponent notation."""
    return f"{Decimal(str(value)):f}px"


def _colors(colors: ColorTokens) -> list[tuple[str, str]]:
    return [
        (f"--{key.replace('_', '-')}", value)
        for key, value in asdict(colors).items()
        if value is not None
    ]


def _shared_variables(profile: DesignProfile) -> list[tuple[str, str]]:
    """The CSS variables that are the same in both themes."""
    fonts, layout = profile.typography, profile.layout
    return [
        ("--font-display", fonts.display),
        ("--font-body", fonts.body),
        ("--font-mono", fonts.mono),
        ("--radius", _length(layout.radius)),
        ("--stroke-width", _length(layout.stroke_width)),
        *((f"--line-{index}", _length(width)) for index, width in enumerate(layout.line_widths, 1)),
    ]


def _block(selector: str, scheme: str, declarations: list[tuple[str, str]]) -> list[str]:
    return [
        f"{selector} {{",
        f"  color-scheme: {scheme};",
        *(f"  {name}: {value};" for name, value in declarations),
        "}",
    ]


def render_tokens_css(profile: DesignProfile) -> str:
    """CSS custom properties for both themes, typography and layout."""
    light = _colors(profile.light.filled("light"))
    dark = _colors(profile.dark.filled("dark"))
    shared = _shared_variables(profile)
    media = [f"  {line}" for line in _block(":root", "dark", dark)]
    # The attribute selectors come last so that they beat the media query.
    return (
        "\n".join(
            [
                *_block(":root", "light", light + shared),
                "@media (prefers-color-scheme: dark) {",
                *media,
                "}",
                *_block('[data-theme="dark"]', "dark", dark),
                *_block('[data-theme="light"]', "light", light),
            ]
        )
        + "\n"
    )


def _md(text: str) -> str:
    """``text`` as literal inline Markdown (validation already excludes HTML)."""
    return re.sub(r"([\\`*_\[\]|~#&])", r"\\\1", text)


def render_style_guide_md(profile: DesignProfile) -> str:
    """A concise Design Contract that any coding model can follow."""
    layout, fonts = profile.layout, profile.typography
    unit = f"{layout.grid_unit}px"
    shadows = (
        "Subtle shadows are permitted. No gradients."
        if layout.allow_shadows
        else "No shadows and no gradients."
    )
    lines = [f"# Design Contract: {_md(profile.name)}", ""]
    if profile.description:
        lines += [_md(profile.description), ""]
    lines += [
        "These rules apply to any model or agent (Claude, Codex, Gemini or other) "
        "that produces visuals for this project.",
        "",
    ]
    if profile.brand.label:
        lines.append(f"- Brand label: {_md(profile.brand.label)}")
    if profile.brand.footer:
        lines.append(f"- Footer: {_md(profile.brand.footer)}")
    lines += [
        "",
        "## Semantic tokens",
        "",
        "Use the CSS variables, not literal colors.",
        "",
        "| Token | Light | Dark |",
        "| --- | --- | --- |",
        *(
            f"| `{name}` | `{light}` | `{dark}` |"
            for (name, light), (_, dark) in zip(
                _colors(profile.light.filled("light")),
                _colors(profile.dark.filled("dark")),
                strict=False,
            )
        ),
        "",
        "## Typography",
        "",
        f"- Display (`--font-display`): `{fonts.display}`",
        f"- Body (`--font-body`): `{fonts.body}`",
        f"- Mono (`--font-mono`): `{fonts.mono}`",
        "",
        "## Editorial layout rules",
        "",
        f"- Snap positions, sizes and spacing to the {unit} grid.",
        f"- Corner radius is {_length(layout.radius)} (`--radius`), "
        f"stroke width is {_length(layout.stroke_width)} (`--stroke-width`).",
        f"- Use the accent on at most {layout.max_accents} focal element(s) per view.",
        f"- {shadows}",
        "",
        "## Output rules",
        "",
        "- Deliver self-contained HTML with inline CSS and inline SVG.",
        "- It must work offline: no CDNs, web fonts, remote images or network requests.",
        "- Support light and dark themes through `prefers-color-scheme` and `data-theme`.",
    ]
    return "\n".join(lines) + "\n"
