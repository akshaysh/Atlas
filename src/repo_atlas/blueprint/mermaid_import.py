"""Import a Mermaid flowchart as a blueprint, the content of ``.atlas-arch.json``.

``import_mermaid`` reads the usual syntax of ``flowchart`` and ``graph``: nodes and their
shapes, links and their labels, and subgraphs. Styles, classes, clicks and comments say
nothing about the content and are skipped. Anything else is an error that names its line,
so that no part of a diagram is lost unnoticed.

A blueprint knows less than Mermaid in some places. Zones do not nest, so a node is in the
innermost of its subgraphs, and a subgraph without nodes of its own is left out. A flow has
no zones at all. An edge cannot lead to a zone, so a link to a subgraph is an error.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from itertools import product

from repo_atlas.blueprint.spec import architecture_from_blueprint, flow_from_blueprint
from repo_atlas.common.text import clean_text

MODES = ("auto", "arch", "flow")

# The brackets of each shape, where an opening one comes before any other that it starts with.
_SHAPES = (
    ("(((", (")))",), "oval"),
    ("((", ("))",), "oval"),
    ("([", ("])",), "oval"),
    ("(", (")",), "box"),
    ("[[", ("]]",), "box"),
    ("[(", (")]",), "cylinder"),
    ("[/", ("/]", "\\]"), "box"),
    ("[\\", ("\\]", "/]"), "box"),
    ("[", ("]",), "box"),
    ("{{", ("}}",), "box"),
    ("{", ("}",), "diamond"),
    (">", ("]",), "box"),
)
_ARCH_KINDS = {"oval": ("entry", "ENTRY"), "cylinder": ("store", "STORE")}
_SERVICE = ("service", "SVC")
_ARCH_EDGES = {"solid": "primary", "dashed": "async", "thick": "primary"}
_FLOW_EDGES = {"solid": "branch", "dashed": "loop", "thick": "happy"}

_FRONT_MATTER = re.compile(r"\A\s*---[ \t]*\n.*?\n[ \t]*---[ \t]*(?=\n|\Z)", re.DOTALL)
_DIRECTIVE = re.compile(r"%%\{.*?\}%%", re.DOTALL)
_COMMENT = re.compile(r"^[ \t]*%%.*$", re.MULTILINE)

_BLANK = re.compile(r"[\s;]*")
_STATEMENT_END = re.compile(r"[ \t]*(?:%%[^\n]*)?(?:[;\n]|\Z)")
_HEADER = re.compile(r"(?:flowchart|graph)(?:[ \t]+(TB|TD|BT|LR|RL))?(?=[ \t]*(?:%%|[;\n]|\Z))")
_IGNORED = re.compile(
    r"(?:classDef|class|style|linkStyle|click)[ \t]+(?=[\w\"])(?:\"[^\"\n]*\"|[^;\n\"])*"
    r"|direction[ \t]+(?:TB|TD|BT|LR|RL)\b"
    r"|accTitle[ \t]*:[^\n]*|accDescr[ \t]*:[^\n]*|accDescr\s*\{[^}]*\}"
)
_SUBGRAPH = re.compile(r"subgraph(?=[\s;]|\Z)[ \t]*")
_END = re.compile(r"end(?=[ \t]*(?:%%|[;\n]|\Z))")

# A dash is only a part of an id between two other characters, as it also starts a link.
_ID = r"\w+(?:[-./:]\w+)*"
_NODE_ID = re.compile(_ID)
_CLASS = re.compile(r":::[\w-]+")
_AND = re.compile(r"\s*&\s*")
_QUOTED = r'\s*"(?P<quoted>[^"]*)"\s*'
_ZONE = re.compile(rf'(?P<id>{_ID})[ \t]*\[(?:{_QUOTED}|(?P<plain>[^\[\]"\n]*))\]')
_ZONE_TITLE = re.compile(r'"(?P<quoted>[^"\n]*)"|(?P<plain>[^\[\]";\n]+)')

# A link may start on the next line, but there an "x" or "o" would be the id of a node.
_LINK_START = r"(?:[ \t]*(?:\w+@)?(?P<tail>[xo<])?|\s*)"
_LINKS = (
    ("hidden", re.compile(r"\s*~~~+\s*")),
    ("solid", re.compile(_LINK_START + r"--+(?P<head>[-xo>])\s*")),
    ("thick", re.compile(_LINK_START + r"==+(?P<head>[=xo>])\s*")),
    ("dashed", re.compile(_LINK_START + r"-?\.+-(?P<head>[xo>]?)\s*")),
)
_LINK_TEXT = r'(?:[ \t]*"(?P<quoted>[^"]*)"\s*|(?P<plain>[^\n"]+?))'
_TEXT_LINKS = (
    ("solid", re.compile(_LINK_START + "--" + _LINK_TEXT + r"--+(?P<head>[-xo>])\s*")),
    ("thick", re.compile(_LINK_START + "==" + _LINK_TEXT + r"==+(?P<head>[=xo>])\s*")),
    ("dashed", re.compile(_LINK_START + r"-\." + _LINK_TEXT + r"\.+-(?P<head>[xo>]?)\s*")),
)
_PIPE_LABEL = re.compile(rf'\|(?:{_QUOTED}|(?P<plain>[^|"\n]*))\|\s*')

_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_MARKUP = re.compile(
    r"</?(?:b|i|u|em|strong|small|sub|sup|code|span|div|p|center|font)(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)
_ICON = re.compile(r"\bfa[bklrs]?:fa-[\w-]+")
_ENTITY = re.compile(r"#(\w+);")


@dataclass
class _Node:
    id: str
    title: str
    subtitle: str = ""
    shape: str = "box"  # box | oval | cylinder | diamond


@dataclass(frozen=True)
class _Edge:
    source: str
    target: str
    label: str
    line: str  # solid | dashed | thick


@dataclass
class _Chart:
    direction: str = "TB"
    nodes: dict[str, _Node] = field(default_factory=dict)
    edges: list[_Edge] = field(default_factory=list)
    zones: dict[str, str] = field(default_factory=dict)  # id to label
    zone_of: dict[str, str] = field(default_factory=dict)  # node to zone


def import_mermaid(text: str, *, mode: str = "auto") -> dict:
    """The blueprint of the Mermaid flowchart ``text``, always the same for the same text.

    With the mode ``arch`` it has ``zones``, ``nodes`` and ``edges``, and with ``flow`` only
    a ``flow``. ``auto`` makes a flow of a chart with a decision, or of one that runs from
    top to bottom and has an oval, and an architecture of any other. A dashed link is
    ``async`` or a ``loop``, and a thick one ``primary`` or ``happy``.

    Raises ``ValueError`` for an unknown mode, for text that is empty or not a supported
    flowchart, and for one that a blueprint cannot hold, such as one with too many nodes.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r}; valid: {', '.join(MODES)}")
    chart = _Parser(text).parse()
    if mode == "auto":
        shapes = {node.shape for node in chart.nodes.values()}
        is_flow = "diamond" in shapes or chart.direction in ("TB", "TD") and "oval" in shapes
        mode = "flow" if is_flow else "arch"
    spec = _flow(chart) if mode == "flow" else _architecture(chart)
    try:
        if mode == "flow":
            flow_from_blueprint(spec["flow"])
        else:
            architecture_from_blueprint(spec)
    except ValueError as error:
        raise ValueError(f"the Mermaid flowchart does not fit into a blueprint: {error}") from error
    return spec


# -- Blueprints ------------------------------------------------------------


def _filled(**values: str) -> dict[str, str]:
    """``values`` without the empty ones, which a blueprint can leave out."""
    return {key: value for key, value in values.items() if value}


def _edges(chart: _Chart, kinds: dict[str, str]) -> list[dict]:
    return [
        _filled(source=edge.source, target=edge.target, label=edge.label, kind=kinds[edge.line])
        for edge in chart.edges
    ]


def _architecture(chart: _Chart) -> dict:
    nodes = []
    for node in chart.nodes.values():
        kind, badge = _ARCH_KINDS.get(node.shape, _SERVICE)
        nodes.append(
            _filled(
                id=node.id,
                title=node.title,
                subtitle=node.subtitle,
                badge=badge,
                kind=kind,
                zone=chart.zone_of.get(node.id, ""),
            )
        )
    used = {node.get("zone") for node in nodes}
    return {
        "zones": [
            {"id": name, "label": label} for name, label in chart.zones.items() if name in used
        ],
        "nodes": nodes,
        "edges": _edges(chart, _ARCH_EDGES),
    }


def _flow(chart: _Chart) -> dict:
    ovals = _oval_kinds(chart)
    return {
        "flow": {
            "nodes": [
                _filled(
                    id=node.id,
                    label=node.title,
                    subtitle=node.subtitle,
                    kind=ovals.get(node.id, "decision" if node.shape == "diamond" else "step"),
                )
                for node in chart.nodes.values()
            ],
            "edges": _edges(chart, _FLOW_EDGES),
        }
    }


def _oval_kinds(chart: _Chart) -> dict[str, str]:
    """Whether each oval is a ``start`` or an ``end``, which only its links tell.

    An oval that a link leads to is an end, even if the flow goes on from there.
    """
    entered = {edge.target for edge in chart.edges}
    left = {edge.source for edge in chart.edges}
    ovals = [node.id for node in chart.nodes.values() if node.shape == "oval"]
    kinds = {name: "end" if name in entered else "start" for name in ovals}
    if "start" not in kinds.values():
        # Something leads back to the start, so it looks like an end.
        first = next((name for name in ovals if name in left), None)
        if first is not None:
            kinds[first] = "start"
    return kinds


# -- Labels ----------------------------------------------------------------


def _decode(text: str) -> str:
    text = _ICON.sub("", _MARKUP.sub("", text))
    # Mermaid writes entities as #quot; or #35; instead of &quot; or &#35;.
    text = _ENTITY.sub(
        lambda match: f"&#{match[1]};" if match[1].isdecimal() else f"&{match[1]};", text
    )
    return clean_text(html.unescape(text))


def _label_lines(text: str) -> tuple[str, str]:
    """The first line of a label, and all others as one."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] == "`":  # a Markdown string
        text = text[1:-1]
    lines = [line for part in _BREAK.split(text) if (line := _decode(part))]
    return (lines[0], " ".join(lines[1:])) if lines else ("", "")


def _one_line(match: re.Match) -> str:
    """The label in the groups ``quoted`` or ``plain`` of ``match``."""
    quoted = match["quoted"]
    return " ".join(_label_lines(match["plain"] if quoted is None else quoted)).strip()


# -- Syntax ----------------------------------------------------------------


def _blank_lines(match: re.Match) -> str:
    return "\n" * match[0].count("\n")  # so that errors still name the right line


class _Parser:
    def __init__(self, text: str) -> None:
        text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        for pattern in (_FRONT_MATTER, _DIRECTIVE, _COMMENT):
            text = pattern.sub(_blank_lines, text)
        self.text = text
        self.position = 0
        self.chart = _Chart()
        # The open subgraphs: id, position, and the nodes that are named in them.
        self.open: list[tuple[str, int, list[str]]] = []

    def parse(self) -> _Chart:
        self._take(_BLANK)
        if self.position == len(self.text):
            raise ValueError("the Mermaid text is empty")
        header = self._take(_HEADER)
        if header is None:
            raise self._error(
                "expected 'flowchart' or 'graph' with a direction (LR, RL, TD, TB or BT), not"
            )
        self.chart.direction = header[1] or "TB"
        self._end_statement()
        while self._take(_BLANK) and self.position < len(self.text):
            self._statement()
            self._end_statement()
        if self.open:
            name, position, _ = self.open[-1]
            raise ValueError(f"line {self._line(position)}: subgraph {name!r} has no 'end'")
        self._drop_zone_nodes()
        if not self.chart.nodes:
            raise ValueError("the Mermaid flowchart has no nodes")
        return self.chart

    def _take(self, pattern: re.Pattern) -> re.Match | None:
        match = pattern.match(self.text, self.position)
        if match is not None:
            self.position = match.end()
        return match

    def _line(self, position: int) -> int:
        return self.text.count("\n", 0, position) + 1

    def _error(self, problem: str) -> ValueError:
        rest = self.text[self.position :].partition("\n")[0].strip()
        if len(rest) > 60:
            rest = rest[:59] + "…"
        rest = repr(rest) if rest else "the end of the line"
        return ValueError(f"line {self._line(self.position)}: {problem} {rest}")

    def _end_statement(self) -> None:
        if self._take(_STATEMENT_END) is None:
            raise self._error("unsupported Mermaid syntax at")

    def _statement(self) -> None:
        if self._take(_IGNORED):
            return
        if self._take(_SUBGRAPH):
            self._open_zone()
        elif _END.match(self.text, self.position):
            if not self.open:
                raise self._error("there is no open subgraph for")
            self._take(_END)
            name, _, members = self.open.pop()
            # The innermost subgraph ends first, and then keeps the node.
            for member in members:
                self.chart.zone_of.setdefault(member, name)
        else:
            self._chain()

    def _open_zone(self) -> None:
        position = self.position
        zones = self.chart.zones
        match = self._take(_ZONE)
        if match is not None:
            name = match["id"]
            label = _one_line(match) or name
        else:
            match = self._take(_ZONE_TITLE)
            label = _one_line(match) if match else ""
            if not label:
                self.position = position
                raise self._error("expected the name of a subgraph, not")
            name, number = label, 1
            # A title with spaces is no id, so another one like it is another subgraph.
            while name in zones and not _NODE_ID.fullmatch(label):
                number += 1
                name = f"{label} ({number})"
        zones.setdefault(name, label)
        self.open.append((name, position, []))

    def _chain(self) -> None:
        """Nodes and the links between them, such as ``A & B --> C --> D``."""
        sources = self._group()
        while (link := self._link()) is not None:
            line, label, both_ways = link
            targets = self._group()
            if line != "hidden":
                pairs = list(product(sources, targets))
                if both_ways:
                    pairs += [(target, source) for source, target in pairs]
                self.chart.edges += [_Edge(*pair, label, line) for pair in pairs]
            sources = targets

    def _group(self) -> list[str]:
        names = [self._node()]
        while self._take(_AND):
            names.append(self._node())
        return names

    def _link(self) -> tuple[str, str, bool] | None:
        """The line and the label of a link, and whether it has an arrow at both ends."""
        for line, pattern in _LINKS:
            match = self._take(pattern)
            if match is not None:
                piped = self._take(_PIPE_LABEL)
                label = _one_line(piped) if piped else ""
                ends = match.groupdict()
                return line, label, ends.get("tail") == "<" and ends.get("head") == ">"
        for line, pattern in _TEXT_LINKS:
            match = self._take(pattern)
            if match is not None:
                label = _one_line(match)
                ends = match.groupdict()
                return line, label, ends.get("tail") == "<" and ends.get("head") == ">"
        return None

    def _node(self) -> str:
        match = self._take(_NODE_ID)
        if match is None:
            raise self._error("expected a node, not")
        name = match[0]
        node = self.chart.nodes.setdefault(name, _Node(name, name))
        for opening, closings, shape in _SHAPES:
            if self.text.startswith(opening, self.position):
                title, node.subtitle = _label_lines(self._shape_text(opening, closings))
                node.title, node.shape = title or name, shape
                break
        self._take(_CLASS)
        if self.open:
            self.open[-1][2].append(name)
        return name

    def _shape_text(self, opening: str, closings: tuple[str, ...]) -> str:
        closing = "|".join(map(re.escape, closings))
        match = re.compile(
            rf'{re.escape(opening)}(?:{_QUOTED}|(?P<plain>[^"\[\]{{}}]*?))(?:{closing})'
        ).match(self.text, self.position)
        if match is None:
            raise self._error(
                f"expected a label that ends with {' or '.join(closings)} "
                "and has quotes around any brackets in it, not"
            )
        self.position = match.end()
        return match["plain"] if match["quoted"] is None else match["quoted"]

    def _drop_zone_nodes(self) -> None:
        """Forget the nodes that turn out to be subgraphs, which may be defined later."""
        zones = self.chart.zones
        for edge in self.chart.edges:
            for name in (edge.source, edge.target):
                if name in zones:
                    raise ValueError(
                        f"the link {edge.source!r} -> {edge.target!r} connects the "
                        f"subgraph {name!r}, but a blueprint can only connect nodes; "
                        "link one of the nodes in it instead"
                    )
        for name in zones:
            self.chart.nodes.pop(name, None)
