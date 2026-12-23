import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas.cli import main  # noqa: E402
from repo_atlas.models import Dependency, Flow, Module, ParseError, RepoGraph  # noqa: E402
from repo_atlas.render import (  # noqa: E402
    render_architecture_mermaid,
    render_dependency_mermaid,
    render_flow_mermaid,
    render_html,
    render_markdown,
)

HOSTILE = '<script>alert("x")</script> `%%{init}%%`\n```'


def sample_graph():
    return RepoGraph(
        repo_root="/tmp/demo",
        modules=(
            Module("app.api", "app/api.py", "app", "controller"),
            Module("app.end", "app/end.py", "app", "service"),
            Module("app_end", "app_end.py", "", "other"),
        ),
        dependencies=(
            Dependency("app.api", "app.end"),
            Dependency("app.end", "app.api"),
            Dependency("app_end", "app.api"),
        ),
        cycles=(("app.api", "app.end"),),
        flows=(Flow("http_route", "GET /u/<id>", "app.api", "app.api:get",
                    ("app.api:get", "app.end:load")),),
        parse_errors=(ParseError("bad.py", "SyntaxError: <oops>"),),
    )


def hostile_graph():
    return RepoGraph(
        repo_root=f"/tmp/{HOSTILE}",
        modules=(Module(HOSTILE, "x.py", HOSTILE, "other"),),
        cycles=((HOSTILE,),),
        flows=(Flow("http_route", HOSTILE, HOSTILE, HOSTILE, (HOSTILE,)),),
        parse_errors=(ParseError(HOSTILE, HOSTILE),),
    )


def node_ids(source):
    return re.findall(r'^\s*(?:subgraph )?([^\s\[\(]+)\(?\["', source, re.MULTILINE)


class Tags(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.tags = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class TestMermaid(unittest.TestCase):
    def test_headers_and_structure(self):
        graph = sample_graph()
        architecture = render_architecture_mermaid(graph)
        self.assertTrue(architecture.startswith("flowchart TD\n"))
        self.assertEqual(architecture.count("subgraph "), 5)  # 2 packages, 3 layers
        self.assertEqual(len(re.findall(r"^\s*end$", architecture, re.MULTILINE)), 5)
        self.assertIn("l_app_controller --> l_app_service", architecture)
        flow = render_flow_mermaid(graph)
        self.assertTrue(flow.startswith("flowchart LR\n"))
        self.assertIn('f0(["GET /u/#lt;id#gt;"])', flow)
        self.assertIn("f0 --> f0_0", flow)
        self.assertIn("f0_0 --> f0_1", flow)
        self.assertTrue(render_dependency_mermaid(graph).startswith("flowchart LR\n"))

    def test_ids_are_sanitized_and_distinct(self):
        for graph in (sample_graph(), hostile_graph()):
            for render in (render_architecture_mermaid, render_flow_mermaid,
                           render_dependency_mermaid):
                ids = node_ids(render(graph))
                self.assertTrue(ids)
                self.assertEqual(len(ids), len(set(ids)))
                for node in ids:
                    self.assertRegex(node, r"\A[A-Za-z0-9_]+\Z")

    def test_cycle_highlighting(self):
        source = render_dependency_mermaid(sample_graph())
        self.assertIn("m_app_api ==>|cycle| m_app_end", source)
        self.assertIn("m_app_end ==>|cycle| m_app_api", source)
        self.assertIn("m_app_end_2 --> m_app_api", source)  # app_end clashes with app.end
        self.assertIn("class m_app_api,m_app_end cycle", source)
        self.assertIn("linkStyle 0,1 ", source)

    def test_labels_cannot_break_out(self):
        for render in (render_architecture_mermaid, render_flow_mermaid,
                       render_dependency_mermaid):
            source = render(hostile_graph())
            for forbidden in ("<script", "`", "%%", 'alert("'):
                self.assertNotIn(forbidden, source)

    def test_empty_graph(self):
        graph = RepoGraph(repo_root="/tmp/empty")
        self.assertIn("No routes or CLI entrypoints detected", render_flow_mermaid(graph))
        for render in (render_architecture_mermaid, render_dependency_mermaid):
            self.assertEqual(len(node_ids(render(graph))), 1)


class TestReports(unittest.TestCase):
    def test_markdown_metrics_and_blocks(self):
        text = render_markdown(sample_graph())
        for row in ("| modules | 3 |", "| deps | 3 |", "| cycles | 1 |",
                    "| entrypoints | 1 |", "| parse_errors | 1 |"):
            self.assertIn(row, text)
        self.assertEqual(text.count("```mermaid\n"), 3)

    def test_markdown_escapes_content(self):
        text = render_markdown(hostile_graph())
        self.assertNotIn("<script", text)
        self.assertEqual(len(re.findall(r"^```", text, re.MULTILINE)), 6)

    def test_html_is_tabbed_and_escaped(self):
        document = render_html(hostile_graph())
        self.assertTrue(document.startswith("<!DOCTYPE html>"))
        self.assertNotIn("<script>alert", document)
        self.assertIn("&lt;script&gt;alert", document)
        parsed = Tags(document)
        self.assertEqual(sum(tag == "script" for tag, _ in parsed.tags), 1)
        self.assertEqual(sum(a.get("role") == "tab" for _, a in parsed.tags), 4)
        self.assertEqual(sum(a.get("role") == "tabpanel" for _, a in parsed.tags), 4)
        self.assertEqual(sum(tag == "pre" for tag, _ in parsed.tags), 3)


def drawings(document):
    """The report's SVG diagrams, parsed: architecture, flow, dependencies."""
    return [ElementTree.fromstring(svg)
            for svg in re.findall(r"<svg.*?</svg>", document, re.DOTALL)]


def drawn_nodes(svg):
    return {g.get("data-id"): g.find("text").text for g in svg.iter("g")}


def drawn_edges(svg):
    return {(p.get("data-from"), p.get("data-to")): p.get("class")
            for p in svg.iter("path") if p.get("data-from")}


class TestDiagramDrawings(unittest.TestCase):
    def test_report_needs_no_external_resources(self):
        for graph in (sample_graph(), RepoGraph(repo_root="/tmp/empty")):
            document = render_html(graph)
            for tag, attrs in Tags(document).tags:
                self.assertNotIn(tag, ("link", "img", "iframe", "object"))
                self.assertFalse({"src", "href"} & set(attrs), (tag, attrs))
            self.assertNotRegex(document, r"https?:|@import|url\((?!#)")

    def test_diagrams_are_drawn_without_script(self):
        architecture, flow, dependencies = drawings(render_html(sample_graph()))
        self.assertEqual(sorted(drawn_nodes(architecture).values()),
                         ["app.api", "app.end", "app_end"])
        self.assertEqual(set(drawn_edges(architecture)), {
            ("l_app_controller", "l_app_service"), ("l_app_service", "l_app_controller"),
            ("l__other", "l_app_controller")})
        self.assertEqual(list(drawn_nodes(flow).values()),
                         ["GET /u/<id>", "app.api:get", "app.end:load"])
        self.assertEqual(set(drawn_edges(flow)), {("f0", "f0_0"), ("f0_0", "f0_1")})
        self.assertEqual(drawn_edges(dependencies), {
            ("m_app_api", "m_app_end"): "edge cycle",
            ("m_app_end", "m_app_api"): "edge cycle",
            ("m_app_end_2", "m_app_api"): "edge"})
        cyclic = {g.get("data-id") for g in dependencies.iter("g")
                  if g.get("class") == "node cycle"}
        self.assertEqual(cyclic, {"m_app_api", "m_app_end"})

    def test_dependency_boxes_do_not_overlap_and_edges_avoid_them(self):
        names = [f"m{i}" for i in range(8)]
        pairs = list(zip(names, names[1:])) + [
            ("m0", "m3"), ("m0", "m7"), ("m7", "m0"), ("m5", "m2"), ("m4", "m4")]
        graph = RepoGraph(
            repo_root="/tmp/x",
            modules=tuple(Module(n, f"{n}.py", "", "other") for n in [*names, "alone"]),
            dependencies=tuple(Dependency(s, t) for s, t in pairs))
        svg = drawings(render_html(graph))[2]
        self.assertEqual(len(drawn_edges(svg)), len(pairs))
        boxes = [[float(r.get(k)) for k in ("x", "y", "width", "height")]
                 for r in svg.iter("rect")]
        for i, (x, y, w, h) in enumerate(boxes):
            for x2, y2, w2, h2 in boxes[i + 1:]:
                self.assertFalse(x < x2 + w2 and x2 < x + w and y < y2 + h2 and y2 < y + h)
        # The straight runs of long edges cross columns without entering a box.
        for path in svg.iter("path"):
            for x, y in re.findall(r"L([\d.]+) ([\d.]+)", path.get("d") or ""):
                if path.get("data-from"):
                    self.assertFalse(any(top <= float(y) <= top + h
                                         and left < float(x) < left + w
                                         for left, top, w, h in boxes))

    def test_long_import_chain(self):
        names = [f"m{i:04}" for i in range(1500)]
        graph = RepoGraph(
            repo_root="/tmp/x",
            dependencies=tuple(map(Dependency, names, names[1:] + names[:1])))
        self.assertEqual(len(drawn_edges(drawings(render_html(graph))[2])), 1500)

    def test_hostile_and_empty_drawings_are_well_formed(self):
        for graph in (hostile_graph(), RepoGraph(repo_root="/tmp/empty")):
            self.assertEqual(len(drawings(render_html(graph))), 3)


class TestCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "main.py").write_text(
            "def work():\n    pass\n\ndef main():\n    work()\n", encoding="utf-8")
        self.out = self.root / "out" / "nested"

    def run_main(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(list(argv))
        return status, stderr.getvalue()

    def test_writes_all_reports(self):
        status, errors = self.run_main(str(self.repo), "--out", str(self.out))
        self.assertEqual((status, errors), (0, ""))
        graph = json.loads((self.out / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(graph["flows"][0]["steps"], ["main:main", "main:work"])
        self.assertIn("```mermaid", (self.out / "report.md").read_text(encoding="utf-8"))
        self.assertIn("<!DOCTYPE html>",
                      (self.out / "report.html").read_text(encoding="utf-8"))

    def test_max_depth(self):
        status, _ = self.run_main(str(self.repo), "--out", str(self.out), "--max-depth", "0")
        self.assertEqual(status, 0)
        graph = json.loads((self.out / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(graph["flows"][0]["steps"], ["main:main"])

    def test_surrogate_in_route_does_not_crash(self):
        (self.repo / "web.py").write_text(
            '@app.get("/\\ud800")\ndef handler():\n    pass\n', encoding="utf-8")
        status, _ = self.run_main(str(self.repo), "--out", str(self.out))
        self.assertEqual(status, 0)

    def test_invalid_input_fails_without_output(self):
        cases = [
            [str(self.root / "missing"), "--out", str(self.out)],
            [str(self.repo / "main.py"), "--out", str(self.out)],
            ["", "--out", str(self.out)],
            [str(self.repo), "--out", ""],
            [str(self.repo), "--out", str(self.out), "--max-depth", "-1"],
            [str(self.repo)],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                status, errors = self.run_main(*argv)
                self.assertNotEqual(status, 0)
                self.assertIn("error", errors)
                self.assertFalse(self.out.exists())

    def test_unwritable_output(self):
        status, errors = self.run_main(str(self.repo), "--out", str(self.repo / "main.py"))
        self.assertEqual(status, 1)
        self.assertIn("repo-atlas: error:", errors)

    def test_python_dash_m(self):
        env = {**os.environ, "PYTHONPATH": _SRC}

        def run(target):
            return subprocess.run(
                [sys.executable, "-m", "repo_atlas", str(target), "--out", str(self.out)],
                capture_output=True, text=True, env=env, cwd=self.root)

        missing = run(self.root / "missing")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("target is not a directory", missing.stderr)
        self.assertEqual(run(self.repo).returncode, 0)
        for name in ("graph.json", "report.md", "report.html"):
            self.assertTrue((self.out / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
