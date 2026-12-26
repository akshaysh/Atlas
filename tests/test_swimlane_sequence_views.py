"""The panels of the swimlane and of the sequence of a blueprint."""

import copy
import random
import re
import unittest
from itertools import pairwise
from xml.etree import ElementTree

from atlas import folio
from atlas.output.design import BUILTIN_PRESETS
from atlas.output.drawing import read_diagrams
from atlas.output.export import resolve_svg_standalone
from atlas.output.layout_check import check_layout
from atlas.output.sequence_view import build_sequence_diagram, render_sequence_panel
from atlas.output.style_lint import lint_artifact
from atlas.output.swimlane_view import build_swimlane_diagram, render_swimlane_panel
from tests.helpers import Page

EVIL = "<script>alert('x')</script>\"&"
SWIMLANE = {
    "lanes": [
        {"id": "shop", "label": "Customer"},
        {"id": "api", "label": "Order service"},
        {"id": "pay", "label": "Payments"},
        {"id": "store", "label": "Warehouse"},
    ],
    "steps": [
        {"id": "place", "lane": "shop", "label": "Place order", "area": "web"},
        {"id": "check", "lane": "api", "label": "Check the stock", "subtitle": "All items"},
        {"id": "charge", "lane": "pay", "label": "Charge card", "focal": True},
        {"id": "refuse", "lane": "shop", "label": "See the refusal"},
        {"id": "confirm", "lane": "api", "label": "Confirm order"},
        {"id": "pack", "lane": "store", "label": "Pack parcel"},
        {"id": "receive", "lane": "shop", "label": "Receive parcel"},
    ],
    "edges": [
        {"source": "place", "target": "check", "label": "order", "kind": "handoff"},
        {"source": "check", "target": "charge", "label": "amount", "kind": "focal"},
        {"source": "charge", "target": "refuse", "label": "declined", "kind": "danger"},
        {"source": "charge", "target": "confirm", "label": "receipt", "kind": "handoff"},
        {"source": "check", "target": "confirm"},
        {"source": "confirm", "target": "pack", "label": "job", "kind": "handoff"},
        {"source": "pack", "target": "receive", "label": "parcel", "kind": "handoff"},
        {"source": "refuse", "target": "place", "label": "try again"},
    ],
    "note": "Refunds are left out.",
}


def message(source, target, label, kind="sync", activate=False):
    return {
        "source": source,
        "target": target,
        "label": label,
        "kind": kind,
        "activate": activate,
    }


SEQUENCE = {
    "actors": [
        {"id": "user", "label": "Browser"},
        {"id": "api", "label": "Gateway", "subtitle": "HTTP API", "area": "core", "focal": True},
        {"id": "db", "label": "Database"},
        {"id": "mail", "label": "Mail queue"},
    ],
    "messages": [
        message("user", "api", "POST /orders", "headline", True),
        message("api", "api", "validate"),
        message("api", "db", "insert order", activate=True),
        message("db", "api", "order id", "return"),
        message("api", "mail", "confirmation", "async"),
        message("api", "user", "201 Created", "return"),
    ],
    "fragments": [
        {
            "operator": "alt",
            "after_message": 4,
            "regions": [
                {"guard": "in stock", "messages": [message("api", "db", "reserve items")]},
                {"guard": "sold out", "messages": [message("api", "user", "409", "return")]},
            ],
        },
        {
            "operator": "loop",
            "after_message": 5,
            "regions": [{"guard": "each item", "messages": [message("mail", "mail", "render")]}],
        },
        {
            "operator": "opt",
            "after_message": 6,
            "regions": [{"guard": "newsletter", "messages": [message("user", "mail", "join")]}],
        },
    ],
}


def swimlane(orientation="horizontal", **changes):
    spec = {**copy.deepcopy(SWIMLANE), "orientation": orientation, **changes}
    return render_swimlane_panel(build_swimlane_diagram({"swimlane": spec}))


def sequence(**changes):
    spec = {**copy.deepcopy(SEQUENCE), **changes}
    return render_sequence_panel(build_sequence_diagram({"sequence": spec}))


def drawing(panel):
    """The <svg> of a panel, parsed."""
    return ElementTree.fromstring(re.search(r"<svg.*?</svg>", panel, re.DOTALL)[0])


def of_class(root, name):
    return [item for item in root.iter() if name in item.get("class", "").split()]


def corners(path):
    numbers = [float(number) for number in re.findall(r"-?[\d.]+", path.get("d"))]
    return list(zip(numbers[::2], numbers[1::2], strict=True))


def chain(count, orientation, lanes=1):
    """A swimlane with ``count`` steps one after the other."""
    return swimlane(
        orientation,
        lanes=[{"id": f"l{n}", "label": f"Lane {n}"} for n in range(lanes)],
        steps=[{"id": f"s{n}", "lane": f"l{n % lanes}", "label": f"Do {n}"} for n in range(count)],
        edges=[{"source": f"s{n}", "target": f"s{n + 1}"} for n in range(count - 1)],
    )


class PanelCase(unittest.TestCase):
    def check_panel(self, panel, *, strict=True):
        parsed = Page(panel)
        self.assertEqual(parsed.open, [])
        self.assertEqual(panel.count('class="legend-bar"'), 1)
        self.assertNotRegex(panel, r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsl")
        self.assertNotRegex(panel, r"(?i)shadow|filter|https?:|url\(|@import|<script")
        for profile in BUILTIN_PRESETS.values():
            self.assertEqual(lint_artifact(panel, profile), [])
        report = check_layout(panel)
        self.assertTrue(report.valid, report.issues)
        if strict:
            self.assertEqual(report.issues, ())
        return parsed


class BuildTests(unittest.TestCase):
    def test_optional(self):
        for build in (build_swimlane_diagram, build_sequence_diagram):
            self.assertIsNone(build(None))
            self.assertIsNone(build({"nodes": []}))
        for key, build in (
            ("swimlane", build_swimlane_diagram),
            ("sequence", build_sequence_diagram),
        ):
            with self.assertRaises(ValueError):
                build({key: None})

    def test_in_folio(self):
        self.assertIs(folio.build_swimlane_diagram, build_swimlane_diagram)
        self.assertIs(folio.render_swimlane_panel, render_swimlane_panel)
        self.assertIs(folio.build_sequence_diagram, build_sequence_diagram)
        self.assertIs(folio.render_sequence_panel, render_sequence_panel)

    def test_standalone(self):
        for panel in (swimlane(), swimlane("vertical"), sequence()):
            for profile in BUILTIN_PRESETS.values():
                for theme in ("light", "dark"):
                    with self.subTest(profile.name, theme=theme):
                        svg = resolve_svg_standalone(panel, profile, theme=theme)
                        ElementTree.fromstring(svg)
                        self.assertNotIn("var(", svg)
                        self.assertEqual(lint_artifact(svg, profile), [])
                        self.assertTrue(check_layout(svg).valid)

    def test_in_report(self):
        for key, build, render, edges in (
            ("swimlane", build_swimlane_diagram, render_swimlane_panel, 8),
            ("sequence", build_sequence_diagram, render_sequence_panel, 10),
        ):
            diagram = build({key: {"swimlane": SWIMLANE, "sequence": SEQUENCE}[key]})
            self.assertNotIn("data-node", render(diagram))
            parsed = Page(render(diagram, in_report=True))
            nodes = {item["data-node"] for item in parsed.having("data-node")}
            ends = [item for item in parsed.having("data-from") if "class" in item]
            self.assertEqual(len(ends), edges)
            for item in ends:
                self.assertLessEqual({item["data-from"], item["data-to"]}, nodes)


class SwimlaneTests(PanelCase):
    def test_panel(self):
        for orientation in ("horizontal", "vertical"):
            with self.subTest(orientation):
                panel = swimlane(orientation)
                parsed = self.check_panel(panel)
                self.assertIn("ORDER SERVICE", parsed.text)
                self.assertIn("Refunds are left out.", parsed.text)
                self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["web"])
                root = drawing(panel)
                self.assertEqual(len(of_class(root, "s-focal")), 1)
                self.assertEqual(len(of_class(root, "d-danger")), 1)
                self.assertEqual(len(of_class(root, "d-focal")), 1)
                for line in of_class(root, "d-line"):
                    for (x, y), (to_x, to_y) in pairwise(corners(line)):
                        self.assertTrue(x == to_x or y == to_y)

    def test_labels_are_beside_other_lines(self):
        for orientation in ("horizontal", "vertical"):
            [diagram] = read_diagrams(swimlane(orientation), "<memory>")
            for pill in diagram.of("pill"):
                behind = [
                    line
                    for line in diagram.lines
                    if any(pill.box.crossed_by(*ends) for ends in pairwise(line.points))
                ]
                self.assertEqual(len(behind), 1, pill.name)

    def test_focal_is_unlike_other_lines(self):
        for panel, style in ((swimlane(), "s-focal"), (sequence(), "q-headline")):
            self.assertRegex(panel, rf"\.{style} \.d-line {{ stroke: var\(--focus-edge\)")
        for profile in BUILTIN_PRESETS.values():
            for theme in ("light", "dark"):
                colors = getattr(profile, theme).filled(theme)
                self.assertNotEqual(colors.focus_edge, colors.structure)

    def test_steps_are_in_their_lanes(self):
        for axis, orientation in enumerate(("vertical", "horizontal")):
            root = drawing(swimlane(orientation))
            grid = corners(of_class(root, "s-grid")[0])
            borders = [start[axis] for start in grid[:-2:2]]
            self.assertEqual(len(borders), len(SWIMLANE["lanes"]) + 1)
            lanes = [lane["id"] for lane in SWIMLANE["lanes"]]
            boxes = of_class(root, "d-box")
            for step, box in zip(SWIMLANE["steps"], boxes, strict=True):
                start = float(box.get("xy"[axis]))
                end = start + float(box.get(("width", "height")[axis]))
                lane = lanes.index(step["lane"])
                self.assertLess(borders[lane], start)
                self.assertLess(end, borders[lane + 1])

    def test_watermarks(self):
        for orientation, every, axis in (("horizontal", 600, "x"), ("vertical", 400, "y")):
            with self.subTest(orientation):
                self.assertNotIn('<g class="s-watermark"', chain(2, orientation))
                # In the second of two lanes, there is room beside every other step.
                panel = chain(16, orientation, lanes=2)
                self.check_panel(panel, strict=False)
                root = drawing(panel)
                marks = of_class(root, "s-watermark")
                self.assertGreater(len(marks), 2)
                size = float(root.get("viewBox").split()[2 if axis == "x" else 3])
                boxes = [
                    [float(box.get(key)) for key in ("x", "y", "width", "height")]
                    for box in of_class(root, "d-box")
                ]
                for mark in marks:
                    self.assertEqual(mark.get("aria-hidden"), "true")
                    [text] = mark
                    place = float(text.get(axis)) - 32
                    self.assertEqual(place % every, 0)
                    self.assertGreaterEqual(size - 64 - place, 200)
                    x, y = float(text.get("x")), float(text.get("y"))
                    for left, top, width, height in boxes:
                        inside = left < x < left + width and top < y < top + height + 9
                        self.assertFalse(inside)

    def test_watermark_is_skipped_on_a_step(self):
        # A single lane of steps close to each other has fewer than there are places.
        root = drawing(chain(30, "vertical"))
        places = (float(root.get("viewBox").split()[3]) - 64 - 200) // 400
        self.assertLess(len(of_class(root, "s-watermark")), places)

    def test_escapes(self):
        lane = {"id": "l", "label": EVIL}
        steps = [
            {"id": name, "lane": "l", "label": EVIL, "subtitle": EVIL, "area": EVIL}
            for name in "ab"
        ]
        edge = {"source": "a", "target": "b", "label": EVIL}
        for orientation in ("horizontal", "vertical"):
            panel = swimlane(orientation, lanes=[lane], steps=steps, edges=[edge], note=EVIL)
            parsed = self.check_panel(panel, strict=False)
            self.assertIn(EVIL, parsed.text)
            self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})

    def test_any_graph(self):
        """No arrow passes through a step and no label covers another, whatever is linked."""
        numbers = random.Random(7)
        for case in range(60):
            count, lanes = numbers.randint(2, 12), numbers.randint(1, 5)
            names = [f"s{n}" for n in range(count)]
            steps = [
                {"id": name, "lane": f"l{numbers.randrange(lanes)}", "label": name}
                for name in names
            ]
            edges = []
            for _ in range(numbers.randint(0, 2 * count)):
                source, target = numbers.sample(names, 2)
                label = "x" * numbers.randint(0, 20)
                edges.append({"source": source, "target": target, "label": label})
            for orientation in ("horizontal", "vertical"):
                with self.subTest(case=case, orientation=orientation):
                    panel = swimlane(
                        orientation,
                        lanes=[{"id": f"l{n}", "label": f"Lane {n}"} for n in range(lanes)],
                        steps=steps,
                        edges=edges,
                    )
                    found = {issue.rule for issue in check_layout(panel).issues}
                    self.assertLessEqual(found, {"small-text", "many-crossings"})


class SequenceTests(PanelCase):
    def test_panel(self):
        parsed = self.check_panel(sequence())
        for text in ("ALT", "LOOP", "OPT", "[in stock]", "[sold out]", "[each item]"):
            self.assertIn(text, parsed.text)

    def test_marks(self):
        panel = sequence()
        root = drawing(panel)
        self.assertEqual(len(of_class(root, "q-life-grid")), 4)
        self.assertRegex(panel, r"\.q-life-grid \{[^}]*stroke-dasharray: 3 3;")
        bars = of_class(root, "q-bar-badge")
        self.assertEqual([bar.get("width") for bar in bars], ["8", "8"])
        self.assertEqual(len(of_class(root, "q-frame")), 3)
        self.assertEqual(len(of_class(root, "q-frame-divider")), 1)
        self.assertEqual(len(of_class(root, "d-open-head")), 1)
        self.assertEqual(len(of_class(root, "q-headline")), 1)
        self.assertEqual(len(of_class(root, "d-head")), 9)

    def test_kinds(self):
        for kind, style, head in (
            ("sync", "q-sync", "d-head"),
            ("return", "d-dashed", "d-head"),
            ("async", "d-dashed", "d-open-head"),
            ("headline", "q-headline", "d-head"),
        ):
            for target in ("db", "user"):
                panel = sequence(messages=[message("user", target, "go", kind)], fragments=[])
                self.check_panel(panel)
                [group] = of_class(drawing(panel), "q-text")
                self.assertIn(style, group.get("class").split())
                self.assertEqual(len(of_class(group, head)), 1)

    def test_from_top_to_bottom(self):
        [diagram] = read_diagrams(sequence(), "<memory>")
        tops = [line.points[0][1] for line in diagram.lines]
        self.assertEqual(len(tops), 10)
        self.assertEqual(tops, sorted(set(tops)))
        labels = [line.name.rpartition(": ")[2] for line in diagram.lines]
        # Each fragment is where ``after_message`` says.
        self.assertEqual(labels[4:6], ["reserve items", "409"])
        self.assertEqual(labels[7], "render")
        self.assertEqual(labels[9], "join")

    def test_self_message(self):
        root = drawing(sequence(messages=[message("db", "db", "vacuum")], fragments=[]))
        [line] = of_class(root, "d-line")
        points = corners(line)
        lifeline = corners(of_class(root, "q-life-grid")[2])[0][0]
        self.assertEqual(len(points), 4)
        self.assertEqual(points[0][0], lifeline)
        self.assertEqual(points[1][0], points[2][0])
        self.assertGreater(points[3][1], points[0][1])
        [head] = of_class(root, "d-head")
        self.assertEqual(corners(head)[0][0], lifeline)

    def test_activation(self):
        def bars(messages, fragments=()):
            root = drawing(sequence(messages=messages, fragments=list(fragments)))
            found = of_class(root, "q-bar-badge")
            lines = [corners(line)[0][1] for line in of_class(root, "d-line")]
            spans = [
                (float(bar.get("y")), float(bar.get("y")) + float(bar.get("height")))
                for bar in found
            ]
            return spans, lines, [float(bar.get("x")) for bar in found]

        call = message("user", "api", "call", activate=True)
        reply = message("api", "user", "reply", "return")
        spans, lines, _ = bars([call, message("api", "db", "ask"), reply, call])
        self.assertEqual(spans[0], (lines[0], lines[2]))
        self.assertEqual(spans[1][0], lines[3])
        # Without a return, a bar ends with the last message of its actor.
        spans, lines, _ = bars([call, message("api", "db", "ask"), message("user", "db", "x")])
        self.assertEqual(spans, [(lines[0], lines[1])])
        # A bar on another one is beside it, and the first return ends it.
        spans, lines, xs = bars([call, call, reply, reply])
        self.assertEqual(spans, [(lines[0], lines[3]), (lines[1], lines[2])])
        self.assertEqual(xs[1] - xs[0], 4)
        # Both outcomes of an alternative end the same bar, and an option may not happen.
        region = {"guard": "g", "messages": [reply]}
        fragment = {"operator": "alt", "after_message": 1, "regions": [region, region]}
        spans, lines, _ = bars([call], [fragment])
        self.assertEqual(spans, [(lines[0], lines[2])])
        fragment = {"operator": "opt", "after_message": 1, "regions": [region]}
        spans, lines, _ = bars([call, reply], [fragment])
        self.assertEqual(spans, [(lines[0], lines[2])])

    def test_frame_is_around_its_messages(self):
        root = drawing(sequence())
        for frame, count in zip(of_class(root, "q-frame"), (2, 1, 1), strict=True):
            left, top, width, height = (
                float(frame.get(key)) for key in ("x", "y", "width", "height")
            )
            inside = [
                line
                for line in of_class(root, "d-line")
                if all(left < x < left + width and top < y < top + height for x, y in corners(line))
            ]
            self.assertEqual(len(inside), count)

    def test_escapes(self):
        evil = [message("a", "b", EVIL), message("b", "b", EVIL, activate=True)]
        panel = sequence(
            actors=[{"id": name, "label": EVIL, "subtitle": EVIL, "area": EVIL} for name in "ab"],
            messages=evil,
            fragments=[{"operator": "opt", "regions": [{"guard": EVIL, "messages": evil}]}],
            note=EVIL,
        )
        parsed = self.check_panel(panel, strict=False)
        self.assertIn(EVIL, parsed.text)

    def test_any_sequence(self):
        """Labels never cover each other or leave the drawing, whatever is sent."""
        numbers = random.Random(7)
        for case in range(60):
            names = [f"a{n}" for n in range(numbers.randint(1, 5))]

            def some(names=names):
                return [
                    message(
                        numbers.choice(names),
                        numbers.choice(names),
                        "word " * numbers.randint(1, 14),
                        numbers.choice(("sync", "return", "async", "headline")),
                        numbers.random() < 0.4,
                    )
                    for _ in range(numbers.randint(1, 5))
                ]

            messages = some()
            fragments = []
            for operator in numbers.sample(("alt", "opt", "loop"), numbers.randint(0, 3)):
                regions = [
                    {"guard": "word " * numbers.randint(1, 12), "messages": some()}
                    for _ in range(2 if operator == "alt" else 1)
                ]
                after = numbers.randint(0, len(messages))
                fragments.append({"operator": operator, "regions": regions, "after_message": after})
            with self.subTest(case=case):
                panel = sequence(
                    actors=[{"id": name, "label": name} for name in names],
                    messages=messages,
                    fragments=fragments,
                )
                self.assertEqual(check_layout(panel).issues, ())


if __name__ == "__main__":
    unittest.main()
