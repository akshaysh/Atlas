"""Text for diagrams: cleaned, measured and shortened."""

from __future__ import annotations

import html
import math
import unicodedata
from collections.abc import Callable, Iterable

ELLIPSIS = "…"
_MONO_EM = 0.6


def clean_text(text: str) -> str:
    """Collapse ``text`` to one line of printable characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def escape_text(text: str) -> str:
    return html.escape(clean_text(text))


def counted(count: int, noun: str) -> str:
    return f"{count:,} {noun}" + ("" if count == 1 else "s")


def joined_names(names: Iterable[str]) -> str:
    *most, last = names
    return f"{', '.join(most)} and {last}" if most else last


def _char_em(char: str) -> float:
    """About how wide ``char`` is in a body font, as a part of the font size.

    The profile's font is not known here. These are the widths of semibold Segoe UI,
    rounded up; the style sheet cuts off what is wider still.
    """
    if unicodedata.combining(char):
        return 0
    if unicodedata.east_asian_width(char) in "WF":
        return 1.1
    if char in "ijl|!'.,:;`I ()[]{}-/\\\"ftr":
        return 0.36
    if char in "mwMW@%…—&":
        return 0.95
    if char.isupper():
        return 0.68
    return 0.55


def text_width(text: str, size: float) -> float:
    return size * sum(map(_char_em, text))


def mono_width(text: str) -> float:
    """The width of ``text`` in the 12px mono font."""
    return 12 * _MONO_EM * sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def line_count(text: str, width: float, size: float) -> int:
    """How many lines ``text`` takes when it wraps, also inside words that are too long."""
    lines, used = 1, 0.0
    for word in text.split():
        needed = text_width(word, size)
        space = text_width(" ", size) if used else 0
        if used + space + needed <= width:
            used += space + needed
            continue
        if used:
            lines, used = lines + 1, 0.0
        for char in word:
            step = text_width(char, size)
            if used + step > width:
                lines, used = lines + 1, 0.0
            used += step
    return lines


def wrap_text(text: str, width: float, size: float) -> list[str]:
    """``text`` as lines of the body font. Nothing is cut: a word that is too long goes on."""

    def fits(line: str) -> bool:
        return text_width(line, size) <= width

    def fitting(word: str) -> int:
        """How many characters of ``word`` fit on a line, but at least one."""
        return max(1, highest(len(word), lambda count: fits(word[:count])))

    lines: list[str] = []
    line = ""
    for word in clean_text(text).split():
        if line and fits(f"{line} {word}"):
            line = f"{line} {word}"
            continue
        if line:
            lines.append(line)
        while (count := fitting(word)) < len(word):
            lines.append(word[:count])
            word = word[count:]
        line = word
    return [*lines, line] if line else lines


def shorten(text: str, fits: Callable[[str], bool], start: float = 0.5) -> str:
    """``text``, with as many words of its middle left out as it takes until it ``fits``.

    ``start`` is the part of what is kept that comes from the start of the text; with 1,
    only the end is left out. A word is cut only if there is no room for the first one;
    if there is just room for that word, it stands without an ellipsis.
    """
    if fits(text):
        return text
    words = text.split()
    keep = highest(len(words) - 1, lambda count: fits(_without_words(words, count, start)))
    if keep:
        return _without_words(words, keep, start)
    if len(words) > 1:
        first = words[0].rstrip(" ,;:.") or words[0]
        if fits(first):
            return first
    return shorten_word(text, fits, start if len(words) == 1 else 1)


def shorten_word(text: str, fits: Callable[[str], bool], start: float) -> str:
    """Like ``shorten``, but by characters, for text that is one word or a path."""
    if fits(text):
        return text
    keep = highest(len(text) - 1, lambda count: fits(_without_middle(text, count, start)))
    return _without_middle(text, keep, start)


def shorten_path(path: str, width: float) -> str:
    """A path for the mono font. Most of what is kept is its end, the file name."""
    return shorten_word(clean_text(path), lambda text: mono_width(text) <= width, start=0.3)


def highest(high: int, fits: Callable[[int], bool]) -> int:
    """The highest number up to ``high`` that ``fits``, or 0."""
    low = 0
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def _without_words(words: list[str], keep: int, start: float) -> str:
    before = math.ceil(keep * start)
    first, last = " ".join(words[:before]), " ".join(words[len(words) - (keep - before) :])
    return f"{first} {ELLIPSIS} {last}" if last else first.rstrip(" ,;:.") + ELLIPSIS


def _without_middle(text: str, keep: int, start: float) -> str:
    before = int(keep * start)
    return text[:before] + ELLIPSIS + text[len(text) - (keep - before) :]
