import html
import json
import os
import random
import re
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest import mock

from atlas.analysis.models import Dependency, Flow, Module, RepoGraph
from atlas.analysis.system_map import build_map
from atlas.analysis.views import MainRouteView, RouteStep, build_atlas_views
from atlas.blueprint.spec import (
    ARCH_EDGE_KINDS,
    ARCH_FILENAME,
    ARCH_NODE_KINDS,
    FLOW_EDGE_KINDS,
    FLOW_NODE_KINDS,
    ArchEdge,
    ArchitectureDiagram,
    ArchNode,
    ArchZone,
    FlowchartDiagram,
    FlowEdge,
    FlowNode,
    load_arch_spec,
)
from atlas.common.text import text_width
from atlas.output import arch_view, flow_view
from atlas.output.arch_view import build_architecture_diagram, render_architecture_panel
from atlas.output.design import BUILTIN_PRESETS, BrandMeta, load_profile
from atlas.output.flow_view import build_flowchart, render_flowchart_panel
from atlas.output.layout_check import check_layout
from atlas.output.style_lint import lint_artifact
from tests.helpers import Page, TempDirCase, make_reparse_point

EVIL = "<script>alert('x')</script>\"&"
VARIABLES = {
    f"--{name}"
    for name in (
        "paper paper-alt surface ink muted soft rule rule-solid accent focus focus-edge structure "
        "change change-fill danger danger-tint font-display font-body font-mono"
    ).split()
}


def graph_of(files, imports=(), flows=()):
    """A graph of the package "pkg", with ``files`` as path: (layer, external imports)."""

    def name(path):
        return "pkg." + path.removesuffix(".py").replace("/", ".")

    return RepoGraph(
        "C:/work/pkg",
        modules=(
            Module("pkg", "src/pkg/__init__.py", "pkg", "other"),
            *(
                Module(name(path), f"src/pkg/{path}", "pkg", layer, tuple(external), 10)
                for path, (layer, external) in files.items()
            ),
        ),
        dependencies=tuple(Dependency(name(a), name(b)) for a, b in imports),
        flows=tuple(
            Flow(kind, f"flow {i}", name(path), f"{name(path)}:main")
            for i, (kind, path) in enumerate(flows)
        ),
    )


def demo_graph():
    parts = ("alpha", "beta", "gamma", "delta", "eps", "zeta")
    files = {
        "cli.py": ("entrypoint", ["argparse", "click"]),
        "core/run.py": ("service", ["json", "requests"]),
        "db/disk.py": ("storage", ["sqlite3", "redis"]),
        **{f"{part}/x.py": ("other", ["requests"]) for part in parts},
    }
    imports = [
        ("cli.py", "core/run.py"),
        ("cli.py", "alpha/x.py"),
        *(("core/run.py", f"{part}/x.py") for part in parts),
        ("beta/x.py", "db/disk.py"),
        ("core/run.py", "db/disk.py"),
    ]
    return graph_of(files, imports, [("cli_entrypoint", "cli.py")])


BLUEPRINT = {
    "zones": [{"id": "app", "label": "App tier"}, {"id": "data", "label": "Data"}],
    "nodes": [
        {"id": "user", "title": "Browser", "kind": "external", "badge": "USER", "area": "no"},
        {"id": "api", "title": "Gateway", "badge": "API", "step": 1, "area": "core"},
        {"id": "core", "title": "Core", "kind": "focal", "zone": "app", "step": "02"},
        {"id": "job", "title": "Worker", "zone": "app", "subtitle": "Runs later"},
        {"id": "db", "title": "Postgres", "kind": "store", "zone": "data"},
    ],
    "edges": [
        {"source": "user", "target": "api", "label": "HTTPS"},
        {"source": "api", "target": "core", "label": "calls"},
        {"source": "core", "target": "job", "label": "enqueues", "kind": "async"},
        {"source": "core", "target": "db"},
        {"source": "job", "target": "core", "label": "reports"},
    ],
    "flow": {
        "note": "From the blueprint.",
        "nodes": [
            {"id": "a", "label": "Request", "kind": "start"},
            {"id": "b", "label": "Valid?", "kind": "decision", "area": "core"},
            {"id": "c", "label": "Work"},
            {"id": "d", "label": "Reply", "kind": "end"},
            {"id": "e", "label": "Refuse", "kind": "stop"},
        ],
        "edges": [
            {"source": "a", "target": "b", "kind": "happy"},
            {"source": "b", "target": "c", "label": "YES", "kind": "happy"},
            {"source": "b", "target": "e", "label": "NO", "kind": "stop"},
            {"source": "c", "target": "b", "label": "again", "kind": "loop"},
            {"source": "c", "target": "d", "kind": "happy"},
        ],
    },
}

ROUTE = MainRouteView(
    "story",
    (),
    "",
    (
        RouteStep("Check", "Is it valid?", "Refused"),
        RouteStep("Build"),
        RouteStep("Write", loop_to="Check"),
        RouteStep("Done"),
    ),
    "Told by a story.",
)


def blueprint(**changes):
    return {**json.loads(json.dumps(BLUEPRINT)), **changes}


class KindsTest(unittest.TestCase):
    def test_every_kind_has_a_style(self):
        for kinds, styles in (
            (ARCH_NODE_KINDS, arch_view._NODE_STYLES),
            (ARCH_EDGE_KINDS, arch_view._EDGE_STYLES),
            (FLOW_NODE_KINDS, flow_view._NODE_STYLES),
            (FLOW_EDGE_KINDS, flow_view._EDGE_STYLES),
        ):
            self.assertEqual(kinds, tuple(styles))


class PanelTestCase(unittest.TestCase):
    def check_panel(self, panel):
        """What holds for every panel, whatever it shows."""
        self.assertTrue(panel.startswith('<div class="canvas-card">'))
        parsed = Page(panel)
        self.assertEqual(parsed.open, [])
        diagrams = [a for tag, a in parsed.tags if a.get("class") == "diagram-svg"]
        self.assertEqual(len(diagrams), 1)
        self.assertRegex(diagrams[0]["viewbox"], r"^-?[\d.]+ 0 [\d.]+ [\d.]+$")
        self.assertEqual(panel.count('class="legend-bar"'), 1)
        self.assertNotRegex(panel, r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsl")
        self.assertNotRegex(panel, r"(?i)shadow|filter|https?:|url\(|@import|<script")
        self.assertLessEqual(set(re.findall(r"var\((--[\w-]+)\)", panel)), VARIABLES)
        for profile in BUILTIN_PRESETS.values():
            self.assertEqual(lint_artifact(panel, profile), [])
        return parsed


class BrandSubtitleTests(unittest.TestCase):
    def test_optional_and_in_the_export(self):
        self.assertEqual(BrandMeta("a", "b").subtitle, "")
        for profile in BUILTIN_PRESETS.values():
            self.assertEqual(profile.brand.subtitle, "")
        profile = replace(load_profile("parchment"), brand=BrandMeta("a", "b", "c"))
        self.assertEqual(profile.to_dict()["brand"], {"label": "a", "footer": "b", "subtitle": "c"})

    def test_profile_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "p.json")
            path.write_text('{"brand": {"subtitle": "Field notes"}}', encoding="utf-8")
            brand = load_profile(path).brand
            self.assertEqual(
                (brand.label, brand.subtitle), (load_profile().brand.label, "Field notes")
            )

    def test_refuses_unsafe_text(self):
        for value in ("</style>", "a;b", "{", "}", "\\", "/*", "a\nb", None, 1):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "subtitle"):
                BrandMeta("a", "b", value)


class LoadTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.path = self.root / ARCH_FILENAME

    def test_missing_and_valid(self):
        self.assertEqual(ARCH_FILENAME, ".atlas-arch.json")
        self.assertIsNone(load_arch_spec(self.root))
        self.path.write_text(json.dumps(BLUEPRINT), encoding="utf-8")
        self.assertEqual(load_arch_spec(self.root), BLUEPRINT)

    def test_refuses_malformed_files(self):
        for text in (
            "",
            "{",
            "[]",
            "1",
            '{"nodes": {}}',
            '{"edges": 1}',
            '{"zones": "a"}',
            '{"flow": []}',
            '{"flow": {"nodes": 1}}',
            "[" * 100_000,
            '{"nodes": [1]}',
            '{"nodes": []}',
            '{"nodes": [{"id": "a"}]}',
            '{"edges": [1]}',
            '{"zones": [{"id": "a", "label": "A"}]}',
            '{"nodes": [{"id": "a", "title": "A"}], "edges": [{"source": "a"}]}',
            '{"flow": {"nodes": [1]}}',
            '{"flow": {"edges": []}}',
            '{"flow": {"nodes": [{"id": "a", "label": "A", "kind": "oval"}]}}',
        ):
            with self.subTest(text[:20]):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_arch_spec(self.root)
        self.path.write_bytes(b'{"a": "\xff"}')
        with self.assertRaises(ValueError):
            load_arch_spec(self.root)

    def test_a_flow_alone_is_valid(self):
        for spec in ({}, {"flow": {}}, {"flow": BLUEPRINT["flow"]}):
            with self.subTest(spec):
                self.path.write_text(json.dumps(spec), encoding="utf-8")
                self.assertEqual(load_arch_spec(self.root), spec)

    @unittest.skipUnless(os.name == "nt", "only Windows has reparse points")
    def test_refuses_reparse_points_that_are_no_links(self):
        for tag in (0x8000001B, 0x9000001A):  # an app alias and a cloud file
            with self.subTest(hex(tag)):
                self.path.write_text("{}", encoding="utf-8")
                make_reparse_point(self.path, tag)
                with self.assertRaisesRegex(ValueError, "reparse point"):
                    load_arch_spec(self.root)
                self.path.unlink()

    def test_size_limit(self):
        self.path.write_text("{}".ljust(256 * 1024), encoding="utf-8")
        self.assertEqual(load_arch_spec(self.root), {})
        self.path.write_text("{}".ljust(256 * 1024 + 1), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "larger"):
            load_arch_spec(self.root)

    def test_refuses_links_and_folders(self):
        target = self.root / "target.json"
        target.write_text("{}", encoding="utf-8")
        os.link(target, self.path)
        with self.assertRaisesRegex(ValueError, "link"):
            load_arch_spec(self.root)
        self.path.unlink()
        try:
            self.path.symlink_to(target)
        except OSError:  # Windows without the privilege: a junction needs none
            if os.name != "nt":
                raise
            import _winapi

            _winapi.CreateJunction(str(self.root), str(self.path))
        with self.assertRaisesRegex(ValueError, "link"):
            load_arch_spec(self.root)
        os.unlink(self.path)
        self.path.mkdir()
        with self.assertRaises(ValueError):
            load_arch_spec(self.root)


class ArchitectureTests(PanelTestCase):
    def setUp(self):
        self.graph = demo_graph()
        self.map = build_map(self.graph)

    def build(self, spec=None):
        return build_architecture_diagram(self.graph, self.map, arch_spec=spec)

    def test_automatic_columns(self):
        diagram = self.build()
        self.assertEqual(diagram.source, "automatic")
        by_id = {node.id: node for node in diagram.nodes}
        self.assertEqual(by_id["area:Entry points"].column, 0)
        self.assertEqual((by_id["area:core"].column, by_id["area:core"].kind), (1, "focal"))
        self.assertEqual((by_id["area:db"].column, by_id["area:db"].kind), (3, "store"))
        subsystems = [node for node in diagram.nodes if node.zone == "subsystems"]
        self.assertEqual(
            [node.title for node in subsystems], ["alpha", "beta", "delta", "3 more areas"]
        )
        self.assertEqual(subsystems[-1].area, "")
        self.assertEqual({node.column for node in subsystems}, {2})
        self.assertEqual(
            [zone.id for zone in diagram.zones], ["subsystems", "foundations", "external"]
        )

    def test_every_automatic_edge_is_in_the_graph(self):
        labels = {(edge.source, edge.target): edge.label for edge in self.build().edges}
        self.assertEqual(labels["area:Entry points", "area:core"], "1 import")
        self.assertEqual(labels["area:core", "more:subsystems"], "3 imports")
        self.assertEqual(labels["area:beta", "area:db"], "1 import")
        self.assertNotIn(("area:core", "area:db"), labels)
        self.assertEqual(len({target for _, target in labels}), len(labels))

    def test_third_party_packages_without_the_standard_library(self):
        packages = [n for n in self.build().nodes if n.zone == "external"]
        self.assertEqual(
            [(n.title, n.subtitle) for n in packages],
            [("requests", "Imported by 7 files"), ("2 more packages", "Imported by 2 files")],
        )

    def test_actor_where_no_area_is_the_entry(self):
        graph = graph_of({"web.py": ("controller", [])}, flows=[("http_route", "web.py")] * 2)
        diagram = build_architecture_diagram(graph, build_map(graph))
        self.assertEqual([node.title for node in diagram.nodes], ["HTTP clients", "web.py"])
        self.assertEqual(diagram.edges, (ArchEdge("actor:http_route", "area:web.py", "2 routes"),))

    def test_other_graphs(self):
        empty = RepoGraph("x")
        self.assertIn(
            "No Python files",
            render_architecture_panel(build_architecture_diagram(empty, build_map(empty))),
        )
        # A map that does not belong to the graph still shows what it says itself.
        self.assertEqual(
            [
                n.title
                for n in build_architecture_diagram(empty, self.map).nodes
                if n.kind == "focal"
            ],
            ["core"],
        )
        storage = graph_of({"a.py": ("storage", []), "b.py": ("storage", [])})
        self.check_panel(
            render_architecture_panel(build_architecture_diagram(storage, build_map(storage)))
        )

    def test_focus_of_the_story_is_the_core(self):
        focused = replace(self.map, focus="beta")
        diagram = build_architecture_diagram(self.graph, focused)
        self.assertEqual([n.title for n in diagram.nodes if n.kind == "focal"], ["beta"])

    def test_blueprint(self):
        diagram = self.build(BLUEPRINT)
        self.assertEqual(diagram.source, "blueprint")
        self.assertEqual(
            diagram.nodes[1], ArchNode("api", "Gateway", badge="API", step="1", area="core")
        )
        self.assertEqual(diagram.edges[2], ArchEdge("core", "job", "enqueues", "async"))
        self.assertEqual(diagram.zones[0], ArchZone("app", "App tier"))
        with self.assertRaises(FrozenInstanceError):
            diagram.source = "x"
        # A blueprint of the flow alone leaves the architecture automatic.
        self.assertEqual(self.build({"flow": BLUEPRINT["flow"]}), self.build())

    def test_refuses_invalid_blueprints(self):
        node = {"id": "a", "title": "A"}
        for spec in (
            {"nodes": []},
            {"nodes": [1]},
            {"nodes": [{"id": "a"}]},
            {"nodes": [node, node]},
            {"nodes": [{**node, "title": "a\nb"}]},
            {"nodes": [{**node, "badge": 1}]},
            {"nodes": [{**node, "zone": "gone"}]},
            {"nodes": [{**node, "column": -1}]},
            {"nodes": [{**node, "column": True}]},
            {"nodes": [{**node, "colour": "red"}]},
            {"nodes": [{**node, "step": 1.5}]},
            {"nodes": [{"id": str(i), "title": "A"} for i in range(41)]},
            {"nodes": [node], "edges": [{"source": "a", "target": "b"}]},
            {"nodes": [node], "edges": [{"source": "a", "target": "a"}]},
            {"nodes": [node], "edges": [{"source": [], "target": "a"}]},
            [],
        ):
            with self.subTest(spec), self.assertRaises(ValueError):
                self.build(spec)

    def test_panels(self):
        for spec in (None, BLUEPRINT):
            with self.subTest(automatic=spec is None):
                panel = render_architecture_panel(self.build(spec))
                self.assertEqual(panel, render_architecture_panel(self.build(spec)))
                parsed = self.check_panel(panel)
                _, _, width, height = map(
                    float, next(a["viewbox"] for a in parsed.having("viewbox")).split()
                )
                self.assertGreater(width, height)
                for name in ("a-zone", "a-badge", "d-pill", "d-head"):
                    self.assertIn(f'class="{name}"', panel)
                for attrs in parsed.having("data-area"):
                    self.assertEqual((attrs["tabindex"], attrs["role"]), ("0", "button"))
        # What is outside the repository leads to no area.
        self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["core"])
        self.assertIn(">HTTPS</text>", panel)
        self.assertIn(">02</text>", panel)

    def test_untrusted_text_is_escaped(self):
        nodes = tuple(
            ArchNode(f"{EVIL}{i}", EVIL, EVIL, EVIL, EVIL, EVIL, EVIL, EVIL) for i in range(2)
        )
        panel = render_architecture_panel(
            ArchitectureDiagram(
                nodes, (ArchEdge(nodes[0].id, nodes[1].id, EVIL, EVIL),), (ArchZone(EVIL, EVIL),)
            )
        )
        parsed = self.check_panel(panel)
        self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})

    def test_a_long_chain_is_no_tower(self):
        names = [str(i) for i in range(7)]
        edges = [{"source": a, "target": b} for a, b in zip(names, names[1:], strict=False)]
        diagram = self.build({"nodes": [{"id": n, "title": n} for n in names], "edges": edges})
        self.assertEqual(len(set(arch_view._columns(diagram).values())), 4)

    def test_lines_that_swap_rows_do_not_overlap(self):
        nodes = tuple(
            ArchNode(name, name, column=column)
            for name, column in (("a", 0), ("b", 0), ("c", 1), ("d", 1))
        )
        layout = arch_view._place(
            ArchitectureDiagram(nodes, (ArchEdge("a", "d"), ArchEdge("b", "c")), ())
        )
        lines = [
            [
                (r.source.x + 208, r.start),
                (r.lanes[1], r.start),
                (r.lanes[1], r.end),
                (r.target.x, r.end),
            ]
            for r in layout.routes
        ]
        check_lines(self, [], lines)

    def tangle(self, diagram):
        """Shared parts and crossings of the plain way around, and of what is drawn."""
        plain = arch_view._placed(diagram, arch_view._Ways(tuple(range(len(diagram.edges)))))
        drawn = arch_view._place(diagram)
        return plain, drawn, arch_view._tangle(plain)[:2], arch_view._tangle(drawn)[:2]

    def test_verdicts_to_the_box_above_turn_beside_the_column(self):
        nodes = tuple(
            ArchNode(name, name, column=column)
            for name, column in (("cli", 0), ("core", 1), ("gate", 1), ("db", 2))
        )
        verdicts = tuple(ArchEdge("gate", "core", label) for label in ("PASS", "FIX", "ASK", "NO"))
        edges = (ArchEdge("core", "gate"), *verdicts, ArchEdge("cli", "core"))
        diagram = ArchitectureDiagram(nodes, (*edges, ArchEdge("core", "db")), ())
        _, layout, before, after = self.tangle(diagram)
        self.assertGreater(before[1], 0)
        self.assertEqual(after, (0, 0))
        beside = [route for route in layout.routes if route.beside]
        self.assertEqual([route.label for route in beside], ["FIX", "ASK", "NO"])
        for route in beside:
            self.assertTrue(all(x <= route.source.x for x, _ in arch_view._way(route)))

    def test_fewer_crossings_and_the_boxes_stay(self):
        rng = random.Random(8)
        improved = above = 0
        for case in range(25):
            names = [f"n{i}" for i in range(9)]
            nodes = tuple(ArchNode(n, n, column=i // 3) for i, n in enumerate(names))
            edges = tuple(ArchEdge(*rng.sample(names, 2), f"e{i}") for i in range(14))
            diagram = ArchitectureDiagram(nodes, edges, ())
            plain, layout, before, after = self.tangle(diagram)
            with self.subTest(case):
                self.assertLessEqual(after, before)
                improved += after < before
                above += any(route.above for route in layout.routes)
                self.assertEqual(
                    [
                        [b.node.id for b in sorted(p.boxes, key=lambda b: (b.column, b.y))]
                        for p in (plain, layout)
                    ],
                    [names, names],
                )
                ways = [arch_view._way(route) for route in layout.routes]
                self.assertEqual(len(ways), len(edges))
                for x, y in (point for way in ways for point in way):
                    self.assertTrue(0 < x < layout.width and 0 < y < layout.height)
                panel = render_architecture_panel(diagram)
                self.check_panel(panel)
                self.assertEqual(panel, render_architecture_panel(diagram))
                rules = {issue.rule for issue in check_layout(panel).issues}
                self.assertLessEqual(rules, {"many-crossings", "small-text"})
        self.assertGreater(improved, 12)
        self.assertGreater(above, 5)

    def test_labels_of_sixteen_characters_are_whole(self):
        labels = ("DIFF + MCP READ", "SIXTEEN LETTERS!")
        for columns in ((0, 1), (1, 0), (0, 2), (2, 0), (0, 0)):
            for edges in (
                (ArchEdge("a", "b", labels[0]),),
                (ArchEdge("a", "b", labels[0]), ArchEdge("b", "a", labels[1])),
            ):
                nodes = tuple(
                    ArchNode(name, name, column=column)
                    for name, column in zip("abc", (*columns, 1), strict=False)
                )
                with self.subTest(columns=columns, edges=len(edges)):
                    panel = render_architecture_panel(ArchitectureDiagram(nodes, edges, ()))
                    self.check_panel(panel)
                    self.assertNotIn("…", panel)
                    pills = [
                        tuple(map(float, found))
                        for found in re.findall(
                            r'class="d-pill" x="([-\d.]+)" y="([-\d.]+)" width="(\d+)"', panel
                        )
                    ]
                    self.assertEqual(len(pills), len(edges))
                    for (x, y, width), (x2, y2, width2) in zip(pills, pills[1:], strict=False):
                        self.assertFalse(x < x2 + width2 and x2 < x + width and abs(y - y2) < 16)

    def test_a_line_back_arrives_on_the_right(self):
        nodes = tuple(
            ArchNode(name, name, column=column)
            for name, column in (("owner", 0), ("other", 0), ("core", 1), ("side", 1), ("end", 2))
        )
        edges = (
            ArchEdge("owner", "core", "asks"),
            ArchEdge("core", "owner", "answers"),
            ArchEdge("side", "owner", "tells"),
            ArchEdge("other", "side", "asks"),
            ArchEdge("core", "end", "ends"),
            ArchEdge("end", "owner", "reports"),
        )
        diagram = ArchitectureDiagram(nodes, edges, ())
        with mock.patch.object(arch_view, "draw_arrow", wraps=arch_view.draw_arrow) as arrow:
            self.check_panel(render_architecture_panel(diagram))
        lines = [call.args[0] for call in arrow.call_args_list][: len(edges)]
        layout = arch_view._place(diagram)
        check_lines(self, [(b.x, b.y, b.x + 208, b.y + b.height) for b in layout.boxes], lines)
        boxes = {box.node.id: box for box in layout.boxes}
        owner = boxes["owner"]
        for edge, points in zip(edges, lines, strict=False):
            self.assertGreaterEqual(min(x for x, _ in points), owner.x + 208)
            if edge.target == "owner":
                self.assertEqual(points[-1][0], owner.x + 208)
                self.assertEqual(points[0][0], boxes[edge.source].x)
                if edge.source != "end":  # between neighbours, it stays in the gap
                    self.assertLessEqual(max(x for x, _ in points), boxes["core"].x)
                    self.assertLess(
                        max(y for _, y in points), max(box.y + box.height for box in layout.boxes)
                    )

    def test_lines_stay_clear_of_boxes_and_each_other(self):
        for seed in range(60):
            rng = random.Random(seed)
            names = [str(i) for i in range(rng.randint(2, 9))]
            nodes = tuple(
                ArchNode(
                    n, n, zone=rng.choice(["", "x", "y"]), column=rng.choice([None, 0, 1, 2, 3])
                )
                for n in names
            )
            edges = tuple(ArchEdge(*rng.sample(names, 2), "label") for _ in range(9))
            with (
                self.subTest(seed),
                mock.patch.object(arch_view, "draw_arrow", wraps=arch_view.draw_arrow) as arrow,
            ):
                diagram = ArchitectureDiagram(nodes, edges, ())
                self.check_panel(render_architecture_panel(diagram))
                boxes = [
                    (b.x, b.y, b.x + 208, b.y + b.height) for b in arch_view._place(diagram).boxes
                ]
                lines = [call.args[0] for call in arrow.call_args_list][: len(edges)]
                check_lines(self, boxes, lines)


def check_lines(test, boxes, lines):
    """No line passes through a box, and no two lines share a part."""
    parts = []
    for index, points in enumerate(lines):
        for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
            test.assertTrue(x1 == x2 or y1 == y2)
            low_x, high_x, low_y, high_y = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
            for left, top, right, bottom in boxes:
                test.assertFalse(
                    low_x < right and high_x > left and low_y < bottom and high_y > top
                )
            for other, a, b, c, d in parts:
                if other == index:
                    continue
                same_row = low_y == high_y == c == d and min(high_x, b) > max(low_x, a)
                same_column = low_x == high_x == a == b and min(high_y, d) > max(low_y, c)
                test.assertFalse(same_row or same_column, (index, other))
            parts.append((index, low_x, high_x, low_y, high_y))


class FlowchartTests(PanelTestCase):
    def test_story_steps_with_branches(self):
        diagram = build_flowchart(ROUTE)
        self.assertEqual((diagram.source, diagram.note), ("story", "Told by a story."))
        self.assertEqual(
            [(n.label, n.kind, n.area) for n in diagram.nodes],
            [
                ("Check", "start", ""),
                ("Is it valid?", "decision", ""),
                ("Build", "step", ""),
                ("Write", "decision", ""),
                ("Done", "end", ""),
                ("Refused", "stop", ""),
            ],
        )
        self.assertEqual(
            [(e.source, e.target, e.label, e.kind) for e in diagram.edges],
            [
                ("step-1", "check-1", "", "happy"),
                ("check-1", "step-2", "Continue", "happy"),
                ("step-2", "step-3", "", "happy"),
                ("step-3", "step-4", "Continue", "happy"),
                ("check-1", "stop-1", "Stop", "stop"),
                ("step-3", "step-1", "Loop", "loop"),
            ],
        )

    def test_only_a_step_with_two_ways_on_is_a_decision(self):
        def kinds(*steps):
            diagram = build_flowchart(MainRouteView("story", (), "", steps, ""))
            return [(node.label, node.kind) for node in diagram.nodes]

        self.assertEqual(
            kinds(RouteStep("A", "Reads"), RouteStep("B", "Valid?", "Bad"), RouteStep("C")),
            [("A", "start"), ("B", "decision"), ("C", "end"), ("Bad", "stop")],
        )
        # The last step does not go on. A start without a detail decides under its label.
        self.assertEqual(
            kinds(RouteStep("A", "", "Bad"), RouteStep("B", "Ready?", "Worse")),
            [("A", "start"), ("A", "decision"), ("B", "end"), ("Bad", "stop"), ("Worse", "stop")],
        )
        self.assertEqual(
            kinds(RouteStep("A"), RouteStep("B", loop_to="Gone"), RouteStep("C")),
            [("A", "start"), ("B", "step"), ("C", "end")],
        )

    def test_a_first_step_without_a_detail_can_decide(self):
        onward = [("step-1", "check-1", "", "happy"), ("check-1", "step-2", "Continue", "happy")]
        stop = ("check-1", "stop-1", "Stop", "stop")
        loop = ("check-1", "step-1", "Loop", "loop")
        for step, branches in (
            (RouteStep("A", "", "Bad"), [stop]),
            (RouteStep("A", loop_to="A"), [loop]),
            (RouteStep("A", "", "Bad", "A"), [stop, loop]),
        ):
            with self.subTest(step):
                diagram = build_flowchart(
                    MainRouteView("story", (), "", (step, RouteStep("B")), "")
                )
                self.assertEqual(
                    [(n.label, n.kind) for n in diagram.nodes[:3]],
                    [("A", "start"), ("A", "decision"), ("B", "end")],
                )
                self.assertEqual(
                    [(e.source, e.target, e.label, e.kind) for e in diagram.edges],
                    onward + branches,
                )
                panel = render_flowchart_panel(diagram)
                self.check_panel(panel)
                self.assertIn("<polygon", panel[: panel.index('<div class="legend-bar">')])
                for label in ("Continue", *(branch[2] for branch in branches)):
                    self.assertIn(f">{label}</text>", panel)

    def test_a_step_that_repeats_has_a_loop(self):
        diagram = build_flowchart(
            MainRouteView(
                "story",
                (),
                "",
                (RouteStep("A"), RouteStep("B", loop_to="B"), RouteStep("C", loop_to="C")),
                "",
            )
        )
        loops = [edge for edge in diagram.edges if edge.kind == "loop"]
        self.assertEqual(
            loops,
            [
                FlowEdge("step-2", "step-2", "Loop", "loop"),
                FlowEdge("step-3", "step-3", "Loop", "loop"),
            ],
        )
        self.assertEqual(diagram.note, "")
        panel = render_flowchart_panel(diagram)
        self.check_panel(panel)
        self.assertEqual(panel.count(">Loop</text>"), 2)
        for route in flow_view._place(diagram)[3]:
            if route.edge in loops:
                # Out at the bottom of a side and back in at the top, around the label.
                self.assertEqual(len(route.points), 4)
                self.assertGreater(route.points[0][1] - route.points[-1][1], 40)

    def test_automatic_steps_are_areas(self):
        graph = demo_graph()
        route = build_atlas_views(graph, build_map(graph)).main_route
        diagram = build_flowchart(route)
        self.assertEqual(diagram.source, "automatic")
        self.assertEqual(
            [node.label for node in diagram.nodes], [step.label for step in route.steps]
        )
        self.assertEqual(
            [node.area for node in diagram.nodes], [step.label for step in route.steps]
        )

    def test_nothing_is_made_up(self):
        empty = build_flowchart(MainRouteView("automatic", (), "", (), "No entrypoint."))
        self.assertEqual((empty.nodes, empty.edges), ((), ()))
        panel = render_flowchart_panel(empty)
        self.check_panel(panel)
        self.assertIn("No entrypoint.", panel)
        lost = build_flowchart(
            MainRouteView("story", (), "", (RouteStep("A", loop_to="Gone"), RouteStep("B")), "")
        )
        self.assertEqual([edge.kind for edge in lost.edges], ["happy"])
        self.assertEqual(lost.note, "“A” can go back to “Gone”, which is not one of the steps.")
        told = {
            text for step in ROUTE.steps for text in (step.label, step.detail, step.stop_reason)
        }
        self.assertLessEqual({node.label for node in build_flowchart(ROUTE).nodes}, told)

    def test_blueprint(self):
        diagram = build_flowchart(ROUTE, arch_spec=BLUEPRINT)
        self.assertEqual((diagram.source, diagram.note), ("blueprint", "From the blueprint."))
        self.assertEqual(diagram.nodes[1], FlowNode("b", "Valid?", "", "decision", "core"))
        self.assertEqual(diagram.edges[2], FlowEdge("b", "e", "NO", "stop"))
        for spec in ({}, {"nodes": []}, {"flow": {}}):
            self.assertEqual(build_flowchart(ROUTE, arch_spec=spec), build_flowchart(ROUTE))

    def test_refuses_invalid_blueprints(self):
        node = {"id": "a", "label": "A"}
        for flow in (
            [],
            {"nodes": []},
            {"nodes": [{"id": "a"}]},
            {"nodes": [node, node]},
            {"nodes": [{**node, "kind": "oval"}]},
            {"nodes": [{**node, "kind": []}]},
            {"nodes": [node], "edges": [{"source": "a", "target": "b"}]},
            {
                "nodes": [node, {**node, "id": "b"}],
                "edges": [{"source": "a", "target": "b", "kind": "primary"}],
            },
        ):
            with self.subTest(flow), self.assertRaises(ValueError):
                build_flowchart(ROUTE, arch_spec=blueprint(flow=flow))

    def test_shapes_and_legend(self):
        panel = render_flowchart_panel(build_flowchart(ROUTE, arch_spec=BLUEPRINT))
        parsed = self.check_panel(panel)
        self.assertIn("Legend · Shape carries type", panel)
        drawing = Page(panel[panel.index("<svg") : panel.index('<p class="f-note">')])
        boxes = [(tag, a) for tag, a in drawing.tags if a.get("class") == "d-box"]
        self.assertEqual([tag for tag, _ in boxes], ["rect", "polygon", "rect", "rect", "rect"])
        ovals = [a for tag, a in boxes if "rx" in a]
        self.assertEqual(len(ovals), 3)
        for oval in ovals:
            self.assertEqual(float(oval["rx"]) * 2, float(oval["height"]))
        self.assertEqual(len(boxes[1][1]["points"].split()), 4)
        for label in ("YES", "NO", "again"):
            self.assertIn(f">{label}</text>", panel)
        self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["core"])
        automatic = render_flowchart_panel(build_flowchart(ROUTE))
        self.check_panel(automatic)
        drawing = Page(automatic[automatic.index("<svg") : automatic.index('<p class="f-note">')])
        self.assertEqual(
            [tag for tag, a in drawing.tags if a.get("class") == "d-box"],
            ["rect", "polygon", "rect", "polygon", "rect", "rect"],
        )
        for label in ("Continue", "Stop", "Loop"):
            self.assertIn(f">{label}</text>", automatic)

    def test_subtitles_of_thirty_six_characters_are_whole(self):
        for subtitle in (
            "tests · docs · diff guard",
            "rw merge preview -> base branch",
            "abcdefghi " * 3 + "abcdef",
        ):
            for label in ("Checks pass?", "Do the independent checks pass?"):
                for kind in FLOW_NODE_KINDS:
                    with self.subTest(subtitle=subtitle, label=label, kind=kind):
                        panel = render_flowchart_panel(
                            FlowchartDiagram((FlowNode("a", label, subtitle, kind),), ())
                        )
                        self.check_panel(panel)
                        self.assertNotIn("…", panel)
                        if label == "Checks pass?":
                            self.assertIn(f">{html.escape(subtitle)}</text>", panel)

    def test_a_file_name_of_thirty_characters_is_whole(self):
        name = "check_workspace_permissions.py"
        # The label takes one line, two lines, and more than there is room for.
        for label in ("Pass?", "Do the independent checks pass?", "Do all the checks pass? " * 9):
            for subtitle in (name, name.upper(), "W" * 30, "W-" + "W" * 28):
                for kind in FLOW_NODE_KINDS:
                    with self.subTest(label=label, subtitle=subtitle, kind=kind):
                        node = FlowNode("a", label, subtitle, kind)
                        panel = render_flowchart_panel(FlowchartDiagram((node,), ()))
                        self.check_panel(panel)
                        if len(label) < 40:
                            self.assertNotIn("…", panel)
                        lines = flow_view._text_lines(flow_view._Shape(node, 0, 0))
                        shown = [line for style, _, line in lines if style == "d-sub"]
                        self.assertEqual("".join(shown), subtitle)
                        if subtitle == name:
                            self.assertEqual(shown, [name])
                        if len(label) < 40:
                            self.assertEqual(
                                " ".join(line for style, _, line in lines if style == "d-title"),
                                label,
                            )

    def test_a_long_word_goes_on_after_a_separator(self):
        self.assertEqual(
            flow_view._wrap("check_workspace_permissions.py", 120, 12, 2),
            (["check_workspace_", "permissions.py"], True),
        )
        self.assertEqual(
            flow_view._wrap("in " + "x" * 12, 60, 12, 2), (["in xxxxxx", "xxxxxx"], True)
        )
        self.assertEqual(flow_view._wrap("abc", 1, 12, 2), (["…"], False))

    def test_text_stays_inside_the_shapes(self):
        for kind in FLOW_NODE_KINDS:
            for words in (3, 8, 40):
                text = "word " * words
                shape = flow_view._Shape(FlowNode("a", text, text, kind), 0, 0)
                lines = flow_view._text_lines(shape)
                corner = sum(height for _, height, _ in lines) / 2
                self.assertLess(corner, shape.height / 2)
                for style, _, line in lines:
                    size = 15 if style == "d-title" else 12
                    self.assertLess(text_width(line, size) / 2, shape.reach(corner))

    def test_untrusted_text_is_escaped(self):
        nodes = tuple(
            FlowNode(str(i), EVIL, EVIL, kind, EVIL)
            for i, kind in enumerate((*FLOW_NODE_KINDS, EVIL))
        )
        panel = render_flowchart_panel(
            FlowchartDiagram(
                nodes, (FlowEdge("0", "1", EVIL, EVIL), FlowEdge("0", "gone")), EVIL, EVIL
            )
        )
        parsed = self.check_panel(panel)
        self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})

    def test_lines_stay_clear_of_shapes_and_each_other(self):
        for seed in range(60):
            rng = random.Random(seed)
            names = [str(i) for i in range(rng.randint(2, 9))]
            nodes = tuple(FlowNode(n, n) for n in names)
            edges = tuple(
                FlowEdge(*rng.sample(names, 2), "label", rng.choice(FLOW_EDGE_KINDS))
                for _ in range(5)
            )
            if seed % 2:
                edges += (FlowEdge(names[0], names[0], "again", "loop"),)
            with self.subTest(seed):
                diagram = FlowchartDiagram(nodes, edges)
                self.check_panel(render_flowchart_panel(diagram))
                _, _, shapes, routes = flow_view._place(diagram)
                sides = [
                    n
                    for r in routes
                    if r.way == "around"
                    for n in ((r.source.row, r.leaves), (r.target.row, r.arrives))
                ]
                if any(sides.count(side) > 4 for side in sides):
                    continue  # more lines than there is room for at one node
                boxes = [(s.x - 160, s.y - 40, s.x + 160, s.y + 40) for s in shapes]
                check_lines(self, boxes, [route.points for route in routes])


if __name__ == "__main__":
    unittest.main()
