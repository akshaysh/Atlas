import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from dataclasses import fields, replace
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas.cli import main  # noqa: E402
from repo_atlas.design import (  # noqa: E402
    BUILTIN_PRESETS,
    ColorTokens,
    load_profile,
    render_tokens_css,
)
from repo_atlas.map_view import render_map  # noqa: E402
from repo_atlas.models import Dependency, Flow, Module, ParseError, RepoGraph  # noqa: E402
from repo_atlas.render import (  # noqa: E402
    render_architecture_mermaid,
    render_dependency_mermaid,
    render_flow_mermaid,
    render_html,
    render_markdown,
)
from repo_atlas.system_map import build_map  # noqa: E402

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
        self.assertEqual(sum(tag == "pre" for tag, _ in parsed.tags), 2)

    def test_the_map_is_the_first_tab(self):
        document = render_html(sample_graph())
        self.assertEqual(re.findall(r'role="tab" [^>]*>([^<]*)<', document),
                         ["System map", "Request Flow", "Module Dependencies", "Details"])
        self.assertIn(render_map(build_map(sample_graph())), document)
        opened = build_map(sample_graph(), detail="standard")
        self.assertIn(render_map(opened), render_html(sample_graph(), system_map=opened))
        self.assertIn("## Architecture", render_markdown(sample_graph()))


def drawings(document):
    """The report's SVG diagrams, parsed: flow, dependencies."""
    return [ElementTree.fromstring(svg)
            for svg in re.findall(r'<div class="diagram">\s*(<svg.*?</svg>)', document, re.DOTALL)]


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
        flow, dependencies = drawings(render_html(sample_graph()))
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
        svg = drawings(render_html(graph))[1]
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
        self.assertEqual(len(drawn_edges(drawings(render_html(graph))[1])), 1500)

    def test_hostile_and_empty_drawings_are_well_formed(self):
        for graph in (hostile_graph(), RepoGraph(repo_root="/tmp/empty")):
            self.assertEqual(len(drawings(render_html(graph))), 2)


def dense_graph():
    names = [f"pkg{i % 3}.module_{i}" for i in range(12)]
    pairs = [(s, t) for i, s in enumerate(names) for j, t in enumerate(names)
             if (i * 5 + j * 3) % 7 == 0]
    return RepoGraph(
        repo_root="/tmp/dense",
        modules=tuple(Module(n, f"{n}.py", n[:4], ("service", "model")[i % 2])
                      for i, n in enumerate(names)),
        dependencies=tuple(Dependency(s, t) for s, t in pairs),
        cycles=(tuple(names[:4]),),
        flows=tuple(Flow("http_route", "GET /" + "x" * i, n, n, (n, n))
                    for i, n in enumerate(names)))


class TestDesign(unittest.TestCase):
    def test_tokens_are_the_only_colors(self):
        for profile in BUILTIN_PRESETS.values():
            document = render_html(sample_graph(), profile=profile)
            css = re.search(r"<style>(.*?)</style>", document, re.DOTALL)[1]
            tokens = render_tokens_css(profile)
            self.assertIn(tokens, css)
            css = css.replace(tokens, "")
            self.assertNotRegex(css, r"#[0-9a-fA-F]{3}|rgba?\(|hsla?\(")
            for name in ("paper", "paper-alt", "ink", "muted", "rule", "accent",
                         "accent-tint", "danger", "danger-tint", "font-display",
                         "font-body", "font-mono"):
                self.assertIn(f"var(--{name})", css)
            for name in re.findall(r"var\((--[\w-]+)\)", css):
                self.assertIn(f"{name}: ", tokens)
            self.assertNotRegex(document, r"(?i)shadow|filter|gradient")

    def test_default_profile(self):
        graph = sample_graph()
        self.assertEqual(render_html(graph), render_html(graph, profile=load_profile()))

    def test_theme_toggle(self):
        document = render_html(sample_graph())
        toggles = [a for t, a in Tags(document).tags if a.get("id") == "theme-toggle"]
        self.assertEqual(len(toggles), 1)
        self.assertIn("setAttribute('data-theme'", document)

    def test_geometry_is_on_the_grid(self):
        base = load_profile()
        for unit in (1, 4, 5, 8, 24, 40):
            profile = replace(base, layout=replace(base.layout, grid_unit=unit))
            for graph in (sample_graph(), dense_graph(), RepoGraph(repo_root="/tmp/x")):
                for svg in drawings(render_html(graph, profile=profile)):
                    for element in svg.iter():
                        for key in ("x", "y", "width", "height", "rx", "d", "viewBox",
                                    "refX", "refY", "markerWidth", "markerHeight"):
                            for number in re.findall(r"[-\d.e+]+", element.get(key, "")):
                                self.assertEqual(int(number) % unit, 0, (key, number))
                                self.assertGreaterEqual(int(number), 0)

    def test_focal_and_cycle_nodes(self):
        flow, dependencies = drawings(render_html(dense_graph()))

        def classes(svg):
            return [g.get("class") for g in svg.iter("g")]

        self.assertEqual(classes(flow).count("node focal"), 12)
        self.assertEqual(classes(flow).count("node"), 24)
        self.assertEqual(classes(dependencies).count("node cycle"), 4)
        empty = render_html(RepoGraph(repo_root="/tmp/empty"))
        self.assertNotIn('class="node focal"', empty)

    def test_brand_text_is_escaped(self):
        base = load_profile()
        profile = replace(base, name='n"&lt', brand=replace(
            base.brand, label='A & B "x"', footer="&copy 'me'"))
        document = render_html(sample_graph(), profile=profile)
        for text in ("n&quot;&amp;lt", "A &amp; B &quot;x&quot;", "&amp;copy &#x27;me&#x27;"):
            self.assertIn(text, document)

    def test_mermaid_has_no_directives(self):
        for graph in (sample_graph(), hostile_graph(), dense_graph()):
            for render in (render_architecture_mermaid, render_flow_mermaid,
                           render_dependency_mermaid):
                source = render(graph)
                self.assertTrue(source.startswith("flowchart "))
                self.assertNotIn("%%", source)
        self.assertNotIn("%%", render_markdown(sample_graph()))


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

    def write_map_files(self):
        (self.repo / "other.py").write_text("import main\n", encoding="utf-8")
        for name, data in (
                (".atlas-areas.json", {"scope": ".", "areas": [
                    {"name": "Start here", "paths": ["main.py"]},
                    {"name": "The rest", "paths": ["other.py"]}]}),
                (".atlas-story.json", {"subject": "My system"})):
            (self.repo / name).write_text(json.dumps(data), encoding="utf-8")

    def test_map_files_and_options(self):
        base = [str(self.repo), "--out", str(self.out)]
        self.write_map_files()
        self.assertEqual(self.run_main(*base), (0, ""))
        overview = self.report()
        others = {name: (self.out / name).read_bytes() for name in ("graph.json", "report.md")}
        self.assertIn("My system", overview)
        self.assertNotIn('class="files"', overview)

        def listed(*options):
            self.assertEqual(self.run_main(*base, *options), (0, ""))
            for name, content in others.items():
                self.assertEqual((self.out / name).read_bytes(), content)
            return re.findall(r'class="path" title="([^"]*)"', self.report())

        self.assertEqual(listed("--detail", "overview"), [])
        self.assertEqual(self.report(), overview)
        self.assertEqual(listed("--detail", "standard"), ["main.py"])
        self.assertEqual(listed("--expand", "The rest"), ["other.py"])
        self.assertEqual(listed("--expand", "The rest", "--expand", "Start here"),
                         ["other.py", "main.py"])  # from the top of the map

    def test_invalid_map_input_fails_without_output(self):
        base = [str(self.repo), "--out", str(self.out)]
        self.write_map_files()
        for options, message in ((["--detail", "full"], "'full'.*overview, standard"),
                                 (["--expand", "Nope"], "'Nope'.*Start here, The rest")):
            status, errors = self.run_main(*base, *options)
            self.assertEqual(status, 1)
            self.assertRegex(errors, f"repo-atlas: error: .*{message}")
        for name in (".atlas-areas.json", ".atlas-story.json"):
            for content in ("{", '{"x": 1}'):
                with self.subTest(name=name, content=content):
                    self.write_map_files()
                    (self.repo / name).write_text(content, encoding="utf-8")
                    status, errors = self.run_main(*base)
                    self.assertEqual(status, 1)
                    self.assertIn(name, errors)
        self.assertFalse(self.out.exists())

    def write_profile(self, path, accent, **extra):
        path.write_text(json.dumps({"light": {"accent": accent}, **extra}), encoding="utf-8")

    def report(self):
        return (self.out / "report.html").read_text(encoding="utf-8")

    def test_design_selection(self):
        base = [str(self.repo), "--out", str(self.out)]
        self.assertEqual(self.run_main(*base, "--design", "cool-editorial")[0], 0)
        self.assertIn("--accent: #bf4520;", self.report())
        self.write_profile(self.repo / ".atlas-design.json", "#123456")
        self.assertEqual(self.run_main(*base)[0], 0)
        self.assertIn("--accent: #123456;", self.report())
        custom = self.root / "custom.json"
        self.write_profile(custom, "#abcdef")
        self.assertEqual(self.run_main(*base, "--design", str(custom))[0], 0)
        self.assertIn("--accent: #abcdef;", self.report())

    def test_default_design(self):
        self.assertEqual(self.run_main(str(self.repo), "--out", str(self.out)), (0, ""))
        self.assertIn(render_tokens_css(BUILTIN_PRESETS["yggdrasil"]), self.report())

    def test_faint_colors_give_a_warning(self):
        discovered = self.repo / ".atlas-design.json"
        self.write_profile(discovered, "#eeeeee")
        analyze = [str(self.repo), "--out", str(self.out)]
        export = ["export-style", "--out", str(self.out)]
        for argv in (analyze, [*analyze, "--design", str(discovered)],
                     [*export, "--design", str(discovered)]):
            with self.subTest(argv=argv):
                status, errors = self.run_main(*argv)
                self.assertEqual(status, 0)
                self.assertIn("repo-atlas: warning: light theme: accent (#eeeeee) on paper "
                              "(#f2f0e8)", errors)
                self.assertNotIn("dark theme", errors)
        # A preset is used as it is, even one with a faint accent.
        for argv in (analyze, export):
            for name in BUILTIN_PRESETS:
                self.assertEqual(self.run_main(*argv, "--design", name), (0, ""))

    def test_invalid_design_fails_without_output(self):
        base = [str(self.repo), "--out", str(self.out)]
        for design in ("missing", ""):
            for argv in (base, ["export-style", "--out", str(self.out)]):
                status, errors = self.run_main(*argv, "--design", design)
                self.assertEqual(status, 1)
                self.assertIn("repo-atlas: error:", errors)
        self.write_profile(self.repo / ".atlas-design.json", "red;}")
        self.assertEqual(self.run_main(*base)[0], 1)
        self.assertFalse(self.out.exists())

    def test_init_profile(self):
        path = self.root / "new" / "brand.json"
        self.assertEqual(self.run_main(
            "init-profile", str(path), "--name", "Acme", "--extends", "cool-editorial"),
            (0, ""))
        profile = load_profile(path)
        self.assertEqual((profile.name, profile.extends), ("Acme", "cool-editorial"))
        plain = self.root / "plain.json"
        self.assertEqual(self.run_main("init-profile", str(plain)), (0, ""))
        self.assertEqual(load_profile(plain).extends, "yggdrasil")
        before = path.read_bytes()
        status, errors = self.run_main("init-profile", str(path))
        self.assertEqual(status, 1)
        self.assertIn("already exists", errors)
        self.assertEqual(path.read_bytes(), before)
        # A parent path is relative to the new file.
        child = path.with_name("child.json")
        self.assertEqual(self.run_main(
            "init-profile", str(child), "--extends", "brand.json")[0], 0)
        self.assertEqual(load_profile(child).light, profile.light)

    def test_init_profile_in_a_directory_is_discovered(self):
        self.assertEqual(self.run_main("init-profile", str(self.repo), "--name", "Acme")[0], 0)
        self.assertEqual(self.run_main(str(self.repo), "--out", str(self.out))[0], 0)
        self.assertIn("<strong>Acme</strong>", self.report())

    def test_init_profile_rejects_invalid_input(self):
        path = self.root / "bad" / "p.json"
        for argv in ([""], [str(path), "--name", "<b>"], [str(path), "--extends", "typo"],
                     [str(path), "--extends", ""], []):
            status, errors = self.run_main("init-profile", *argv)
            self.assertNotEqual(status, 0)
            self.assertIn("error", errors)
        self.assertFalse(path.parent.exists())

    def test_export_style(self):
        parent, child = self.root / "parent.json", self.root / "child.json"
        self.write_profile(parent, "#123456")
        self.write_profile(child, "#654321", extends="parent.json", name="child")
        for spec in (*BUILTIN_PRESETS, str(parent), str(child)):
            with self.subTest(spec=spec):
                status, errors = self.run_main(
                    "export-style", "--out", str(self.out), "--design", spec)
                self.assertEqual((status, errors), (0, ""))
                profile = load_profile(spec)
                self.assertEqual((self.out / "tokens.css").read_text(encoding="utf-8"),
                                 render_tokens_css(profile))
                self.assertIn("# Design Contract",
                              (self.out / "STYLE-GUIDE.md").read_text(encoding="utf-8"))
                # The export stands alone, without the profile's parents.
                exported = load_profile(self.out / "profile.json")
                self.assertEqual(replace(exported, extends=None),
                                 replace(profile.filled(), extends=None))
                self.assertEqual(render_tokens_css(exported), render_tokens_css(profile))
                data = json.loads((self.out / "profile.json").read_text(encoding="utf-8"))
                for theme in ("light", "dark"):
                    self.assertEqual(set(data[theme]),
                                     {field.name for field in fields(ColorTokens)})
        self.assertEqual(self.run_main("export-style")[0], 2)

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
