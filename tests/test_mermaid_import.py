import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import calypso  # noqa: E402
from repo_atlas.arch_view import (  # noqa: E402
    ARCH_FILENAME,
    build_architecture_diagram,
    load_arch_spec,
    render_architecture_panel,
)
from repo_atlas.cli import main  # noqa: E402
from repo_atlas.flow_view import build_flowchart, render_flowchart_panel  # noqa: E402
from repo_atlas.mermaid_import import import_mermaid  # noqa: E402
from repo_atlas.models import Dependency, Flow, RepoGraph  # noqa: E402
from repo_atlas.render import render_dependency_mermaid, render_flow_mermaid  # noqa: E402

ARCH = """\
---
title: Shop
---
%%{init: {
  "theme": "dark"}}%%
flowchart LR
    %% who uses it
    user([User]) -->|RUN| cli
    subgraph front[Front end]
        cli["CLI<br/>parses (all) options"]:::hot --> core[Core]
    end
    subgraph Storage
        direction TB
        db[(Orders<br>on disk)]
    end
    core -.->|SAVE| db
    core == LOAD ==> db; core -- "ASK; twice" --> user
    classDef hot fill:#f00,stroke:#333;
    class core hot
    style db fill:#fff
    linkStyle 0 stroke:#f00
    click cli "https://example.org/a;b" "Open"
"""

FLOW = """\
flowchart TD
    A([Order]) ==> B{"In stock?<br/>ask the store"}
    B ==>|YES| C[Pack it]
    B -->|NO| D([Refused])
    C -.->|RETRY| B
    C --> E([Shipped])
"""


def pairs(items):
    return [(item["source"], item["target"]) for item in items]


class TestArchitecture(unittest.TestCase):
    def test_architecture(self):
        spec = import_mermaid(ARCH)
        self.assertEqual(
            spec,
            {
                "zones": [
                    {"id": "front", "label": "Front end"},
                    {"id": "Storage", "label": "Storage"},
                ],
                "nodes": [
                    {"id": "user", "title": "User", "badge": "ENTRY", "kind": "entry"},
                    {
                        "id": "cli",
                        "title": "CLI",
                        "subtitle": "parses (all) options",
                        "badge": "SVC",
                        "kind": "service",
                        "zone": "front",
                    },
                    {
                        "id": "core",
                        "title": "Core",
                        "badge": "SVC",
                        "kind": "service",
                        "zone": "front",
                    },
                    {
                        "id": "db",
                        "title": "Orders",
                        "subtitle": "on disk",
                        "badge": "STORE",
                        "kind": "store",
                        "zone": "Storage",
                    },
                ],
                "edges": [
                    {"source": "user", "target": "cli", "label": "RUN", "kind": "primary"},
                    {"source": "cli", "target": "core", "kind": "primary"},
                    {"source": "core", "target": "db", "label": "SAVE", "kind": "async"},
                    {"source": "core", "target": "db", "label": "LOAD", "kind": "primary"},
                    {"source": "core", "target": "user", "label": "ASK; twice", "kind": "primary"},
                ],
            },
        )
        diagram = build_architecture_diagram(None, None, arch_spec=spec)
        self.assertEqual(diagram.source, "blueprint")
        self.assertIn("Orders", render_architecture_panel(diagram))

    def test_is_deterministic(self):
        self.assertEqual(json.dumps(import_mermaid(ARCH)), json.dumps(import_mermaid(ARCH)))
        self.assertEqual(import_mermaid(ARCH), import_mermaid(ARCH.replace("\n", "\r\n")))

    def test_zones(self):
        spec = import_mermaid("""\
graph LR
    a --> b
    subgraph outer [Outer]
        subgraph "Inner part"
            a
        end
        a --> c
    end
    subgraph Inner part
        d
    end
    subgraph empty
    end
""")
        self.assertEqual(
            spec["zones"],
            [
                {"id": "outer", "label": "Outer"},
                {"id": "Inner part", "label": "Inner part"},
                {"id": "Inner part (2)", "label": "Inner part"},
            ],
        )
        self.assertEqual(
            {node["id"]: node.get("zone") for node in spec["nodes"]},
            {"a": "Inner part", "b": None, "c": "outer", "d": "Inner part (2)"},
        )

    def test_link_to_subgraph(self):
        with self.assertRaisesRegex(ValueError, "connects the subgraph 'zone'"):
            import_mermaid("graph LR\na --> zone\nsubgraph zone\nb\nend")


class TestFlow(unittest.TestCase):
    def test_flow(self):
        spec = import_mermaid(FLOW)
        self.assertEqual(
            spec,
            {
                "flow": {
                    "nodes": [
                        {"id": "A", "label": "Order", "kind": "start"},
                        {
                            "id": "B",
                            "label": "In stock?",
                            "subtitle": "ask the store",
                            "kind": "decision",
                        },
                        {"id": "C", "label": "Pack it", "kind": "step"},
                        {"id": "D", "label": "Refused", "kind": "end"},
                        {"id": "E", "label": "Shipped", "kind": "end"},
                    ],
                    "edges": [
                        {"source": "A", "target": "B", "kind": "happy"},
                        {"source": "B", "target": "C", "label": "YES", "kind": "happy"},
                        {"source": "B", "target": "D", "label": "NO", "kind": "branch"},
                        {"source": "C", "target": "B", "label": "RETRY", "kind": "loop"},
                        {"source": "C", "target": "E", "kind": "branch"},
                    ],
                }
            },
        )
        diagram = build_flowchart(None, arch_spec=spec)
        self.assertEqual(diagram.source, "blueprint")
        self.assertIn("Shipped", render_flowchart_panel(diagram))

    def test_ovals_are_starts_or_ends(self):
        for links, kinds in (
            ("a([A]) --> b([B]) --> c([C])", ["start", "end", "end"]),
            ("a([A]) --> b([B]) --> c([C])\nb --> a", ["start", "end", "end"]),
            ("a([A]) --> b[B] --> c([C])\nc --> b", ["start", "step", "end"]),
            ("a([A]) --> c([C])\nb([B]) --> c", ["start", "end", "start"]),
            ("a[A] --> b([B])", ["step", "end"]),
            ("a([A])", ["start"]),
        ):
            with self.subTest(links):
                spec = import_mermaid(f"flowchart TD\n{links}")
                self.assertEqual([node["kind"] for node in spec["flow"]["nodes"]], kinds)
                self.assertEqual(build_flowchart(None, arch_spec=spec).source, "blueprint")


class TestMode(unittest.TestCase):
    def test_auto(self):
        for text, is_flow in (
            ("flowchart LR\na{A} --> b", True),
            ("flowchart TD\na([A]) --> b", True),
            ("graph TB\na([A]) --> b", True),
            ("flowchart\na([A]) --> b", True),
            ("flowchart RL\na([A]) --> b", False),
            ("flowchart TD\na[A] --> b", False),
            ("flowchart LR\na{{A}} --> b", False),
        ):
            with self.subTest(text):
                self.assertEqual("flow" in import_mermaid(text), is_flow)

    def test_forced(self):
        self.assertEqual(
            {node["kind"] for node in import_mermaid(FLOW, mode="arch")["nodes"]},
            {"entry", "service"},
        )
        self.assertEqual(
            {node["kind"] for node in import_mermaid(ARCH, mode="flow")["flow"]["nodes"]},
            {"start", "step"},
        )
        with self.assertRaisesRegex(ValueError, "unknown mode: 'x'"):
            import_mermaid(FLOW, mode="x")


class TestSyntax(unittest.TestCase):
    def test_links(self):
        for link, label, kind in (
            ("-->", None, "primary"),
            ("---", None, "primary"),
            ("----->", None, "primary"),
            ("--x", None, "primary"),
            ("o--o", None, "primary"),
            ("e1@-->", None, "primary"),
            ("-.->", None, "async"),
            ("-..->", None, "async"),
            ("-.-", None, "async"),
            ("==>", None, "primary"),
            ("===", None, "primary"),
            ("-->|go on|", "go on", "primary"),
            ('--> |"a|b"|', "a|b", "primary"),
            ("-- re-try -->", "re-try", "primary"),
            ("-- no ---", "no", "primary"),
            ("-. v1.2 .->", "v1.2", "async"),
            ("== a=b ==>", "a=b", "primary"),
            ("-->\n", None, "primary"),
            ("\n-->", None, "primary"),
        ):
            with self.subTest(link):
                (edge,) = import_mermaid(f"graph LR\na {link} b")["edges"]
                self.assertEqual(
                    (edge["source"], edge["target"], edge.get("label"), edge["kind"]),
                    ("a", "b", label, kind),
                )

    def test_no_spaces(self):
        spec = import_mermaid("graph LR;a-1-->b.c;b.c-.->d;d==>e;x-->o")
        self.assertEqual(
            pairs(spec["edges"]), [("a-1", "b.c"), ("b.c", "d"), ("d", "e"), ("x", "o")]
        )
        spec = import_mermaid("graph LR\na-->b\nx-->o\no-->a")
        self.assertEqual(pairs(spec["edges"]), [("a", "b"), ("x", "o"), ("o", "a")])

    def test_chains_and_groups(self):
        spec = import_mermaid("graph LR\na & b --> c --> d & e\na <--> e\nd ~~~ f")
        self.assertEqual(
            pairs(spec["edges"]),
            [("a", "c"), ("b", "c"), ("c", "d"), ("c", "e"), ("a", "e"), ("e", "a")],
        )
        self.assertEqual(len(spec["nodes"]), 6)

    def test_labels(self):
        for text, title, subtitle in (
            ("n", "n", None),
            ('n[""]', "n", None),
            ("n(Round)", "Round", None),
            ("n[[Sub]]", "Sub", None),
            ("n[/In/]", "In", None),
            ("n>Flag]", "Flag", None),
            ("n[f(x) call]", "f(x) call", None),
            ('n["a [b] {c}"]', "a [b] {c}", None),
            ('n["`Text`"]', "Text", None),
            ('n["<b>A</b><BR />b<br>c"]', "A", "b c"),
            ('n["say #quot;hi#quot; #35;1 #lt;br#gt;"]', 'say "hi" #1 <br>', None),
            ('n["fa:fa-user You\n  there"]', "You there", None),
            ("n[Größe]", "Größe", None),
            ("n[Old]\nn[New]\nn", "New", None),
            ("n[Text] %% why", "Text", None),
        ):
            with self.subTest(text):
                (node,) = import_mermaid(f"graph LR\n{text}")["nodes"]
                self.assertEqual((node["title"], node.get("subtitle")), (title, subtitle))

    def test_errors(self):
        nodes = "\n".join(f"n{number}" for number in range(41))
        for text, message in (
            ("", "empty"),
            (" \n%% nothing\n", "empty"),
            ("flowchart LR\n", "no nodes"),
            ("graph LR\nsubgraph a\nend", "no nodes"),
            ("sequenceDiagram\nA->>B: hi", "line 1: expected 'flowchart'"),
            ("flowchart XY\na", "line 1: expected 'flowchart'"),
            ("a --> b", "line 1: expected 'flowchart'"),
            ("%% c\ngraph LR\na --> b\na -> c", "line 4: unsupported"),
            ("graph LR\na -->", "line 2: expected a node, not the end"),
            ("graph LR\na[Open --> b", "line 2: expected a label that ends with ]"),
            ("graph LR\na@{ shape: diam }", "line 2: unsupported"),
            ("graph LR\nsubgraph s\na", "line 2: subgraph 's' has no 'end'"),
            ("graph LR\na\nend", "line 3: there is no open subgraph"),
            ("graph LR\nsubgraph\na\nend", "line 2: expected the name"),
            ("graph LR\na --> a", "connects 'a' to itself"),
            (f"graph LR\n{nodes}", "more than 40 nodes"),
            (f"graph LR\na[{'x' * 201}]", "more than 200 characters"),
        ):
            with self.subTest(text[:40]), self.assertRaisesRegex(ValueError, message):
                import_mermaid(text)

    def test_own_reports(self):
        label = 'GET "/a/{id}" <br> #1; 50% [x]'
        graph = RepoGraph(
            "x",
            dependencies=(Dependency("pkg.a", "pkg.b"),),
            flows=(Flow("http_route", label, "pkg.a", "pkg.a:go", ("go", "end")),),
        )
        flow = import_mermaid(render_flow_mermaid(graph))
        self.assertEqual([node["title"] for node in flow["nodes"]], [label, "go", "end"])
        self.assertEqual(len(flow["edges"]), 2)
        imports = import_mermaid(render_dependency_mermaid(graph))
        self.assertEqual([node["title"] for node in imports["nodes"]], ["pkg.a", "pkg.b"])

    def test_facade(self):
        self.assertIs(calypso.import_mermaid, import_mermaid)


class TestCli(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.source = self.folder / "chart.mmd"

    def run_main(self, *argv, status=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["import-mermaid", *map(str, argv)]), status, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_out(self):
        for text in (ARCH, FLOW):
            self.source.write_text("\ufeff" + text, encoding="utf-8")
            path = self.folder / "new" / ARCH_FILENAME
            out, err = self.run_main(self.source, "--out", path)
            self.assertIn("Wrote blueprint", out)
            self.assertEqual(err, "")
            self.assertEqual(load_arch_spec(path.parent), import_mermaid(text))

    def test_stdout_and_mode(self):
        self.source.write_text(FLOW, encoding="utf-8")
        self.assertEqual(json.loads(self.run_main(self.source)[0]), import_mermaid(FLOW))
        out, _ = self.run_main(self.source, "--mode", "arch")
        self.assertEqual(json.loads(out), import_mermaid(FLOW, mode="arch"))
        self.run_main(self.source, "--mode", "other", status=2)

    def test_errors(self):
        path = self.folder / "out.json"

        def fails(message, *argv):
            out, err = self.run_main(*argv, status=1)
            self.assertEqual(out, "")
            self.assertIn("atlas: error: ", err)
            self.assertIn(message, err)
            self.assertFalse(path.exists())

        fails("not a file", self.source, "--out", path)
        fails("not a file", self.folder, "--out", path)
        self.source.write_text("pie\n", encoding="utf-8")
        fails("line 1: expected 'flowchart'", self.source, "--out", path)
        self.source.write_bytes(b"graph LR\na[\xff]")
        fails("is not UTF-8 text", self.source, "--out", path)
        self.source.write_text(ARCH, encoding="utf-8")
        fails("--out must not be empty", self.source, "--out", "")


if __name__ == "__main__":
    unittest.main()
