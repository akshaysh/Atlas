"""The paths of a blueprint and the detail charts of its flow: reading and checks."""

import copy
import json
import re
import unittest
from dataclasses import FrozenInstanceError

from atlas import datum, folio
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    ArchEdge,
    DetailChart,
    FlowchartDiagram,
    FlowEdge,
    FlowNode,
    FlowPath,
    arch_schema,
    architecture_from_blueprint,
    flow_from_blueprint,
    load_arch_spec,
    paths_from_blueprint,
)
from atlas.project.session import create_session, refine_session
from tests.helpers import ROOT
from tests.test_survey_datum import RepoCase

PATHS = [{"id": "main", "name": "Main path"}, {"id": "repair", "name": "Repair"}]


def chart(name, **fields):
    """A valid detail chart, whose node ids start with ``name``."""
    return {
        "id": name,
        "title": f"What {name} does",
        "nodes": [
            {"id": f"{name}-s", "label": "Begin", "kind": "start"},
            {"id": f"{name}-d", "label": "Fits?", "kind": "decision", "area": "core"},
            {"id": f"{name}-e", "label": "Packed", "kind": "end"},
            {"id": f"{name}-x", "label": "Too large", "kind": "stop"},
        ],
        "edges": [
            {"source": f"{name}-s", "target": f"{name}-d", "kind": "happy"},
            {"source": f"{name}-d", "target": f"{name}-e", "label": "YES", "kind": "happy"},
            {"source": f"{name}-d", "target": f"{name}-x", "label": "NO", "kind": "stop"},
        ],
        **fields,
    }


class DetailCase(RepoCase):
    """A valid blueprint, in which the step "p" of the flow opens the chart "pack"."""

    def setUp(self):
        super().setUp()
        self.flow = self.spec["flow"]
        self.step: dict = {"id": "p", "label": "Pack", "opens": "pack"}
        self.flow["nodes"].append(self.step)
        self.flow["edges"][0] = {"source": "s", "target": "p", "kind": "happy"}
        self.flow["edges"].append({"source": "p", "target": "d", "kind": "happy"})
        self.detail = chart("pack")
        self.flow["details"] = [self.detail]

    def issues(self, **options):
        result = datum.validate_arch_spec(self.repo, self.spec, **options)
        return [*result.errors, *result.warnings, *result.advice]

    def rules(self, **options):
        return [(issue.level, issue.rule) for issue in self.issues(**options)]

    def message(self, level, rule):
        """The message of the only issue."""
        issues = self.issues()
        self.assertEqual([(issue.level, issue.rule) for issue in issues], [(level, rule)])
        return issues[0].message

    def edges(self):
        return [*self.spec["edges"], *self.flow["edges"], *self.detail["edges"]]

    def add_paths(self):
        self.spec["paths"] = copy.deepcopy(PATHS)
        for edge in self.edges():
            if edge.get("kind") != "stop":
                edge["path"] = "main"
        self.spec["edges"][-1]["path"] = "repair"

    def add_step(self, nodes, edges, name, after, **fields):
        """Put a step on a second way that leads from ``after`` to its end."""
        step: dict = {"id": name, "label": "Wrap", **fields}
        nodes.append(step)
        edges.append({"source": after, "target": name, "label": "WRAP", "kind": "branch"})
        return step


class TestReading(DetailCase):
    def test_paths(self):
        self.assertEqual(paths_from_blueprint({}), ())
        self.assertEqual(paths_from_blueprint({"paths": []}), ())
        self.assertEqual(
            paths_from_blueprint({"paths": [*PATHS, {"id": "c", "name": "x" * 28}]}),
            (FlowPath("main", "Main path"), FlowPath("repair", "Repair"), FlowPath("c", "x" * 28)),
        )

    def test_refuses_wrong_paths(self):
        path = {"id": "a", "name": "A"}
        for paths, message in (
            (None, "paths in .* must be a list"),
            ({}, "paths in .* must be a list"),
            (["a"], "item 1 of paths"),
            ([path, {"name": "B"}], "id of item 2 of paths"),
            ([{"id": "a"}], "name of item 1 of paths"),
            ([{**path, "id": 1}], "id of item 1 of paths"),
            ([{**path, "name": " "}], "name of item 1 of paths"),
            ([{**path, "name": "x" * 29}], "name of item 1 of paths .*28"),
            ([{**path, "name": "a\nb"}], "name of item 1 of paths"),
            ([{**path, "color": "red"}], "item 1 of paths .*unknown keys: 'color'"),
            ([path, path], "item 2 of paths .*repeats the id 'a'"),
            ([{**path, "id": f"p{n}"} for n in range(5)], "more than 4 paths"),
        ):
            with self.subTest(message, paths=paths):
                with self.assertRaisesRegex(ValueError, message):
                    paths_from_blueprint({"paths": paths})
                self.write(ARCH_FILENAME, {"paths": paths})
                with self.assertRaisesRegex(ValueError, message):
                    load_arch_spec(self.repo)
                self.spec["paths"] = paths
                self.assertRegex(self.message("error", "schema"), message)

    def test_details(self):
        self.detail.update(note="A note", path="main")
        self.detail["edges"][0]["path"] = "main"
        flow = flow_from_blueprint(self.flow)
        self.assertEqual(flow.nodes[-1], FlowNode("p", "Pack", opens="pack"))
        self.assertEqual(
            flow.details,
            (
                DetailChart(
                    "pack",
                    "What pack does",
                    FlowchartDiagram(
                        (
                            FlowNode("pack-s", "Begin", kind="start"),
                            FlowNode("pack-d", "Fits?", kind="decision", area="core"),
                            FlowNode("pack-e", "Packed", kind="end"),
                            FlowNode("pack-x", "Too large", kind="stop"),
                        ),
                        (
                            FlowEdge("pack-s", "pack-d", kind="happy", path="main"),
                            FlowEdge("pack-d", "pack-e", "YES", "happy"),
                            FlowEdge("pack-d", "pack-x", "NO", "stop"),
                        ),
                        "blueprint",
                        "A note",
                    ),
                    "main",
                ),
            ),
        )
        del self.flow["details"]
        self.assertEqual(flow_from_blueprint(self.flow).details, ())
        self.spec["edges"][2]["path"] = "main"
        self.assertEqual(
            architecture_from_blueprint(self.spec).edges[2], ArchEdge("cli", "core", path="main")
        )

    def test_frozen(self):
        flow = flow_from_blueprint(self.flow)
        for item in (FlowPath("a", "A"), flow.details[0]):
            with self.assertRaises(FrozenInstanceError):
                item.id = "b"  # type: ignore[misc]

    def test_refuses_wrong_details(self):
        node = {"id": "n", "label": "N"}
        for details, message in (
            (None, "details in flow .* must be a list"),
            ("x", "details in flow .* must be a list"),
            ([1], "item 1 of details"),
            ([chart(name) for name in "abcde"], "more than 4 details"),
            ([chart("a"), chart("b", id="a")], "item 2 of details .*repeats the id 'a'"),
            ([chart("a", id=1)], "id of item 1 of details"),
            ([chart("a", title=None)], "title of item 1 of details"),
            ([chart("a", title="x" * 41)], "title of item 1 of details .*40"),
            ([chart("a", note=1)], "note of item 1 of details"),
            ([chart("a", path=1)], "path of item 1 of details"),
            ([chart("a", details=[])], "item 1 of details .*unknown keys: 'details'"),
            ([chart("a", nodes=[])], "nodes of item 1 of details .*empty"),
            ([chart("a", nodes={})], "nodes in item 1 of details .*list"),
            ([chart("a", edges=None)], "edges in item 1 of details .*list"),
            ([{"id": "a", "title": "A", "nodes": [node]}], "item 1 of details .*has no edges"),
            # Ids of nodes are unique across all charts, and an edge stays in its own.
            ([chart("a", nodes=[{**node, "id": "d"}], edges=[])], "item 1 .*repeats the id 'd'"),
            ([chart("a"), chart("a", id="b")], "item 2 of details .*repeats the id 'a-s'"),
            ([chart("a", edges=[{"source": "a-s", "target": "d"}])], "unknown node: 'd'"),
        ):
            with self.subTest(message, details=str(details)[:60]):
                self.flow["details"] = details
                with self.assertRaisesRegex(ValueError, message):
                    flow_from_blueprint(self.flow)
                self.write(ARCH_FILENAME, self.spec)
                with self.assertRaisesRegex(ValueError, message):
                    load_arch_spec(self.repo)
                self.assertRegex(self.message("error", "schema"), message)

    def test_refuses_wrong_fields(self):
        for item, field, value, message in (
            (self.step, "opens", 1, "opens of item 5 of nodes"),
            (self.step, "opens", None, "opens of item 5 of nodes"),
            (self.step, "opens", "x" * 201, "opens of item 5 of nodes .*200"),
            (self.flow["nodes"][1], "opens", "pack", "opens of item 2 .*only for the kind 'step'"),
            (self.flow["edges"][0], "path", 1, "path of item 1 of edges"),
            (self.detail["edges"][0], "path", [], "path of item 1 of edges in item 1 of details"),
            (self.spec["edges"][0], "path", None, "path of item 1 of edges"),
        ):
            with self.subTest(message, value=str(value)[:9]):
                before = dict(item)
                item[field] = value
                self.assertRegex(self.message("error", "schema"), message)
                item.clear()
                item.update(before)

    def test_limits(self):
        self.detail["title"] = "x" * 40
        self.flow["details"] += [chart(name) for name in "abc"]
        self.assertEqual(len(flow_from_blueprint(self.flow).details), 4)

    def test_schema(self):
        parts = arch_schema()["properties"]
        paths, flow = parts["paths"], parts["flow"]["properties"]
        details = flow["details"]
        charts = details["items"]["properties"]
        self.assertEqual((paths["maxItems"], details["maxItems"]), (4, 4))
        self.assertEqual(paths["items"]["required"], ["id", "name"])
        self.assertEqual(paths["items"]["properties"]["name"]["maxLength"], 28)
        self.assertEqual(details["items"]["required"], ["id", "title", "nodes", "edges"])
        self.assertEqual(charts["title"]["maxLength"], 40)
        self.assertEqual(set(charts), {"id", "title", "nodes", "edges", "note", "path"})
        self.assertEqual((charts["nodes"], charts["edges"]), (flow["nodes"], flow["edges"]))
        for items, cls in (
            (paths, FlowPath),
            (parts["edges"], ArchEdge),
            (flow["edges"], FlowEdge),
            (flow["nodes"], FlowNode),
        ):
            self.assertEqual(set(items["items"]["properties"]), set(cls.__dataclass_fields__))
        for described in (
            paths,
            details,
            charts["path"],
            parts["edges"]["items"]["properties"]["path"],
            flow["edges"]["items"]["properties"]["path"],
            flow["nodes"]["items"]["properties"]["opens"],
        ):
            self.assertTrue(described["description"])


class TestPathRules(DetailCase):
    def test_valid(self):
        self.assertEqual(self.rules(), [])
        self.add_paths()
        self.detail["path"] = "repair"
        self.assertEqual(self.rules(), [])

    def test_unknown_path(self):
        self.add_paths()
        for item, name in (
            (self.spec["edges"][0], "edge 'user' -> 'cli'"),
            (self.flow["edges"][0], "flow edge 's' -> 'p'"),
            (self.detail["edges"][0], "'pack': path of flow edge 'pack-s' -> 'pack-d'"),
            (self.flow["edges"][2], "flow edge 'd' -> 'x'"),  # of the kind "stop"
            (self.detail, "detail chart 'pack'"),
        ):
            with self.subTest(name):
                before = item.get("path", "")
                item["path"] = "gone"
                message = self.message("error", "unknown-path")
                self.assertIn(name, message)
                self.assertIn("'gone'; valid: main, repair", message)
                item["path"] = before

    def test_path_without_a_list(self):
        self.flow["edges"][0]["path"] = "main"
        self.spec["paths"] = []
        self.assertIn("no list 'paths'", self.message("error", "unknown-path"))
        del self.spec["paths"]
        self.assertIn("no list 'paths'", self.message("error", "unknown-path"))

    def test_edge_without_path(self):
        self.add_paths()
        for edge, name in (
            (self.spec["edges"][0], "edge 'user' -> 'cli'"),
            (self.flow["edges"][0], "flow edge 's' -> 'p'"),
            (self.detail["edges"][0], "in the detail chart 'pack': flow edge 'pack-s'"),
        ):
            with self.subTest(name):
                del edge["path"]
                self.assertIn(name, self.message("error", "edge-without-path"))
                edge["path"] = "main"
        edge = self.spec["edges"][0]
        del edge["path"]
        edge["kind"] = "danger"
        self.assertEqual(self.rules(), [])

    def test_unused_path(self):
        self.add_paths()
        self.spec["edges"][-1]["path"] = "main"
        self.detail["path"] = "repair"  # a chart about it is no edge
        self.assertIn("'repair'", self.message("warning", "unused-path"))
        self.detail["edges"][0]["path"] = "repair"
        self.assertEqual(self.rules(), [])

    def test_unreadable_diagram_has_no_unused_path(self):
        self.add_paths()
        self.spec["edges"][-1]["path"] = "main"
        self.detail["edges"][0]["path"] = 1
        self.message("error", "schema")


class TestDetailRules(DetailCase):
    def test_unknown_detail(self):
        self.step["opens"] = "gone"
        self.step["can_fail"] = False
        issues = self.issues()
        self.assertEqual([i.rule for i in issues], ["unknown-detail", "unopened-detail"])
        self.assertIn("'p' opens an unknown detail chart: 'gone'; valid: pack", issues[0].message)

    def open_from(self, detail, name):
        """Add a step to ``detail`` that opens another chart."""
        prefix = detail["id"]
        self.add_step(detail["nodes"], detail["edges"], f"{prefix}-w", f"{prefix}-d", opens=name)

    def test_nested_details(self):
        self.flow["details"].append(chart("wrap"))
        self.assertIn("'wrap'", self.message("error", "unopened-detail"))
        self.open_from(self.detail, "wrap")
        self.assertEqual(self.rules(), [])

    def test_a_step_that_a_reader_does_not_reach(self):
        # The step leads into the chart, so it is no orphan, but no arrow leads to it.
        self.flow["edges"][0]["target"] = "d"
        self.assertIn("'pack'", self.message("error", "unopened-detail"))
        # The same step is reached from a second start.
        self.flow["nodes"].append({"id": "s2", "label": "Retry", "kind": "start"})
        self.flow["edges"].append({"source": "s2", "target": "p", "kind": "happy"})
        self.assertEqual(self.rules(), [])

    def test_a_step_of_a_detail_that_a_reader_does_not_reach(self):
        self.flow["details"].append(chart("wrap"))
        self.open_from(self.detail, "wrap")
        self.assertEqual(self.rules(), [])
        self.detail["edges"][-1].update(source="pack-w", target="pack-d")
        self.assertIn("'wrap'", self.message("error", "unopened-detail"))

    def test_a_chart_without_a_start_opens_its_details(self):
        self.flow["details"].append(chart("wrap"))
        self.open_from(self.detail, "wrap")
        self.detail["nodes"][0].update(kind="step", can_fail=False)
        self.message("error", "detail-ends")

    def test_a_chart_that_opens_itself(self):
        self.open_from(self.detail, "pack")
        message = self.message("error", "unknown-detail")
        self.assertIn("in the detail chart 'pack': flow step 'pack-w'", message)

    def test_a_chart_that_opens_itself_through_others(self):
        self.flow["details"].append(chart("wrap"))
        self.open_from(self.detail, "wrap")
        self.open_from(self.flow["details"][1], "pack")
        self.assertEqual(self.rules(), [("error", "unknown-detail")] * 2)
        # A circle that the main chart does not lead to is not opened either.
        del self.step["opens"]
        self.step["can_fail"] = False
        self.assertEqual(
            self.rules(), [("error", "unknown-detail")] * 2 + [("error", "unopened-detail")] * 2
        )

    def test_detail_ends(self):
        nodes = self.detail["nodes"]
        nodes[2]["kind"] = "stop"
        self.assertEqual(self.rules(), [])  # a stop will do
        nodes[2]["kind"], nodes[3]["kind"] = "end", "end"
        self.assertEqual(self.rules(), [])
        nodes[0].update(kind="step", can_fail=False)
        message = self.message("error", "detail-ends")
        self.assertTrue(message.endswith("'pack' has no node of the kind 'start'"), message)
        nodes[0]["kind"] = "start"
        for node in nodes[2:]:
            node.update(kind="step", can_fail=False)
        message = self.message("error", "detail-ends")
        self.assertTrue(message.endswith("of the kind 'end' or 'stop'"), message)

    def test_crowded_flow(self):
        for part, first, name in (
            (self.flow, "d", ""),
            (self.detail, "pack-d", "in the detail chart 'pack': "),
        ):
            with self.subTest(name):
                nodes, edges = list(part["nodes"]), list(part["edges"])
                while len(part["nodes"]) < 16:
                    number = len(part["nodes"])
                    self.add_step(
                        part["nodes"], part["edges"], f"{first}{number}", first, can_fail=False
                    )
                self.assertEqual(self.rules(), [])
                self.add_step(part["nodes"], part["edges"], f"{first}16", first, can_fail=False)
                message = self.message("warning", "crowded-flow")
                self.assertTrue(message.startswith(f"{name}the flow chart has 17 nodes"), message)
                for word in ("detail chart", "opens", "failure", "approval", "bypass", "write"):
                    self.assertIn(word, message)
                part["nodes"], part["edges"] = nodes, edges

    def test_existing_rules(self):
        nodes, edges = self.detail["nodes"], self.detail["edges"]
        for change, rule, level in (
            (lambda: nodes[1].update(area="gone"), "unknown-area", "error"),
            (lambda: edges.pop(0), "orphan-node", "error"),
            (lambda: edges.pop(1), "incomplete-decision", "error"),
            (lambda: edges[1].pop("label"), "unlabeled-decision", "error"),
            (lambda: nodes[1].update(subtitle="x" * 37), "long-subtitle", "warning"),
            (lambda: nodes[1].update(label="x" * 29), "long-label", "warning"),
            (lambda: edges[1].update(label="x" * 17), "long-label", "warning"),
            (lambda: nodes[1].update(actor="person"), "undeclared-bypass", "error"),
        ):
            with self.subTest(rule):
                before = copy.deepcopy(self.detail)
                change()
                found = [issue for issue in self.issues() if issue.rule == rule]
                self.assertTrue(found)
                for issue in found:
                    self.assertEqual(issue.level, level)
                    self.assertTrue(issue.message.startswith("in the detail chart 'pack': "))
                nodes[:], edges[:] = before["nodes"], before["edges"]

    def test_unexplained_failure_in_a_detail(self):
        step = self.add_step(self.detail["nodes"], self.detail["edges"], "pack-w", "pack-d")
        message = self.message("error", "unexplained-failure")
        self.assertIn("in the detail chart 'pack': flow step 'pack-w'", message)
        step["can_fail"] = False
        self.assertEqual(self.rules(), [])
        del step["can_fail"]
        # An omission can name a node of any chart.
        omission = {"what": "W", "reason": "R", "kind": "failure", "flow_node": "pack-w"}
        self.spec["omitted"].append(omission)
        self.assertEqual(self.rules(), [])
        omission["flow_node"] = "gone"
        self.assertIn(("error", "unknown-omission-node"), self.rules())

    def test_a_detail_explains_its_step(self):
        for kind in ("stop", "branch", "loop"):
            self.detail["edges"][2]["kind"] = kind
            self.assertEqual(self.rules(), [], kind)
        self.detail["edges"][2]["kind"] = "happy"
        self.assertIn("flow step 'p'", self.message("error", "unexplained-failure"))

    def test_gate_without_branch(self):
        self.flow["nodes"] = [
            {"id": "s", "label": "Order", "kind": "start"},
            self.step,
            {"id": "e", "label": "Saved", "kind": "end"},
        ]
        self.flow["edges"] = [
            {"source": "s", "target": "p", "kind": "happy"},
            {"source": "p", "target": "e", "kind": "happy"},
        ]
        self.assertEqual(self.rules(), [])
        del self.flow["details"], self.step["opens"]
        self.step["can_fail"] = False
        self.message("warning", "gate-without-branch")

    def test_session_names(self):
        session = refine_session(
            create_session(self.repo),
            feedback="",
            overrides_patch={"rename_areas": {"core": "Heart"}},
        )
        self.assertEqual(self.rules(session=session), [])
        self.detail["nodes"][1]["area"] = "Heart"
        self.assertEqual(self.rules(session=session, session_names=True), [])


class TestCompatibility(RepoCase):
    def test_paths_only_change_the_drawings(self):
        plain = folio.build_atlas(self.repo, arch_spec=copy.deepcopy(self.spec))
        self.assertNotRegex(plain["report.html"], r"d-(path-\d \.|path-\d\"|origin|strip)")
        self.spec["paths"] = []
        self.assertEqual(folio.build_atlas(self.repo, arch_spec=self.spec), plain)
        self.spec["paths"] = [PATHS[0]]
        for edge in (*self.spec["edges"], *self.spec["flow"]["edges"]):
            edge["path"] = "main"
        self.assertEqual(datum.validate_arch_spec(self.repo, self.spec).errors, ())
        drawn = folio.build_atlas(self.repo, arch_spec=self.spec)
        self.assertIn('<g class="d-path-1"', drawn.pop("report.html"))
        del plain["report.html"]
        self.assertEqual(drawn, plain)

    def test_example_of_the_docs(self):
        text = (ROOT / "docs/file-formats.md").read_text(encoding="utf-8")
        blocks = [json.loads(block) for block in re.findall(r"```json\n(.*?)```", text, re.DOTALL)]
        example = next(block for block in blocks if "paths" in block)
        result = datum.validate_arch_spec(self.repo, {**example, "omitted": []})
        self.assertEqual(result.errors, ())
        self.assertEqual({issue.rule for issue in result.warnings}, {"unmapped-area"})


if __name__ == "__main__":
    unittest.main()
