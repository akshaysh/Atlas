"""Deterministic linter that checks HTML, SVG and CSS against a design profile.

Rules:

- ``no-external-assets``: scripts, links and CSS imports must not use the network.
- ``no-shadows``: no shadows or filters, unless the profile allows shadows.
- ``palette-compliance``: hex, rgb() and rgba() colors must come from the profile's palettes.

Only places that can style the artifact are checked: style sheets, ``style``
attributes and SVG color attributes. Text, such as Mermaid source, is ignored.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from pathlib import Path

from repo_atlas.design import DesignProfile

NO_EXTERNAL_ASSETS = "no-external-assets"
NO_SHADOWS = "no-shadows"
PALETTE_COMPLIANCE = "palette-compliance"


@dataclass(frozen=True)
class StyleViolation:
    rule: str
    message: str
    line: int | None = None
    snippet: str = ""

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict."""
        return asdict(self)


# -- Colors and URLs -------------------------------------------------------

# Includes #rgba, which is as much a color as the longer forms. Anything may come
# before the "#", as it always starts a new CSS token: "solid#123456" has a color.
_HEX = re.compile(r"#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])", re.IGNORECASE)
# A URL without a scheme but with two slashes is fetched over the network too.
_EXTERNAL = re.compile(r"(?:https?:)?//", re.IGNORECASE)
_NUMBER = r"[+-]?(?:[0-9]++(?:\.[0-9]++)?|\.[0-9]++)(?:e[+-]?[0-9]++)?"
_CHANNEL = re.compile(rf"({_NUMBER})(%?)", re.IGNORECASE)
# Only plain numbers: a color with var() or calc() in it is not known here.
_RGB = re.compile(
    rf"(?<![\w-])rgba?\(\s*+{_NUMBER}%?(?:(?:\s*+[,/]\s*+|\s++){_NUMBER}%?){{2,3}}\s*+\)",
    re.IGNORECASE)
_COLOR_ATTRIBUTES = {"fill", "stroke", "color", "stop-color", "flood-color", "lighting-color"}
_ASSET_ATTRIBUTES = {"script": ("src", "href", "xlink:href"), "link": ("href",)}
_MAX_SNIPPET = 120


def _normalize(color: str) -> str:
    """A hex, rgb() or rgba() color as #rrggbb, or #rrggbbaa unless it is opaque."""
    if color.startswith("#"):
        digits = color[1:].lower()
        if len(digits) in (3, 4):
            digits = "".join(digit * 2 for digit in digits)
    else:
        digits = "".join(
            _hex_byte(number, 100 if percent else 255 if index < 3 else 1)
            for index, (number, percent) in enumerate(_CHANNEL.findall(color)))
    return f"#{digits[:6] if digits[6:] == 'ff' else digits}"


def _hex_byte(number: str, full: int) -> str:
    """Two hex digits for ``number`` out of ``full``, clamped and rounded as browsers do."""
    # A float takes a number of any size, which Decimal arithmetic does not.
    value = Decimal(str(min(max(float(number), 0), full))) * 255 / full
    return f"{int(value.quantize(Decimal(1), ROUND_HALF_UP)):02x}"


def _palette(profile: DesignProfile) -> frozenset[str]:
    return frozenset(
        _normalize(color)
        for theme in (profile.light.filled("light"), profile.dark.filled("dark"))
        for color in asdict(theme).values())


def _is_external(url: str) -> bool:
    # Browsers drop these characters, wherever they are in a URL.
    return bool(_EXTERNAL.match(re.sub(r"[\t\r\n]", "", url).strip()))


def _snippet(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_SNIPPET else text[:_MAX_SNIPPET - 3] + "..."


# -- CSS -------------------------------------------------------------------

_STRING = r""""(?:\\.|[^"\\\n])*+"?|'(?:\\.|[^'\\\n])*+'?"""
_URL = rf"""\burl\(\s*+(?:{_STRING}|(?:\\.|[^"'()\s\\])*+)\s*+\)"""
_FLAGS = re.IGNORECASE | re.DOTALL
# Strings and URLs come first, as they may contain comment delimiters.
_COMMENT = re.compile(rf"{_URL}|{_STRING}|(?P<comment>/\*.*?(?:\*/|\Z)|<!\[CDATA\[|\]\]>)",
                      _FLAGS)
_OPAQUE = re.compile(rf"@import\s*+(?P<target>{_URL}|{_STRING})|{_URL}|{_STRING}|\\.", _FLAGS)
_SEGMENT = re.compile(r"([^{};]*+)([{};]|\Z)")
_DECLARATION = re.compile(r"\s*+([\w-]++)\s*+:")
_EFFECT = re.compile(r"(?:-[a-z]+-)?(box-shadow|text-shadow|filter|backdrop-filter)",
                     re.IGNORECASE)
_NO_EFFECT = re.compile(r"\s*+(?:none\s*+(?:!\s*+important\s*+)?)?", re.IGNORECASE)
_DROP_SHADOW = re.compile(r"\bdrop-shadow\s*\(", re.IGNORECASE)


def _blank(text: str) -> str:
    """Spaces in place of ``text``, which keep every offset and line number."""
    return re.sub(r"[^\n]", " ", text)


def _forbidden_effect(name: str, value: str) -> str | None:
    """The shadow or filter property that ``name: value`` applies, if any."""
    effect = _EFFECT.fullmatch(name)
    # _value_findings reports each visible drop-shadow() itself.
    if (not effect or _NO_EFFECT.fullmatch(value)
            or _DROP_SHADOW.search(_OPAQUE.sub("", value))):
        return None
    return effect[1].lower()


def _import_url(target: str) -> str:
    if target[:4].lower() == "url(":
        target = target[4:-1]
    return target.strip().strip("\"'")


class _Linter(HTMLParser):
    """Collects the violations of one artifact in document order."""

    def __init__(self, profile: DesignProfile) -> None:
        super().__init__()
        self.violations: list[StyleViolation] = []
        self._palette = _palette(profile)
        self._profile_name = profile.name
        self._allow_shadows = profile.layout.allow_shadows
        self._css: list[str] | None = None  # the open <style> element's content
        self._css_line = 1

    def _add(self, rule: str, message: str, line: int, snippet: str) -> None:
        self.violations.append(StyleViolation(rule, message, line, _snippet(snippet)))

    # -- Values ------------------------------------------------------------

    def _value_findings(self, value: str) -> Iterator[tuple[int, str, str]]:
        """Offset, rule and message of each problem in a CSS value."""
        if not self._allow_shadows:
            for match in _DROP_SHADOW.finditer(value):
                yield match.start(), NO_SHADOWS, "drop-shadow is not allowed by the profile"
        for match in _HEX.finditer(value):
            if _normalize(match[0]) not in self._palette:
                yield (match.start(), PALETTE_COMPLIANCE,
                       f"color {match[0]} is not in the {self._profile_name!r} palette")
        for match in _RGB.finditer(value):
            if _normalize(match[0]) not in self._palette:
                yield (match.start(), PALETTE_COMPLIANCE,
                       f"color {match[0]} is not in the {self._profile_name!r} palette")

    def lint_css(self, css: str, line: int = 1) -> None:
        """Check a style sheet or a declaration list that starts on ``line``."""
        found: list[tuple[int, str, str, str]] = []  # offset, rule, message, snippet
        css = _COMMENT.sub(lambda m: _blank(m[0]) if m["comment"] else m[0], css)

        def hide(match: re.Match) -> str:
            if match["target"] and _is_external(_import_url(match["target"])):
                found.append((match.start(), NO_EXTERNAL_ASSETS,
                              "@import loads an external URL", match[0]))
            return _blank(match[0])

        # Neither strings nor URLs, such as url(#fade), contain colors.
        visible = _OPAQUE.sub(hide, css)
        for segment in _SEGMENT.finditer(visible):
            # Text before a "{" is a selector: #fade is an ID there, not a color.
            declaration = _DECLARATION.match(segment[1])
            if segment[2] == "{" or not declaration:
                continue
            snippet = css[segment.start():segment.end(1)]
            start = segment.start() + declaration.end()
            # A filter may be a URL, which is not visible.
            effect = _forbidden_effect(declaration[1], css[start:segment.end(1)])
            if effect and not self._allow_shadows:
                found.append((segment.start() + declaration.start(1), NO_SHADOWS,
                              f"{effect} is not allowed by the profile", snippet))
            found.extend((start + offset, rule, message, snippet) for offset, rule, message
                         in self._value_findings(segment[1][declaration.end():]))

        position = 0
        for offset, rule, message, snippet in sorted(found):
            line += css.count("\n", position, offset)
            position = offset
            self._add(rule, message, line, snippet)

    # -- Markup ------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self.getpos()[0]
        source = self.get_starttag_text() or ""
        if tag == "style":
            self._css = []
        if not self._allow_shadows and tag in ("filter", "fedropshadow"):
            name = "feDropShadow" if tag == "fedropshadow" else tag
            self._add(NO_SHADOWS, f"<{name}> is not allowed by the profile", line, source)
        for name, value in attrs:
            if not value:
                continue
            # An attribute may be on a later line than its tag.
            attribute_line = line + source.count("\n", 0, max(source.find(value), 0))
            if name in _ASSET_ATTRIBUTES.get(tag, ()) and _is_external(value):
                self._add(NO_EXTERNAL_ASSETS, f"<{tag}> loads an external URL",
                          attribute_line, f'{name}="{value}"')
            elif name == "style":
                self.lint_css(value, attribute_line)
            elif name in _COLOR_ATTRIBUTES or name == "filter":
                if not self._allow_shadows and _forbidden_effect(name, value):
                    self._add(NO_SHADOWS, f"{name} is not allowed by the profile",
                              attribute_line, f'{name}="{value}"')
                visible = _OPAQUE.sub(lambda m: _blank(m[0]), value)
                for _, rule, message in self._value_findings(visible):
                    self._add(rule, message, attribute_line, f'{name}="{value}"')

    def handle_data(self, data: str) -> None:
        if self._css is not None:
            if not self._css:
                self._css_line = self.getpos()[0]
            self._css.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._end_style()

    def close(self) -> None:
        super().close()
        self._end_style()  # browsers apply an unclosed <style> as well

    def _end_style(self) -> None:
        if self._css is not None:
            css, self._css = "".join(self._css), None
            self.lint_css(css, self._css_line)


_TAG = re.compile(r"<[a-z!?/]", re.IGNORECASE)


def _is_markup(content: str) -> bool:
    if content.lstrip("\ufeff \t\r\n").startswith("<"):
        return True
    # A style sheet may still mention tags in comments, strings and data URLs.
    css = _COMMENT.sub(lambda m: "" if m["comment"] else m[0], content)
    return bool(_TAG.search(_OPAQUE.sub("", css)))


# -- API -------------------------------------------------------------------

def lint_artifact(content: str, profile: DesignProfile) -> list[StyleViolation]:
    """Check an HTML or SVG document, or a style sheet if there is no markup."""
    linter = _Linter(profile)
    if _is_markup(content):
        linter.feed(content)
        linter.close()
    else:
        linter.lint_css(content)
    return linter.violations


def lint_file(path: Path, profile: DesignProfile) -> list[StyleViolation]:
    """Check a UTF-8 file.

    Raises ``OSError`` if it cannot be read and ``ValueError`` if it is not UTF-8.
    """
    return lint_artifact(Path(path).read_text(encoding="utf-8-sig"), profile)
