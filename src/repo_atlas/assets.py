"""The design language's fixed files: icons and packaged profiles.

They are package data in ``repo_atlas/assets``. An icon's shape never changes; its color
is the profile token that it names, so the markup here holds no color of its own.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files


@dataclass(frozen=True)
class Icon:
    name: str
    title: str
    token: str  # the CSS variable for its color, such as "--warning"
    svg: str  # what goes inside a 16 x 16 <svg>, drawn in currentColor
    bitmap: tuple[str, ...]  # 14 rows of "#" and "." for the GIFs


def read_asset(name: str) -> dict:
    """The JSON file ``name`` in ``repo_atlas/assets``, freshly parsed."""
    return json.loads(files("repo_atlas").joinpath("assets", name).read_text(encoding="utf-8"))


@cache
def _icons() -> dict[str, Icon]:
    return {
        name: Icon(name, data["title"], data["color"], data["svg"], tuple(data["bitmap"]))
        for name, data in read_asset("icons.json").items()
    }


def icon(name: str) -> Icon:
    """The icon ``name``. Raises ``ValueError`` if there is none."""
    try:
        return _icons()[name]
    except KeyError:
        raise ValueError(f"unknown icon: {name!r}") from None


def icon_html(name: str, size: int = 14) -> str:
    """``name`` as inline SVG for HTML text. Always put a word next to it."""
    return (
        f'<svg class="icon" aria-hidden="true" width="{size}" height="{size}" '
        f'viewBox="0 0 16 16">{icon(name).svg}</svg>'
    )
