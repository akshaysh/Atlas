"""The panels of the state machine, the service blueprint and the layers of a blueprint."""

import copy
import random
import re
import unittest
from itertools import combinations
from xml.etree import ElementTree

from atlas import folio
from atlas.output import layers_view, service_blueprint_view, state_view
from atlas.output.design import BUILTIN_PRESETS
from atlas.output.drawing import read_diagrams
from atlas.output.export import resolve_svg_standalone
from atlas.output.layout_check import check_layout
from atlas.output.style_lint import lint_artifact
from tests.helpers import Page

EVIL = "<script>alert('x')</script>\"&"


def move(source, target, event="", guard="", action="", focal=False):
    return {
        "source": source,
        "target": target,
        "event": event,
        "guard": guard,
        "action": action,
        "focal": focal,
    }


STATE = {
    "states": [
        {"id": "new", "label": "New", "kind": "initial", "area": "core"},
        {"id": "paid", "label": "Paid", "subtitle": "Money is held", "kind": "focal"},
        {"id": "sent", "label": "Shipped"},
        {"id": "off", "label": "Cancelled", "kind": "terminal"},
    ],
    "transitions": [
        move("new", "paid", "pay", "card is valid", "hold", focal=True),
        move("new", "new", "edit", action="save"),
        move("paid", "sent", "pack"),
        move("paid", "off", "refund", "not packed"),
        move("new", "off", guard="7 days old"),
        move("sent", "paid", "returned"),
        move("paid", "paid", "retry", "failed"),
        move("paid", "paid", "poll"),
    ],
    "initial": "new",
    "terminals": ["sent", "off"],
    "global_note": "An operator can cancel from any state.",
    "note": "Refunds are left out.",
}
LAYERS = ("evidence", "customer", "frontstage", "backstage", "support")
SERVICE = {
    "stages": [
        {"id": "find", "label": "Find"},
        {"id": "buy", "label": "Buy a ticket"},
        {"id": "ride", "label": "Ride"},
    ],
    "cells": [
        {
            "stage": stage,
            "layer": layer,
            "name": f"{layer} of {stage}",
            "detail": "GET /tickets" if stage == "buy" else "",
            "focal": (stage, layer) == ("buy", "backstage"),
        }
        for stage in ("ride", "find", "buy")
        for layer in LAYERS
        if (stage, layer) != ("find", "support")
    ],
    "note": "Refunds are left out.",
}
STACK = {
    "layers": [
        {"id": "ui", "tag": "L3", "name": "Interface", "sublabel": "What people see"},
        {"id": "core", "tag": "L2", "name": "Rules", "sublabel": "No I/O", "focal": True},
        {"id": "db", "tag": "L1", "name": "Storage", "area": "db"},
    ],
    "direction": "up",
    "direction_label": "depends on",
    "note": "Tools are left out.",
}
VIEWS = {
    "state_machine": (
        STATE,
        state_view.build_state_machine_diagram,
        state_view.render_state_machine_panel,
    ),
    "service_blueprint": (
        SERVICE,
        service_blueprint_view.build_service_blueprint_diagram,
        service_blueprint_view.render_service_blueprint_panel,
    ),
    "layers": (
        STACK,
        layers_view.build_layer_stack_diagram,
        layers_view.render_layer_stack_panel,
    ),
}


def panel_of(key, *, in_report=False, **changes):
    spec, build, render = VIEWS[key]
    return render(build({key: {**copy.deepcopy(spec), **changes}}), in_report=in_report)


def drawing(panel):
    """The <svg> of a panel, parsed."""
    return ElementTree.fromstring(re.search(r"<svg.*?</svg>", panel, re.DOTALL)[0])


def of_class(root, name):
    return [item for item in root.iter() if name in item.get("class", "").split()]


def having(root, key, value=None):
    return [item for item in root.iter() if key in item.keys() and value in (None, item.get(key))]


def rect(item):
    """Left, top, right and bottom of the first <rect> in ``item``."""
    x, y, width, height = (
        float(item.find(".//rect").get(key)) for key in ("x", "y", "width", "height")
    )
    return x, y, x + width, y + height


def coordinates(path):
    return [float(number) for number in re.findall(r"-?[\d.]+", path.get("d"))]


class PanelCase(unittest.TestCase):
    def check_panel(self, panel, *, strict=True):
        """Check the panel itself, and as a file in each profile and theme."""
        parsed = Page(panel)
        self.assertEqual(parsed.open, [])
        self.assertEqual(panel.count('class="legend-bar"'), 1)
        self.assertNotRegex(panel, r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsl")
        self.assertNotRegex(panel, r"(?i)shadow|filter|https?:|url\(|@import|<script|writing-mode")
        artifacts = [(panel, profile) for profile in BUILTIN_PRESETS.values()]
        for profile in BUILTIN_PRESETS.values():
            for theme in ("light", "dark"):
                svg = resolve_svg_standalone(panel, profile, theme=theme)
                self.assertNotIn("var(", svg)
                artifacts.append((svg, profile))
        for artifact, profile in artifacts:
            self.assertEqual(lint_artifact(artifact, profile), [])
            report = check_layout(artifact)
            self.assertTrue(report.valid, report.issues)
            if strict:
                self.assertEqual(report.issues, ())
        return parsed


class SharedTests(PanelCase):
    def test_optional(self):
        for key, (_, build, _) in VIEWS.items():
            with self.subTest(key):
                self.assertIsNone(build(None))
                self.assertIsNone(build({"nodes": []}))
                with self.assertRaises(ValueError):
                    build({key: None})

    def test_in_folio(self):
        for _, build, render in VIEWS.values():
            for function in (build, render):
                self.assertIs(getattr(folio, function.__name__), function)
                self.assertNotIn(function.__name__, folio.__all__)

    def test_note_is_optional(self):
        for key, (spec, _, _) in VIEWS.items():
            self.assertIn(spec["note"], Page(panel_of(key)).text)
            self.assertNotIn('<p class="f-note">', panel_of(key, note=""))

    def test_in_report(self):
        for key in ("state_machine", "layers"):
            spec = VIEWS[key][0]
            self.assertNotIn("data-node", panel_of(key))
            nodes = having(drawing(panel_of(key, in_report=True)), "data-node")
            names = {int(node.get("data-node")): node.find("title").text for node in nodes}
            items = spec["states" if key == "state_machine" else "layers"]
            self.assertEqual(len(names), len(items))
            for number, item in enumerate(items):
                self.assertIn(item.get("label") or item["name"], names[number])
        root = drawing(panel_of("state_machine", in_report=True))
        ends = [item for item in having(root, "data-from") if item.get("class")]
        self.assertEqual(len(ends), len(STATE["transitions"]))


class StateMachineTests(PanelCase):
    def test_panel(self):
        for direction in ("lr", "td"):
            with self.subTest(direction):
                panel = panel_of("state_machine", direction=direction)
                parsed = self.check_panel(panel)
                self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["core"])
                root = drawing(panel)
                self.assertEqual({box.get("rx") for box in of_class(root, "d-box")}, {"8"})
                self.assertEqual(len(of_class(root, "d-focal")), 1)
                self.assertEqual(len(of_class(root, "m-focal")), 1)
                shown = {text.text for text in of_class(root, "d-mono")}
                self.assertLessEqual(
                    {"pay [card is valid] / hold", "edit / save", "[7 days old]", "pack"}, shown
                )
                [note] = of_class(root, "m-global-note")
                self.assertIn(STATE["global_note"], [text.text for text in note])

    def test_labels(self):
        for parts, label in (
            (("e", "g", "a"), "e [g] / a"),
            (("e", "", "a"), "e / a"),
            (("", "g", ""), "[g]"),
            (("", "", "a"), "/ a"),
            (("", "", ""), ""),
        ):
            panel = panel_of("state_machine", transitions=[move("new", "paid", *parts)])
            pills = [pill.get("class") for pill in of_class(drawing(panel), "d-pill")]
            self.assertEqual(len(pills), bool(label))
            self.assertIn(f">{label}</text>" if label else "From New to Paid<", panel)

    def test_dots(self):
        for direction, axis in (("lr", 0), ("td", 1)):
            root = drawing(panel_of("state_machine", direction=direction))
            boxes = {box.find("title").text: rect(box) for box in root.iter("g") if box.get("class")
                     in ("d-plain", "d-focal")}  # fmt: skip
            [start] = of_class(root, "m-start-dot")
            self.assertEqual(start.get("r"), "6")
            self.assertLess(float(start.get(("cx", "cy")[axis])), boxes["New"][axis])
            rings, cores = of_class(root, "m-end-dot"), of_class(root, "m-core-dot")
            self.assertEqual([ring.get("r") for ring in rings], ["8", "8"])
            self.assertEqual([core.get("r") for core in cores], ["5", "5"])
            for name, ring in zip(("Shipped", "Cancelled"), rings, strict=True):
                self.assertGreater(float(ring.get(("cx", "cy")[axis])), boxes[name][axis + 2])
            # The arrow of the start ends at the state, and that of an end begins there.
            [head] = of_class(of_class(root, "m-start")[0], "d-head")
            self.assertAlmostEqual(coordinates(head)[axis], boxes["New"][axis], delta=0.2)
            line = of_class(of_class(root, "m-end")[0], "d-line")[0]
            self.assertAlmostEqual(coordinates(line)[axis], boxes["Shipped"][axis + 2], delta=0.2)

    def test_dots_follow_the_kinds_or_are_left_out(self):
        root = drawing(panel_of("state_machine", initial="", terminals=[]))
        self.assertEqual(len(of_class(root, "m-start-dot")), 1)
        self.assertEqual(len(of_class(root, "m-end-dot")), 1)
        states = [{"id": "a", "label": "A"}]
        panel = panel_of("state_machine", states=states, transitions=[], initial="", terminals=[])
        self.check_panel(panel)
        self.assertNotIn("<circle", panel)

    def test_loops_are_above_their_state(self):
        for direction in ("lr", "td"):
            root = drawing(panel_of("state_machine", direction=direction))
            tops = {box.find("title").text: rect(box) for box in root.iter("g") if box.get("class")
                    in ("d-plain", "d-focal")}  # fmt: skip
            loops = [line for line in of_class(root, "d-line") if "C" in line.get("d")]
            self.assertEqual(len(loops), 3)
            for line, name in zip(
                loops, ("New", "Paid: Money is held", "Paid: Money is held"), strict=True
            ):
                left, top, right, _ = tops[name]
                numbers = coordinates(line)
                self.assertAlmostEqual(numbers[1], top, delta=0.2)
                self.assertLess(max(numbers[3::2]), top)
                self.assertTrue(all(left <= x <= right for x in numbers[::2]))

    def test_escapes(self):
        states = [{"id": n, "label": EVIL, "subtitle": EVIL, "area": EVIL} for n in "ab"]
        for direction in ("lr", "td"):
            panel = panel_of(
                "state_machine",
                states=states,
                transitions=[move("a", "b", *[EVIL] * 3), move("b", "b", *[EVIL] * 3)],
                initial="a",
                terminals=["b"],
                direction=direction,
                global_note=EVIL,
                note=EVIL,
            )
            parsed = self.check_panel(panel, strict=False)
            self.assertIn(EVIL, parsed.text)
            self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})

    def test_any_machine(self):
        """No arrow passes through a state, and no label or dot is on another."""
        numbers = random.Random(7)
        for case in range(60):
            names = [f"s{n}" for n in range(numbers.randint(1, 10))]
            transitions = [
                move(
                    numbers.choice(names),
                    numbers.choice(names),
                    "x" * numbers.randint(0, 12),
                    "y " * numbers.randint(0, 12),
                )
                for _ in range(numbers.randint(0, 2 * len(names)))
            ]
            for direction in ("lr", "td"):
                with self.subTest(case=case, direction=direction):
                    panel = panel_of(
                        "state_machine",
                        states=[{"id": name, "label": name} for name in names],
                        transitions=transitions,
                        initial=numbers.choice(names),
                        terminals=numbers.sample(names, numbers.randint(0, len(names))),
                        direction=direction,
                    )
                    found = {issue.rule for issue in check_layout(panel).issues}
                    self.assertLessEqual(found, {"small-text", "many-crossings"})
                    [diagram] = read_diagrams(panel, "<memory>")
                    dots = [s for s in diagram.of("badge") if s.outline == "ellipse"]
                    others = diagram.of("node", "pill")
                    for dot in dots:
                        for other in others:
                            self.assertLess(min(dot.box.overlap(other.box)), 0)


class ServiceBlueprintTests(PanelCase):
    def test_panel(self):
        panel = panel_of("service_blueprint")
        self.check_panel(panel)
        root = drawing(panel)
        self.assertEqual([g.get("data-layer") for g in having(root, "data-layer")], list(LAYERS))
        headers = [g for g in having(root, "data-stage") if g.get("data-name") is None]
        self.assertEqual([g.get("data-stage") for g in headers], ["find", "buy", "ride"])
        [focal] = having(root, "data-focal", "true")
        self.assertEqual(focal.get("data-name"), "backstage of buy")
        self.assertEqual(focal.get("class"), "d-focal")
        self.assertIn("GET /tickets", [text.text for text in of_class(focal, "d-mono")])
        legend = panel.partition('class="legend-bar"')[2]
        for key in ("Visibility line", "Backstage layer", "Focal cell"):
            self.assertIn(key, legend)
        self.assertEqual(legend.count("<span>"), 3)

    def test_columns(self):
        root = drawing(panel_of("service_blueprint"))
        lefts, widths = {}, set()
        for cell in having(root, "data-name"):
            left, _, right, _ = rect(cell)
            lefts.setdefault(cell.get("data-stage"), set()).add(left)
            widths.add(right - left)
        self.assertEqual(len(widths), 1)
        self.assertEqual({len(places) for places in lefts.values()}, {1})
        places = [min(lefts[stage]) for stage in ("find", "buy", "ride")]
        self.assertEqual(places[1] - places[0], places[2] - places[1])
        self.assertGreater(places[1], places[0])

    def test_lines_between_layers(self):
        panel = panel_of("service_blueprint")
        root = drawing(panel)
        rows = {}
        for group in having(root, "data-layer"):
            boxes = [rect(cell) for cell in having(group, "data-name")]
            rows[group.get("data-layer")] = boxes[0][1], boxes[0][3]
        for role, width, above, below in (
            ("interaction", "1", "customer", "frontstage"),
            ("visibility", "2", "frontstage", "backstage"),
            ("internal-interaction", "1", "backstage", "support"),
        ):
            [line] = having(root, "data-role", role)
            self.assertEqual(line.get("stroke-width"), width)
            y = coordinates(line)[1]
            self.assertTrue(rows[above][1] < y < rows[below][0])
        behind = {cell.get("data-name").split()[0] for cell in of_class(root, "b-behind")}
        self.assertEqual(behind, {"backstage", "support"})

    def test_required_layers_only(self):
        cells = [{"stage": "a", "layer": layer, "name": layer} for layer in LAYERS[1:4]]
        stages = [{"id": "a", "label": "A"}]
        panel = panel_of("service_blueprint", stages=stages, cells=cells)
        self.check_panel(panel)
        root = drawing(panel)
        roles = [line.get("data-role") for line in having(root, "data-role")]
        self.assertEqual(roles, ["interaction", "visibility"])
        self.assertEqual(having(root, "data-focal"), [])

    def test_escapes(self):
        cells = [
            {"stage": EVIL, "layer": layer, "name": EVIL * 4, "detail": EVIL} for layer in LAYERS
        ]
        stages = [{"id": EVIL, "label": EVIL}]
        panel = panel_of("service_blueprint", stages=stages, cells=cells, note=EVIL)
        parsed = self.check_panel(panel, strict=False)
        self.assertIn(EVIL, parsed.text)
        self.assertEqual({a["data-stage"] for a in parsed.having("data-stage")}, {EVIL})
        self.assertEqual({a["data-name"] for a in parsed.having("data-name")}, {EVIL * 4})


class LayerStackTests(PanelCase):
    def test_panel(self):
        panel = panel_of("layers")
        parsed = self.check_panel(panel)
        self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["db"])
        root = drawing(panel)
        bands = [*of_class(root, "l-band"), *of_class(root, "d-focal")]
        self.assertEqual(len(bands), 3)
        self.assertEqual(len(of_class(root, "d-focal")), 1)
        boxes = sorted(rect(band) for band in bands)
        self.assertEqual(len({(left, right) for left, _, right, _ in boxes}), 1)
        for first, second in combinations(boxes, 2):
            self.assertLess(first[3], second[1])
        self.assertRegex(panel, r"\.l-grid \{[^}]*stroke-width: 1;")
        texts = {text.text: text for text in root.iter("text")}
        tag, name, sublabel = (texts[text] for text in ("L3", "Interface", "What people see"))
        self.assertLess(float(tag.get("x")), float(name.get("x")))
        self.assertLess(float(name.get("x")), float(sublabel.get("x")))
        self.assertEqual(sublabel.get("text-anchor"), "end")

    def test_direction(self):
        for direction in ("up", "down"):
            panel = panel_of("layers", direction=direction)
            self.check_panel(panel)
            root = drawing(panel)
            [group] = having(root, "data-direction", direction)
            x, start, _, end = coordinates(of_class(group, "d-line")[0])
            self.assertEqual(start > end, direction == "up")
            self.assertLess(x, rect(of_class(root, "l-band")[0])[0])
            self.assertIn("DEPENDS ON", [text.text for text in group.iter("text")])
        panel = panel_of("layers", direction="", direction_label="")
        self.check_panel(panel)
        self.assertNotIn("data-direction", panel)
        self.assertNotIn("d-line", panel.partition("</style>")[2])

    def test_escapes(self):
        layers = [
            {"id": n, "tag": EVIL, "name": EVIL * 5, "sublabel": EVIL * 5, "area": EVIL}
            for n in "ab"
        ]
        panel = panel_of("layers", layers=layers, direction_label=EVIL, note=EVIL)
        parsed = self.check_panel(panel, strict=False)
        self.assertIn(EVIL, parsed.text)
        self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})


if __name__ == "__main__":
    unittest.main()
