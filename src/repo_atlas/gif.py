"""Render a :class:`RepoGraph` as animated GIF images for READMEs, chat and slides.

Everything is drawn here, on a canvas of palette indices with a built-in bitmap
font, so that no imaging library, other program or network access is needed. The
colors are the light ones of a :class:`DesignProfile`; its accent is reserved for
what moves.

A graph can be larger than an image that is still practical to share. The drawing
then keeps what is closest to the entrypoints and says how much it leaves out.
"""
from __future__ import annotations

import re
import struct
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from repo_atlas.design import DesignProfile, load_profile
from repo_atlas.models import Flow, Module, RepoGraph
from repo_atlas.render import _LAYERS, _NO_FLOWS, _NO_MODULES

_MAX_SIZE = 1600  # pixels, for the width and for the height
_MAX_FRAMES = 60

_MARGIN = 20
_HEADER = 48  # height of the title and the note below it
_MIN_WIDTH = 480
_BOX_HEIGHT = 26
_BOX_PAD = 8
_TEXT_LIMIT = 28  # characters in a box

# -- Font ------------------------------------------------------------------

_GLYPH_WIDTH, _GLYPH_HEIGHT, _CAP_HEIGHT = 5, 12, 9
_ADVANCE = 7  # from one character to the next

# The printable ASCII characters in order, 16 to a block.
_FONT = r"""
..... ..#.. .#.#. ..... ..#.. ##... .#... ..#.. ...#. .#... ..... ..... ..... ..... ..... ....#
..... ..#.. .#.#. .#.#. .#### ##..# #.#.. ..#.. ..#.. ..#.. ..... ..... ..... ..... ..... ....#
..... ..#.. .#.#. .#.#. #.#.. ...#. #.#.. ..#.. ..#.. ..#.. ..#.. ..#.. ..... ..... ..... ...#.
..... ..#.. ..... ##### #.#.. ...#. #.#.. ..... .#... ...#. #.#.# ..#.. ..... ..... ..... ...#.
..... ..#.. ..... .#.#. .###. ..#.. .#... ..... .#... ...#. .###. ##### ..... ..... ..... ..#..
..... ..#.. ..... ##### ..#.# .#... #.#.# ..... .#... ...#. #.#.# ..#.. ..... ##### ..... .#...
..... ..... ..... .#.#. ..#.# .#... #..#. ..... ..#.. ..#.. ..#.. ..#.. ..... ..... ..... .#...
..... ..... ..... .#.#. ####. #..## #..#. ..... ..#.. ..#.. ..... ..... .##.. ..... .##.. #....
..... ..#.. ..... ..... ..#.. ...## .##.# ..... ...#. .#... ..... ..... .##.. ..... .##.. #....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..#.. ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .#... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....

.###. ..#.. .###. .###. ...#. ##### ..##. ##### .###. .###. ..... ..... ..... ..... ..... .###.
#...# .##.. #...# #...# ..##. #.... .#... ....# #...# #...# ..... ..... ...#. ..... .#... #...#
#..## #.#.. ....# ....# ..##. #.... #.... ....# #...# #...# ..... ..... ..#.. ..... ..#.. ....#
#..## ..#.. ....# ....# .#.#. ####. #.... ...#. #...# #...# .##.. .##.. .#... ..... ...#. ....#
#.#.# ..#.. ...#. ..##. .#.#. ....# ####. ...#. .###. .#### .##.. .##.. #.... ##### ....# ...#.
##..# ..#.. ..#.. ....# #..#. ....# #...# ..#.. #...# ....# ..... ..... .#... ..... ...#. ..#..
##..# ..#.. .#... ....# ##### ....# #...# ..#.. #...# ....# ..... ..... ..#.. ##### ..#.. ..#..
#...# ..#.. #.... #...# ...#. #...# #...# .#... #...# ...#. .##.. .##.. ...#. ..... .#... .....
.###. ##### ##### .###. ...#. .###. .###. .#... .###. .##.. .##.. .##.. ..... ..... ..... ..#..
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..#.. ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .#... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....

.###. .###. ####. .###. ####. ##### ##### .###. #...# .###. ..### #...# #.... #...# #...# .###.
#...# #...# #...# #...# #...# #.... #.... #...# #...# ..#.. ...#. #...# #.... ##.## ##..# #...#
#...# #...# #...# #.... #...# #.... #.... #.... #...# ..#.. ...#. #..#. #.... ##.## ##..# #...#
#.### #...# #...# #.... #...# #.... #.... #.... #...# ..#.. ...#. #.#.. #.... #.#.# #.#.# #...#
#.#.# ##### ####. #.... #...# ####. ####. #.### ##### ..#.. ...#. ##... #.... #.#.# #.#.# #...#
#.### #...# #...# #.... #...# #.... #.... #...# #...# ..#.. ...#. #.#.. #.... #...# #..## #...#
#.... #...# #...# #.... #...# #.... #.... #...# #...# ..#.. ...#. #..#. #.... #...# #..## #...#
#.... #...# #...# #...# #...# #.... #.... #...# #...# ..#.. #..#. #...# #.... #...# #...# #...#
.###. #...# ####. .###. ####. ##### #.... .###. #...# .###. .##.. #...# ##### #...# #...# .###.
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....

####. .###. ####. .###. ##### #...# #...# #...# #...# #...# ##### .###. #.... .###. ..#.. .....
#...# #...# #...# #...# ..#.. #...# #...# #...# #...# #...# ....# .#... #.... ...#. .#.#. .....
#...# #...# #...# #.... ..#.. #...# #...# #...# .#.#. .#.#. ...#. .#... .#... ...#. #...# .....
#...# #...# #...# #.... ..#.. #...# #...# #...# .#.#. .#.#. ...#. .#... .#... ...#. ..... .....
####. #...# ####. .###. ..#.. #...# #...# #.#.# ..#.. ..#.. ..#.. .#... ..#.. ...#. ..... .....
#.... #...# #.#.. ....# ..#.. #...# .#.#. #.#.# .#.#. ..#.. .#... .#... ...#. ...#. ..... .....
#.... #.#.# #..#. ....# ..#.. #...# .#.#. #.#.# .#.#. ..#.. .#... .#... ...#. ...#. ..... .....
#.... #..#. #...# #...# ..#.. #...# ..#.. ##.## #...# ..#.. #.... .#... ....# ...#. ..... .....
#.... .##.# #...# .###. ..#.. .###. ..#.. #...# #...# ..#.. ##### .###. ....# .###. ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... #####
..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... .....

.#... ..... #.... ..... ....# ..... ..##. ..... #.... ..... ..... #.... .##.. ..... ..... .....
..#.. ..... #.... ..... ....# ..... .#..# ..... #.... ..#.. ...#. #.... ..#.. ..... ..... .....
..... ..... #.... ..... ....# ..... .#... ..... #.... ..... ..... #.... ..#.. ..... ..... .....
..... .###. #.##. .###. .##.# .###. ####. .##.# #.##. .##.. ..##. #..#. ..#.. ##.#. #.##. .###.
..... ....# ##..# #...# #..## #...# .#... #..## ##..# ..#.. ...#. #.#.. ..#.. #.#.# ##..# #...#
..... .#### #...# #.... #...# ##### .#... #...# #...# ..#.. ...#. ##... ..#.. #.#.# #...# #...#
..... #...# #...# #.... #...# #.... .#... #...# #...# ..#.. ...#. #.#.. ..#.. #.#.# #...# #...#
..... #..## ##..# #...# #..## #...# .#... #..## #...# ..#.. ...#. #..#. ..#.. #.#.# #...# #...#
..... .##.# #.##. .###. .##.# .###. .#... .##.# #...# .###. ...#. #...# .###. #.#.# #...# .###.
..... ..... ..... ..... ..... ..... ..... ....# ..... ..... #..#. ..... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... #...# ..... ..... .##.. ..... ..... ..... ..... .....
..... ..... ..... ..... ..... ..... ..... .###. ..... ..... ..... ..... ..... ..... ..... .....

..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..... ..##. ..#.. .##.. .....
..... ..... ..... ..... .#... ..... ..... ..... ..... ..... ..... ..#.. ..#.. ..#.. .....
..... ..... ..... ..... .#... ..... ..... ..... ..... ..... ..... ..#.. ..#.. ..#.. .....
#.##. .##.# #.##. .#### ####. #...# #...# #...# #...# #...# ##### ..#.. ..#.. ..#.. .....
##..# #..## ##..# #.... .#... #...# #...# #...# .#.#. #...# ...#. .#... ..#.. ...#. .#...
#...# #...# #.... .###. .#... #...# #...# #.#.# ..#.. #...# ..#.. ..#.. ..#.. ..#.. #.#.#
#...# #...# #.... ....# .#... #...# .#.#. #.#.# ..#.. #...# .#... ..#.. ..#.. ..#.. ...#.
##..# #..## #.... ....# .#..# #..## .#.#. #.#.# .#.#. #..## #.... ..#.. ..#.. ..#.. .....
#.##. .##.# #.... ####. ..##. .##.# ..#.. .#.#. #...# .##.# ##### ..##. ..#.. .##.. .....
#.... ....# ..... ..... ..... ..... ..... ..... ..... ....# ..... ..... ..#.. ..... .....
#.... ....# ..... ..... ..... ..... ..... ..... ..... #...# ..... ..... ..... ..... .....
#.... ....# ..... ..... ..... ..... ..... ..... ..... .###. ..... ..... ..... ..... .....
"""


def _glyphs() -> dict[str, tuple[tuple[int, int], ...]]:
    """The ``(x, y)`` pixels of each character in ``_FONT``."""
    result = {}
    for index, block in enumerate(_FONT.strip().split("\n\n")):
        rows = block.split("\n")
        for column in range((len(rows[0]) + 1) // (_GLYPH_WIDTH + 1)):
            left = column * (_GLYPH_WIDTH + 1)
            result[chr(32 + 16 * index + column)] = tuple(
                (x, y) for y, row in enumerate(rows)
                for x, dot in enumerate(row[left:left + _GLYPH_WIDTH]) if dot == "#")
    return result


_GLYPHS = _glyphs()


def _drawable(text: str) -> str:
    """``text`` on one line, with ``?`` for every character without a glyph."""
    return "".join(c if c in _GLYPHS else "?" for c in " ".join(text.split()))


def _shorten(text: str, limit: int = _TEXT_LIMIT) -> str:
    """Drawable ``text`` of at most ``limit`` characters.

    Dotted names and URL paths differ mostly at their end, so that is what stays.
    """
    text = _drawable(text)
    if len(text) <= limit:
        return text
    head = (limit - 3) // 4
    tail = text[len(text) - (limit - 3 - head):]
    return f"{text[:head].rstrip('.')}...{tail.lstrip('.')}"


def _text_width(text: str) -> int:
    return max(0, len(text) * _ADVANCE - (_ADVANCE - _GLYPH_WIDTH))


def _box_width(label: str) -> int:
    return _text_width(label) + 2 * _BOX_PAD


# -- Colors ----------------------------------------------------------------

# Palette indices. The last entry of the 16 marks unchanged pixels.
(_PAPER, _BAND, _SURFACE, _INK, _MUTED, _LINE, _RULE, _ACCENT, _TINT) = range(9)
_PALETTE_BITS = 4
_UNCHANGED = (1 << _PALETTE_BITS) - 1

_Rgb = tuple[int, int, int]


def _rgb(color: str, backdrop: _Rgb) -> _Rgb:
    """A profile color as opaque RGB, blended over ``backdrop`` if translucent."""
    if color.startswith("#"):
        digits = color[1:]
        if len(digits) == 3:
            digits = "".join(2 * digit for digit in digits)
        channels = [float(value) for value in bytes.fromhex(digits)]
        alpha = channels.pop() / 255 if len(channels) == 4 else 1.0
    else:
        parts = re.findall(r"[\d.]+%?", color)
        channels = [float(part[:-1]) * 2.55 if part.endswith("%") else float(part)
                    for part in parts[:3]]
        alpha = 1.0
        if len(parts) == 4:
            last = parts[3]
            alpha = float(last[:-1]) / 100 if last.endswith("%") else float(last)
    red, green, blue = (round(channel * alpha + under * (1 - alpha))
                        for channel, under in zip(channels, backdrop))
    return red, green, blue


def _palette(profile: DesignProfile) -> bytes:
    """The GIF color table for the palette indices above."""
    colors = profile.light
    paper = _rgb(colors.paper, (255, 255, 255))
    surface = _rgb(colors.surface, paper)
    table = {
        _PAPER: paper,
        _BAND: _rgb(colors.paper_alt, paper),
        _SURFACE: surface,
        _INK: _rgb(colors.ink, paper),
        _MUTED: _rgb(colors.muted, paper),
        _LINE: _rgb(colors.soft, paper),
        _RULE: _rgb(colors.rule_solid, paper),
        _ACCENT: _rgb(colors.accent, paper),
        _TINT: _rgb(colors.accent_tint, surface),
    }
    return b"".join(bytes(table.get(index, paper)) for index in range(1 << _PALETTE_BITS))


# -- Canvas ----------------------------------------------------------------

_Point = tuple[int, int]


def _length(path: list[_Point]) -> int:
    return sum(abs(x2 - x1) + abs(y2 - y1) for (x1, y1), (x2, y2) in zip(path, path[1:]))


def _advance(path: list[_Point], distance: int) -> list[_Point]:
    """The first ``distance`` pixels of a path of horizontal and vertical lines."""
    result = [path[0]]
    for (x1, y1), (x2, y2) in zip(path, path[1:]):
        step = abs(x2 - x1) + abs(y2 - y1)
        if step >= distance:
            if step:
                x2 = x1 + (x2 - x1) * distance // step
                y2 = y1 + (y2 - y1) * distance // step
            return [*result, (x2, y2)]
        result.append((x2, y2))
        distance -= step
    return result


class _Canvas:
    """A ``width`` x ``height`` image, one palette index per byte."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.pixels = bytearray([_PAPER]) * (width * height)

    def copy(self) -> _Canvas:
        result = _Canvas(0, 0)
        result.width, result.height = self.width, self.height
        result.pixels = self.pixels[:]
        return result

    def rect(self, x: int, y: int, width: int, height: int, color: int) -> None:
        row = bytes([color]) * width
        for start in range(y * self.width + x, (y + height) * self.width + x, self.width):
            self.pixels[start:start + width] = row

    def panel(self, x: int, y: int, width: int, height: int, fill: int, border: int,
              stroke: int = 1) -> None:
        self.rect(x, y, width, height, border)
        self.rect(x + stroke, y + stroke, width - 2 * stroke, height - 2 * stroke, fill)

    def text(self, x: int, y: int, text: str, color: int) -> None:
        """Draw ``text``, which has to be drawable, with its top left at ``x``, ``y``."""
        for index, character in enumerate(text):
            origin = y * self.width + x + index * _ADVANCE
            for column, row in _GLYPHS[character]:
                self.pixels[origin + row * self.width + column] = color

    def box(self, x: int, y: int, width: int, label: str, lit: bool = False) -> None:
        """A labelled box; a lit one has the accent color."""
        if lit:
            self.panel(x, y, width, _BOX_HEIGHT, _TINT, _ACCENT, 3)
        else:
            self.panel(x, y, width, _BOX_HEIGHT, _SURFACE, _MUTED)
        self.text(x + (width - _text_width(label)) // 2,
                  y + (_BOX_HEIGHT - _CAP_HEIGHT) // 2, label, _INK)

    def line(self, path: list[_Point], color: int, stroke: int = 1) -> None:
        half = stroke // 2
        for (x1, y1), (x2, y2) in zip(path, path[1:]):
            self.rect(min(x1, x2) - half, min(y1, y2) - half,
                      abs(x2 - x1) + stroke, abs(y2 - y1) + stroke, color)

    def arrow(self, path: list[_Point], color: int, stroke: int = 1) -> None:
        """A line that ends in an arrowhead at the last point of ``path``."""
        self.line(_advance(path, _length(path) - 4), color, stroke)
        (x1, y1), (x, y) = path[-2:]
        dx, dy = (x > x1) - (x < x1), (y > y1) - (y < y1)
        for back in range(8 if stroke > 1 else 7):
            half = (back + 1) // 2
            self.rect(x - dx * back - abs(dy) * half, y - dy * back - abs(dx) * half,
                      1 + 2 * half * abs(dy), 1 + 2 * half * abs(dx), color)

    def marker(self, center: _Point) -> None:
        """The disc that travels along an arrow."""
        x, y = center
        for radius, color in ((7, _PAPER), (5, _ACCENT)):
            for row in range(-radius, radius + 1):
                half = int((radius * radius + radius - row * row) ** 0.5)
                self.rect(x - half, y + row, 2 * half + 1, 1, color)

    def header(self, title: str, note: str) -> None:
        self.text(_MARGIN, _MARGIN - 4, title, _INK)
        self.text(_MARGIN, _MARGIN + 12, note, _MUTED)


# -- GIF encoding ----------------------------------------------------------

_Frame = tuple[_Canvas, int]  # the image and how long it is shown, in 1/100 s

_RUN = re.compile(rb"(.)\1*", re.DOTALL)
_MAX_CODES = 4096


def _lzw(pixels: bytes) -> bytes:
    """LZW-compress palette indices the way GIF does.

    Most of a frame is long runs of one color. The code of every string made of one
    color only is therefore also kept by its length, which handles a run in a few
    steps instead of one per pixel.
    """
    clear = 1 << _PALETTE_BITS
    output = bytearray()
    buffer = filled = 0

    def emit(code: int) -> None:
        nonlocal buffer, filled
        buffer |= code << filled
        filled += size
        while filled >= 8:
            output.append(buffer & 255)
            buffer >>= 8
            filled -= 8

    def grow(known: int, color: int) -> None:
        """Emit ``known`` and add the string of it and ``color``."""
        nonlocal size, following, codes, runs
        emit(known)
        if following == _MAX_CODES:
            emit(clear)
            size, following, codes, runs = start()
            return
        if known == runs[color][-1]:
            runs[color].append(following)
        else:
            codes[known << 8 | color] = following
        size += following == 1 << size
        following += 1

    def start() -> tuple[int, int, dict[int, int], list[list[int]]]:
        return _PALETTE_BITS + 1, clear + 2, {}, [[color] for color in range(clear)]

    size, following, codes, runs = start()
    emit(clear)
    prefix = None  # the code of the string read but not emitted yet
    for run in _RUN.finditer(pixels):
        color, left = run[0][0], run.end() - run.start()
        while left:
            if prefix is None:
                known = runs[color]
                if left <= len(known):
                    prefix = known[left - 1]
                    break
                left -= len(known)
                grow(known[-1], color)
            else:
                longer = codes.get(prefix << 8 | color)
                if longer is None:
                    grow(prefix, color)
                else:
                    left -= 1
                prefix = longer
    if prefix is not None:
        emit(prefix)
        size += following == 1 << size and size < 12
    emit(clear + 1)
    if filled:
        output.append(buffer)
    return bytes(output)


def _changes(before: _Canvas, after: _Canvas) -> tuple[int, int, int, int, bytes]:
    """The smallest rectangle holding every difference, as ``x, y, width, height`` and
    its pixels, where those that stay as they are have the index ``_UNCHANGED``."""
    width = after.width
    old, new = (int.from_bytes(canvas.pixels, "big") for canvas in (before, after))
    size = len(after.pixels)
    differs = (old ^ new).to_bytes(size, "big").translate(bytes([0]) + bytes([255]) * 255)
    first = differs.find(255)
    if first < 0:
        return 0, 0, 1, 1, bytes([_UNCHANGED])
    top, bottom = first // width, differs.rfind(255) // width + 1
    rows = [differs[start:start + width] for start in range(top * width, bottom * width, width)]
    left = min(row.find(255) for row in rows if any(row))
    right = max(row.rfind(255) for row in rows) + 1

    mask = int.from_bytes(differs, "big")
    keep = int.from_bytes(bytes([_UNCHANGED]) * size, "big")
    pixels = (new & mask | keep & ~mask).to_bytes(size, "big")
    return left, top, right - left, bottom - top, b"".join(
        pixels[row * width + left:row * width + right] for row in range(top, bottom))


def _encode(frames: list[_Frame], palette: bytes) -> bytes:
    """An endlessly looping GIF89a; each frame stores only what changes in it."""
    first = frames[0][0]
    parts = [
        b"GIF89a", struct.pack("<HHBBB", first.width, first.height,
                               0xF0 | _PALETTE_BITS - 1, _PAPER, 0), palette,
        b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00",
    ]
    previous = None
    for canvas, delay in frames:
        if previous is None:
            area = 0, 0, canvas.width, canvas.height, bytes(canvas.pixels)
        else:
            area = _changes(previous, canvas)
        # Keep the image for the next frame (4), which may be transparent (1).
        parts.append(struct.pack("<BBBBHBB", 0x21, 0xF9, 4, 4 | (previous is not None),
                                 delay, _UNCHANGED, 0))
        parts.append(struct.pack("<BHHHHBB", 0x2C, *area[:4], 0, _PALETTE_BITS))
        data = _lzw(area[4])
        for start in range(0, len(data), 255):
            block = data[start:start + 255]
            parts += bytes([len(block)]), block
        parts.append(b"\x00")
        previous = canvas
    return b"".join([*parts, b"\x3b"])


def _message(title: str, message: str) -> list[_Frame]:
    """An image for a graph with nothing to draw."""
    width = _box_width(message)
    base = _Canvas(max(_MIN_WIDTH, width + 2 * _MARGIN), _HEADER + 2 * _BOX_HEIGHT + _MARGIN)
    base.header(title, "")
    left = (base.width - width) // 2
    base.box(left, _HEADER, width, message)
    frames = []
    for step in range(4):
        canvas = base.copy()
        canvas.marker((left + width * (2 * step + 1) // 8, _HEADER + _BOX_HEIGHT + 20))
        frames.append((canvas, 50))
    return frames


# -- What to draw first ----------------------------------------------------

def _is_test(name: str) -> bool:
    return any(part in ("test", "tests", "conftest") or part.startswith("test_")
               or part.endswith("_test") for part in name.split("."))


def _ranks(graph: RepoGraph) -> dict[str, int]:
    """Each module's distance from the entrypoints, following the dependencies.

    Modules that no entrypoint reaches come after all that one does, and test
    modules come last.
    """
    modules = {module.name: module for module in graph.modules}
    targets: dict[str, set[str]] = {name: set() for name in modules}
    imported = set()
    for edge in graph.dependencies:
        if edge.source in modules and edge.target in modules:
            targets[edge.source].add(edge.target)
            if edge.source != edge.target and not _is_test(edge.source):
                imported.add(edge.target)

    code = {name for name in modules if not _is_test(name)}
    ranks: dict[str, int] = {}
    for seeds, allowed in (
        ([name for name in code if modules[name].layer == "entrypoint"], code),
        ([flow.module for flow in graph.flows], code),
        ([name for name in code if name not in imported], code),
        (code, code),
        (modules, set(modules)),
    ):
        rank = max(ranks.values(), default=-1) + 1
        reached = {name for name in seeds if name in allowed and name not in ranks}
        while reached:
            ranks.update(dict.fromkeys(reached, rank))
            rank += 1
            reached = {target for name in reached for target in targets[name]
                       if target in allowed and target not in ranks}
    return ranks


def _note(shown: int, total: int, what: str) -> str:
    if shown == total:
        return f"{total} {what if total != 1 else what[:-1]}"
    return f"{shown} of {total} {what} shown, {total - shown} not shown"


# -- Architecture ----------------------------------------------------------

_STUB = 12  # from a box to the closest line running along it; holds an arrowhead
_LANE = 4  # between parallel lines
_MAX_LANES = 8  # side by side between two rows or columns; more share a lane
_LAYER_WIDTH = 90
_GOOD_HEIGHT = 1000  # use more columns rather than exceed this
_MAX_STEPS = 20
# Where lines meet a box, relative to its center: (leaving, arriving).
_DOWN, _UP = (6, -6), (18, -18)
# Holds the outermost of these with its arrowhead, however short the labels are.
_MIN_BOX_WIDTH = 2 * (max(map(abs, _DOWN + _UP)) + 6)

_Edge = tuple[str, str]


@dataclass(frozen=True)
class _Plan:
    """Positions of everything in the architecture image."""

    width: int
    height: int
    box_width: int
    boxes: dict[str, _Point]  # module -> top left
    bands: list[tuple[str, int, int]]  # layer, top, height
    paths: dict[_Edge, list[_Point]]


def _lanes(spans: Mapping[str, list[int]]) -> dict[str, int]:
    """Number the lines in one gap so that overlapping ones differ if possible."""
    ends: list[int] = []
    lanes = {}
    for name, span in sorted(spans.items(), key=lambda item: (item[1], item[0])):
        low, high = span
        lane = next((i for i, end in enumerate(ends) if end < low), len(ends))
        if lane == _MAX_LANES:
            lane = len(lanes) % _MAX_LANES
        elif lane == len(ends):
            ends.append(high)
        ends[lane] = max(ends[lane], high)
        lanes[name] = lane
    return lanes


def _extend(spans: dict[str, list[int]], name: str, *ends: int) -> None:
    known = spans.get(name, [])
    spans[name] = [min(*known, *ends), max(*known, *ends)]


def _plan(modules: list[Module], edges: Iterable[_Edge], columns: int) -> _Plan:
    """Lay modules out in rows by layer and route their dependencies between them.

    Lines run only in the gaps between rows and columns, so they never cross a box.
    In each gap, a module's outgoing lines share one lane.
    """
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    layers: dict[str, list[str]] = {}
    for module in modules:
        layers.setdefault(module.layer, []).append(module.name)
    columns = min(columns, max(map(len, layers.values())))

    cells: dict[str, tuple[int, int]] = {}  # module -> row, column
    band_rows = []
    row = 0
    for layer in sorted(layers, key=lambda name: (order.get(name, len(order)), name)):
        names = layers[layer]
        first = row
        for start in range(0, len(names), columns):
            chunk = names[start:start + columns]
            indent = (columns - len(chunk)) // 2
            cells.update((name, (row, indent + i)) for i, name in enumerate(chunk))
            row += 1
        band_rows.append((layer, first, row))

    # Gap n is above row n or left of column n. A route leaves its source into gap
    # ``leave`` and reaches its target from gap ``enter``; if these differ, it
    # changes over through the column gap ``via``.
    routes = {}
    vertical: list[dict[str, list[int]]] = [{} for _ in range(columns + 1)]
    for source, target in sorted(edges):
        (from_row, from_column), (to_row, to_column) = cells[source], cells[target]
        leave = from_row + (to_row >= from_row)
        enter = to_row + (to_row <= from_row)
        via = from_column + (to_column >= from_column)
        routes[source, target] = leave, enter, via
        if leave != enter:
            _extend(vertical[via], source, leave, enter)

    box_width = max(_MIN_BOX_WIDTH,
                    *(_box_width(_shorten(module.name)) for module in modules))
    column_lanes = [_lanes(spans) for spans in vertical]
    lane_x, column_x = [], []
    x = _MARGIN + _LAYER_WIDTH
    for lanes in column_lanes:
        lane_x.append(x + _LANE * 2)
        x += _LANE * (max(lanes.values(), default=-1) + 4)
        column_x.append(x)
        x += box_width
    width = column_x[-1] + _MARGIN

    horizontal: list[dict[str, list[int]]] = [{} for _ in range(row + 1)]
    turns = {}
    for (source, target), (leave, enter, via) in routes.items():
        out = column_x[cells[source][1]] + box_width // 2
        into = column_x[cells[target][1]] + box_width // 2
        out += (_DOWN if leave > cells[source][0] else _UP)[0]
        into += (_DOWN if enter == cells[target][0] else _UP)[1]
        across = lane_x[via] + _LANE * column_lanes[via].get(source, 0)
        turns[source, target] = out, across, into
        if leave == enter:
            _extend(horizontal[leave], source, out, into)
        else:
            _extend(horizontal[leave], source, out, across)
            _extend(horizontal[enter], source, across, into)

    row_lanes = [_lanes(spans) for spans in horizontal]
    lane_y, row_y = [], []
    y = _HEADER + 4
    for index, lanes in enumerate(row_lanes):
        lane_y.append(y + _STUB)
        if index:
            y += 2 * _STUB + _LANE * max(lanes.values(), default=0)
        else:
            y += 8
        row_y.append(y)
        y += _BOX_HEIGHT
    height = row_y[-1] + _MARGIN

    paths = {}
    for (source, target), (leave, enter, _) in routes.items():
        out, across, into = turns[source, target]
        start = row_y[cells[source][0]] + (_BOX_HEIGHT if leave > cells[source][0] else -1)
        end = row_y[cells[target][0]] + (_BOX_HEIGHT if enter > cells[target][0] else -1)
        y1 = lane_y[leave] + _LANE * row_lanes[leave][source]
        y2 = lane_y[enter] + _LANE * row_lanes[enter][source]
        change = [] if leave == enter else [(across, y1), (across, y2)]
        paths[source, target] = [(out, start), (out, y1), *change, (into, y2), (into, end)]

    return _Plan(
        width, height, box_width,
        {name: (column_x[column], row_y[row]) for name, (row, column) in cells.items()},
        [(layer, row_y[first] - 8, row_y[last - 1] + _BOX_HEIGHT + 16 - row_y[first])
         for layer, first, last in band_rows],
        paths)


def _fit(modules: list[Module], edges: set[_Edge]) -> _Plan:
    """The plan for as many of ``modules``, taken from the front, as fit."""
    row_height = _BOX_HEIGHT + 2 * _STUB  # at least
    # Bounds the work on a huge graph; boxes this many to a row are unusually small.
    modules = modules[:16 * (_MAX_SIZE // row_height)]
    widest = max(Counter(module.layer for module in modules).values())

    def plan(columns: int) -> _Plan:
        names = {module.name for module in modules}
        return _plan(modules, [e for e in edges if names.issuperset(e)], columns)

    columns = 4
    best = plan(columns)
    while best.height > _GOOD_HEIGHT and columns < widest:
        columns += 1
        wider = plan(columns)
        if wider.width > _MAX_SIZE:
            columns -= 1
            break
        best = wider
    while best.height > _MAX_SIZE:
        excess = (best.height - _MAX_SIZE) // (2 * row_height)
        del modules[-max(1, excess):]
        best = plan(columns)
        while best.width > _MAX_SIZE:
            columns -= 1
            best = plan(columns)
    return best


def _architecture_frames(graph: RepoGraph) -> list[_Frame]:
    title = "Architecture"
    if not graph.modules:
        return _message(title, _NO_MODULES)
    ranks = _ranks(graph)
    modules = sorted({module.name: module for module in graph.modules}.values(),
                     key=lambda module: (ranks[module.name], module.name))
    plan = _fit(modules, {(d.source, d.target) for d in graph.dependencies
                          if d.source != d.target and d.source in ranks and d.target in ranks})

    base = _Canvas(max(plan.width, _MIN_WIDTH), plan.height)
    base.header(title, _note(len(plan.boxes), len(modules), "modules"))
    for layer, top, height in plan.bands:
        base.panel(_MARGIN - 8, top, base.width - 2 * _MARGIN + 16, height, _BAND, _RULE)
        base.text(_MARGIN, top + 8 + (_BOX_HEIGHT - _CAP_HEIGHT) // 2,
                  _shorten(layer, 11), _MUTED)
    for path in plan.paths.values():
        base.arrow(path, _LINE)

    def draw_box(canvas: _Canvas, name: str, lit: bool = False) -> None:
        canvas.box(*plan.boxes[name], plan.box_width, _shorten(name), lit)

    for name in plan.boxes:
        draw_box(base, name)

    def highlight(names: Iterable[str], edges: Iterable[_Edge] = (),
                  part: float = 1) -> _Canvas:
        canvas = base.copy()
        for edge in edges:
            path = plan.paths[edge]
            if part < 1:
                canvas.line(_advance(path, int(_length(path) * part)), _ACCENT, 3)
            else:
                canvas.arrow(path, _ACCENT, 3)
        for name in names:
            draw_box(canvas, name, lit=True)
        return canvas

    # One step per importing module, or per module if none imports another.
    outgoing: dict[str, list[_Edge]] = {}
    for edge in plan.paths:
        outgoing.setdefault(edge[0], []).append(edge)
    sources = [module.name for module in modules
               if module.name in (outgoing or plan.boxes)]
    size = -(-len(sources) // _MAX_STEPS)
    frames = [(highlight(name for name in plan.boxes if ranks[name] == 0), 100)]
    for start in range(0, len(sources), size):
        names = sources[start:start + size]
        edges = [edge for name in names for edge in outgoing.get(name, ())]
        frames.append((highlight(names, edges, 0.5), 35))
        frames.append((highlight({*names, *(target for _, target in edges)}, edges), 75))
    return [*frames, (base, 150)]


# -- Flows -----------------------------------------------------------------

_ARROW = 40
_FLOW_GAP = 18  # between flows
_LINE_GAP = 22  # between the lines of one flow
_FLOW_TITLE = 18
# Steps drawn per flow: at first, and if not every flow fits that way. The first
# number also bounds the frames: at least two for each step but the last.
_STEP_LIMITS = (28, 12)


@dataclass(frozen=True)
class _Row:
    """One flow: its boxes, and the arrow from each to the next."""

    title: str
    top: int
    bottom: int
    boxes: list[tuple[int, int, int, str]]  # left, top, width, label
    paths: list[list[_Point]]


def _flow_row(title: str, steps: tuple[str, ...], top: int, limit: int) -> _Row:
    labels = [_shorten(step) for step in steps]
    if len(labels) > limit:
        # The marker still has to arrive at the last step.
        hidden = len(labels) - limit + 1
        labels[limit - 2:-1] = [f"... {hidden} steps not shown"]

    boxes: list[tuple[int, int, int, str]] = []
    paths: list[list[_Point]] = []
    half = _BOX_HEIGHT // 2
    x, y = _MARGIN, top + _FLOW_TITLE
    for label in labels:
        width = _box_width(label)
        if boxes:
            start = (x, y + half)
            if x + _ARROW + width > _MAX_SIZE - _MARGIN:
                turn = x + 10
                x, y = _MARGIN, y + _BOX_HEIGHT + _LINE_GAP
                between = y - _LINE_GAP // 2
                bends = [(turn, start[1]), (turn, between), (x, between), (x, y + half)]
            else:
                bends = []
            x += _ARROW
            paths.append([start, *bends, (x - 1, y + half)])
        boxes.append((x, y, width, label))
        x += width
    return _Row(_shorten(title, 100), top, y + _BOX_HEIGHT, boxes, paths)


def _is_helper(step: str) -> bool:
    """Whether a function, method or class in a step's name is internal."""
    return any(name.startswith("_") and not name.startswith("__")
               for name in step.rpartition(":")[2].split("."))


def select_flows(graph: RepoGraph) -> tuple[Flow, ...]:
    """The flows that the flow image shows, in display order.

    Flows of test modules are left out unless there are no others, and so are
    steps in internal helpers, except a flow's first step, unless fewer than 2
    steps would remain. Of the resulting flows, those whose steps are all
    contained in another one are left out; of equal ones the first is kept.
    """
    ranks = _ranks(graph)
    flows = [flow for flow in graph.flows if not _is_test(flow.module)] or list(graph.flows)
    # The graph's own order says how the alternatives of an entrypoint follow each other.
    flows.sort(key=lambda flow: ranks.get(flow.module, len(ranks)))
    for index, flow in enumerate(flows):
        steps = (*flow.steps[:1], *(s for s in flow.steps[1:] if not _is_helper(s)))
        if len(steps) >= 2:
            flows[index] = replace(flow, steps=steps)

    contents = [frozenset(flow.steps or (flow.entrypoint,)) for flow in flows]
    containing: dict[str, list[int]] = {}
    for index, content in enumerate(contents):
        for step in content:
            containing.setdefault(step, []).append(index)

    def is_contained(index: int) -> bool:
        content = contents[index]
        candidates = min((containing[step] for step in content), key=len)
        return any(content < contents[other] or content == contents[other] and other < index
                   for other in candidates)

    return tuple(flow for index, flow in enumerate(flows) if not is_contained(index))


def _flow_frames(graph: RepoGraph) -> list[_Frame]:
    title = "Flows"
    if not graph.flows:
        return _message(title, _NO_FLOWS)
    flows = select_flows(graph)
    rows: list[_Row] = []
    for limit in _STEP_LIMITS:
        rows, top = [], _HEADER + 8
        for flow in flows:
            row = _flow_row(flow.label, flow.steps or (flow.entrypoint,), top, limit)
            if row.bottom > _MAX_SIZE - _MARGIN:
                break
            rows.append(row)
            top = row.bottom + _FLOW_GAP
        if len(rows) == len(flows):
            break

    # Lines that wrap turn 10 pixels right of their last box, inside the margin.
    right = max(x + width for row in rows for x, _, width, _ in row.boxes)
    right = max(right, *(_MARGIN + _text_width(row.title) for row in rows))
    base = _Canvas(max(_MIN_WIDTH, right + _MARGIN), rows[-1].bottom + _MARGIN)
    base.header(title, _note(len(rows), len(graph.flows), "flows"))
    for row in rows:
        base.text(_MARGIN, row.top, row.title, _INK)
        for path in row.paths:
            base.arrow(path, _LINE)
        for box in row.boxes:
            base.box(*box)

    hops = max(len(row.paths) for row in rows)
    if not hops:  # nothing to move along: blink
        lit = base.copy()
        for row in rows:
            lit.box(*row.boxes[0], lit=True)
        return [(lit, 80), (base, 80)] * 2

    # All flows move at once, one arrow in ``pace`` frames, and wait at their end.
    pace = min(5, (_MAX_FRAMES - 1) // hops)
    frames = []
    for tick in range(hops * pace + 1):
        hop, part = divmod(tick, pace)
        canvas = base.copy()
        for row in rows:
            if part and hop < len(row.paths):
                path = row.paths[hop]
                done = _advance(path, _length(path) * part // pace)
                canvas.line(done, _ACCENT, 3)
                canvas.marker(done[-1])
                # The marker may overlap the boxes at both ends.
                for box in row.boxes[hop:hop + 2]:
                    canvas.box(*box)
            else:
                canvas.box(*row.boxes[min(hop, len(row.paths))], lit=True)
        frames.append((canvas, 12 if part else 45))
    frames[-1] = frames[-1][0], 200
    return frames


# -- Public functions ------------------------------------------------------

def render_architecture_gif(graph: RepoGraph, *,
                            profile: DesignProfile | None = None) -> bytes:
    """Modules by layer, with their dependencies lit up from the entrypoints on."""
    return _encode(_architecture_frames(graph), _palette(profile or load_profile()))


def render_flow_gif(graph: RepoGraph, *, profile: DesignProfile | None = None) -> bytes:
    """The flows of :func:`select_flows`, with a marker moving through their steps."""
    return _encode(_flow_frames(graph), _palette(profile or load_profile()))
