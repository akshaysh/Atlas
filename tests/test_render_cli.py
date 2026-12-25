import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from dataclasses import fields, replace
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from atlas import __version__
from atlas.analysis.models import Dependency, Flow, Module, ParseError, RepoGraph
from atlas.analysis.system_map import build_map
from atlas.cli import main
from atlas.output.design import (
    BUILTIN_PRESETS,
    ColorTokens,
    load_profile,
    render_tokens_css,
)
from atlas.output.html_report import render_html
from atlas.output.map_view import render_map
from atlas.output.markdown import (
    render_architecture_mermaid,
    render_dependency_mermaid,
    render_flow_mermaid,
    render_markdown,
)
from atlas.output.reports import build_atlas
from atlas.output.style_lint import lint_artifact
from atlas.project.brief import AtlasBrief, load_brief
from atlas.project.session import (
    AtlasSession,
    SessionOverrides,
    load_session,
)
from tests.helpers import NO_CONFIG_NOTICE, ROOT, TempDirCase, run_cli, write_files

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
        flows=(
            Flow(
                "http_route",
                "GET /u/<id>",
                "app.api",
                "app.api:get",
                ("app.api:get", "app.end:load"),
            ),
        ),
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


ALL_TABS = ["Architecture", "Flow", "Code Map", "Areas", "Health", "Index"]
EXECUTIVE_TABS = ["Architecture", "Flow", "Health"]


def tab_names(document):
    return re.findall(r'role="tab" [^>]*>([^<]*)<', document)


def panel(document, key):
    return re.search(
        rf'<section role="tabpanel" id="panel-{key}".*?' r'(?=<section role="tabpanel"|</main>)',
        document,
        re.DOTALL,
    )[0]


def title_of(document):
    return re.search(r'<h1 title="[^"]*">([^<]*)</h1>', document)[1]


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
            for render in (
                render_architecture_mermaid,
                render_flow_mermaid,
                render_dependency_mermaid,
            ):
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
        for render in (render_architecture_mermaid, render_flow_mermaid, render_dependency_mermaid):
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
        for row in (
            "| modules | 3 |",
            "| deps | 3 |",
            "| cycles | 1 |",
            "| entrypoints | 1 |",
            "| parse_errors | 1 |",
        ):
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
        self.assertEqual(sum(a.get("role") == "tab" for _, a in parsed.tags), 6)
        self.assertEqual(sum(a.get("role") == "tabpanel" for _, a in parsed.tags), 6)

    def test_six_tabs_and_the_architecture_is_first(self):
        document = render_html(sample_graph())
        self.assertEqual(tab_names(document), ALL_TABS)
        tabs = [a for _, a in Tags(document).tags if a.get("role") == "tab"]
        self.assertEqual(
            [(a["id"], a["aria-controls"]) for a in tabs],
            [
                (f"tab-{key}", f"panel-{key}")
                for key in ("arch", "route", "map", "areas", "health", "index")
            ],
        )
        self.assertEqual([a["aria-selected"] for a in tabs], ["true"] + ["false"] * 5)
        self.assertIn('data-start="tab-arch"', document)
        # The separator stands between the overview and the pages for developers.
        before, _, after = document.partition('<span class="tab-gap"')
        self.assertEqual((before.count('role="tab" '), after.count('role="tab" ')), (2, 4))

    def test_the_code_map_is_compact(self):
        for detail in ("overview", "standard"):
            system_map = build_map(sample_graph(), detail=detail)
            document = render_html(sample_graph(), system_map=system_map)
            self.assertIn(render_map(system_map, compact=True), panel(document, "map"))
        self.assertIn("## Architecture", render_markdown(sample_graph()))


class TestStandalone(unittest.TestCase):
    def test_report_needs_no_external_resources(self):
        for graph in (sample_graph(), RepoGraph(repo_root="/tmp/empty")):
            document = render_html(graph)
            for tag, attrs in Tags(document).tags:
                self.assertNotIn(tag, ("link", "img", "iframe", "object"))
                self.assertFalse({"src", "href"} & set(attrs), (tag, attrs))
            self.assertNotRegex(document, r"https?:|@import|url\((?!#)")


def dense_graph():
    names = [f"pkg{i % 3}.module_{i}" for i in range(12)]
    pairs = [
        (s, t) for i, s in enumerate(names) for j, t in enumerate(names) if (i * 5 + j * 3) % 7 == 0
    ]
    return RepoGraph(
        repo_root="/tmp/dense",
        modules=tuple(
            Module(n, f"{n}.py", n[:4], ("service", "model")[i % 2]) for i, n in enumerate(names)
        ),
        dependencies=tuple(Dependency(s, t) for s, t in pairs),
        cycles=(tuple(names[:4]),),
        flows=tuple(
            Flow("http_route", "GET /" + "x" * i, n, n, (n, n)) for i, n in enumerate(names)
        ),
    )


DEMO = {
    "pkg/__init__.py": "",
    "pkg/cli.py": (
        '"""Command line."""\nfrom pkg.core import run\n'
        "def main():\n    run.go()\nif __name__ == '__main__':\n    main()\n"
    ),
    "pkg/core/__init__.py": '"""Does the <b>work</b>."""\n',
    "pkg/core/run.py": "from pkg.store import disk\ndef go():\n    disk.save()\n",
    "pkg/core/extra.py": "VALUE = 1\n",
    "pkg/store/disk.py": '"""Writes files."""\ndef save():\n    pass\n' + "\n" * 400,
    "pkg/store/broken.py": "def oops(:\n",
    "tests/test_run.py": "from pkg.core import run\n",
}


BLUEPRINT = {
    "nodes": [
        {"id": "a", "title": "Front door", "area": "core"},
        {"id": "b", "title": "Cellar", "area": "nowhere"},
    ],
    "edges": [{"source": "a", "target": "b"}],
    "flow": {
        "nodes": [
            {"id": "x", "label": "Knock", "kind": "start", "area": "core"},
            {"id": "y", "label": "Enter", "kind": "end", "area": "nowhere"},
        ],
        "edges": [{"source": "x", "target": "y", "kind": "happy"}],
    },
}


def make_layers():
    """Three files, of which the first also skips a level."""
    return RepoGraph(
        "/tmp/layers",
        modules=tuple(Module(name, f"{name}.py", "", "other") for name in "abc"),
        dependencies=(Dependency("a", "b"), Dependency("a", "c"), Dependency("b", "c")),
    )


class DemoCase(TempDirCase):
    """A small repository in ``self.repo``."""

    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        write_files(self.repo, DEMO)

    def write(self, name, data):
        (self.repo / name).write_text(json.dumps(data), encoding="utf-8")

    def html(self, **options):
        return build_atlas(self.repo, **options)["report.html"]

    def session(self, brief=None, **overrides):
        return AtlasSession(
            "s", str(self.repo), brief or AtlasBrief(), SessionOverrides(**overrides)
        )


class TestViewer(DemoCase):
    def test_quiet_top_bar(self):
        document = self.html(profile=BUILTIN_PRESETS["parchment"])
        bar = re.search(r'<header class="topbar">.*?</header>', document, re.DOTALL)[0]
        self.assertIn('role="tablist"', bar)
        self.assertIn('id="theme-toggle"', bar)
        self.assertNotIn("Atlas", document)
        self.assertNotIn("parchment", document)
        self.assertNotIn('class="badge', document)
        self.assertNotIn('class="subtitle"', document)  # there is nothing to say
        self.assertRegex(document, r"\.topbar \{[^}]*height: 52px;")

    def test_title_and_subtitle(self):
        self.assertEqual(title_of(self.html()), "pkg")  # of the map
        (self.repo / "pyproject.toml").write_text(
            '[project]\nname = "my <tool>"\n', encoding="utf-8"
        )
        self.write(".atlas-story.json", {"subject": "Told", "sentence": "What it is for."})
        document = self.html()
        self.assertEqual(title_of(document), "my &lt;tool&gt;")
        self.assertIn("<title>my &lt;tool&gt;</title>", document)
        self.assertIn('<p class="subtitle" title="What it is for.">What it is for.</p>', document)
        base = load_profile()
        brand = replace(base, brand=replace(base.brand, label="Acme", subtitle="Makes things"))
        document = self.html(profile=brand)
        self.assertEqual(title_of(document), "Acme")
        self.assertIn(">Makes things</p>", document)

    def test_an_unusable_pyproject_gives_no_title(self):
        for content in (
            b"[project",
            b"\xff",
            b"project = 1",
            b"[project]\nname = 1",
            b"[project]\nname = ' '",
            b"[tool.x]\ny = 1",
            b"#" * 300_000,
        ):
            with self.subTest(content[:20]):
                (self.repo / "pyproject.toml").write_bytes(content)
                self.assertEqual(title_of(self.html()), "pkg")

    def test_a_source_folder_is_not_the_title(self):
        graph = RepoGraph(
            "/tmp/no-such-repo", modules=(Module("src.a", "src/a.py", "src", "other"),)
        )
        self.assertEqual(build_map(graph).title, "src")
        self.assertEqual(title_of(render_html(graph)), "no-such-repo")

    def test_facts_and_scope(self):
        document = self.html()
        self.assertEqual(
            re.findall(r'<p class="facts"[^>]*>(.*?)</p>', document),
            ["3 areas · 6 files · 415 lines · 0 tangles"],
        )
        self.assertIn('id="facts"', panel(document, "map"))
        self.assertIn("scope: package<", panel(document, "health"))
        self.assertIn(
            "scope: full-repo · 2 more files outside the map",
            panel(self.html(brief=AtlasBrief(scope="full-repo")), "health"),
        )

    def test_diagrams_fit_the_viewport(self):
        document = self.html()
        self.assertIn(
            ".stage .diagram-svg { width: 100%; height: auto; max-height: 74vh; }", document
        )
        for key in ("arch", "route"):
            tags = [a.get("class") for _, a in Tags(panel(document, key)).tags]
            self.assertEqual((tags.count("canvas-card"), tags.count("diagram-svg")), (1, 1))
        for key in ("arch", "route", "map"):
            content = panel(document, key)
            self.assertIn('<div class="canvas-card">', content)
            self.assertIn(f'<pattern id="dots-{key}"', content)

    def test_the_map_shrinks_with_its_frame(self):
        text = panel(self.html(), "map")
        self.assertIn("container-type: inline-size", text)
        steps = [
            (int(width), float(zoom))
            for width, zoom in re.findall(
                r"@container \(max-width: (\d+)px\) \{ \.map-frame \.canvas \{ zoom: ([\d.]+);",
                text,
            )
        ]
        self.assertEqual(steps, sorted(steps, reverse=True))
        self.assertEqual(steps[0][0], 1439)
        # Each step fits down to where the next one takes over.
        for (_, zoom), (narrower, _) in zip(steps, steps[1:], strict=False):
            self.assertLessEqual(round(1440 * zoom), narrower + 1)

    def test_the_map_has_a_short_legend(self):
        document = render_html(sample_graph())
        text = panel(document, "map")
        for name in ("eyebrow", "totals", "title"):
            self.assertRegex(text, rf"\.map-frame \.{name}\b[^{{}}]*\{{ display: none; \}}")
        self.assertRegex(text, r"\.map-frame \.system-map \.legend \{ display: none; \}")
        legend = re.search(r'<div class="map-legend">.*?</div>', text)[0]
        self.assertEqual(
            re.sub(r"<[^>]*>", " ", legend).split(),
            "Legend Depends on More imports Tangled".split(),
        )
        self.assertIn(
            "<summary>Not drawn</summary>\n<ul><li>Outside the map: 1 file</li></ul>", text
        )
        everything = RepoGraph(
            "/tmp/two",
            modules=make_layers().modules[:2],
            dependencies=make_layers().dependencies[:1],
        )
        self.assertNotIn('<details class="undrawn">', panel(render_html(everything), "map"))
        text = panel(render_html(make_layers()), "map")
        self.assertIn('<details class="undrawn"><summary>Not drawn: 1 connection</summary>', text)
        self.assertIn("<li>a.py to c.py (1)</li>", text)

    def test_an_empty_map(self):
        text = panel(render_html(RepoGraph("/tmp/empty")), "map")
        self.assertIn('class="at sentence empty"', text)
        self.assertNotIn('<div class="map-legend">', text)

    def test_every_card_opens_an_area(self):
        document = self.html()
        tags = Tags(document).tags
        names = {"Entry points", "core", "store"}
        for key in ("arch", "route", "map"):
            cards = [a for _, a in Tags(panel(document, key)).tags if "data-area" in a]
            self.assertEqual({a["data-area"] for a in cards}, names)
            self.assertEqual({(a["tabindex"], a["role"]) for a in cards}, {("0", "button")})
        self.assertIn("closest('[data-area], [data-goto]')", document)
        self.assertIn("getElementById('tab-areas')", document)
        self.assertEqual({a["data-region"] for _, a in tags if "data-region" in a}, names)
        self.assertEqual({a["value"] for tag, a in tags if tag == "option"}, names)
        self.assertLessEqual({a["data-goto"] for _, a in tags if "data-goto" in a}, names)

    def test_hints_only_for_areas_without_a_role(self):
        cards = panel(self.html(), "map")
        self.assertEqual(
            re.findall(r'<p class="role hint" title="([^"]*)"', cards),
            ["Command line.", "Does the &lt;b&gt;work&lt;/b&gt;.", "disk.py: Writes files."],
        )
        self.write(".atlas-story.json", {"areas": [{"name": "core", "role": "Thinks"}]})
        cards = panel(self.html(), "map")
        self.assertIn('<p class="role" title="Thinks">', cards)
        self.assertNotIn("Does the", cards)

    def test_hints_are_short_and_plain(self):
        for doc, hint in (
            ("Draws a :class:`Map` with ``ast``.", "Draws a Map with ast."),
            ("word " * 20, "word " * 13 + "word…"),
        ):
            graph = RepoGraph("/tmp/x", modules=(Module("a", "a.py", "", "other", doc=doc),))
            self.assertIn(f'<p class="role hint" title="{hint}">{hint}</p>', render_html(graph))

    def test_main_route(self):
        route = panel(self.html(), "route")
        self.assertEqual(
            re.findall(r'data-area="([^"]*)"', route), ["Entry points", "core", "store"]
        )
        self.assertIn("Does the &lt;b&gt;work&lt;/b&gt;.", route)  # a hint says what it is
        self.write(
            ".atlas-story.json",
            {
                "main_route": [
                    {"label": "Check <it>", "detail": "Valid?", "stop": "Refused"},
                    {"label": "Build", "loop": "Check"},
                ]
            },
        )
        route = panel(self.html(), "route")
        for text in ("Check &lt;it&gt;", "Valid?", ">Refused<", "can go back to “Check”"):
            self.assertIn(text, route)
        self.assertFalse(any("data-area" in a for _, a in Tags(route).tags))

    def test_all_entrypoints_are_listed(self):
        (self.repo / "pkg/web.py").write_text(
            "@app.get('/x')\ndef x():\n    pass\n", encoding="utf-8"
        )
        for audience, opened in (("architect", ""), ("maintainer", " open")):
            route = panel(self.html(brief=AtlasBrief(audience=audience)), "route")
            self.assertIn(f'<details class="card-box"{opened}><summary>All entrypoints (2)<', route)

    def test_a_story_route_is_the_main_route(self):
        self.write(
            ".atlas-story.json",
            {
                "routes": [
                    {
                        "title": "A run",
                        "steps": [
                            {
                                "name": "Check",
                                "role": "Valid?",
                                "evidence": ["x"],
                                "can_end_as": "Refused",
                            },
                            {"name": "Build"},
                        ],
                        "goes_back": [{"from": "Build", "to": "Check"}],
                    }
                ]
            },
        )
        route = panel(self.html(), "route")
        for text in ("Valid?", ">Refused<", "From Build to Check: Loop"):
            self.assertIn(text, route)

    def test_region(self):
        region = re.search(r'<article data-region="core">.*?</article>', self.html(), re.DOTALL)[0]
        uses, files, needs = (
            region.partition(f"<h3>{name}</h3>")[2].partition("</div>")[0]
            for name in ("Who uses it", "Files", "What it needs")
        )
        self.assertIn('data-goto="Entry points"', uses)
        self.assertIn("pkg/core/run.py", files)
        self.assertIn("3 lines", files)
        self.assertIn('data-goto="store"', needs)
        self.assertEqual(region.count('<div class="card-box"><h3>'), 3)
        self.assertRegex(self.html(), r"\.card-box \{[^}]*background: var\(--surface\);")

    def test_health(self):
        health = panel(self.html(), "health")
        self.assertEqual(
            re.findall(r"<h2>([^<]*)</h2>", health),
            ["Tangles (0)", "Unreadable files (1)", "Large files (1)", "Apparently unused (3)"],
        )
        for path in ("pkg/store/broken.py", "pkg/store/disk.py", "pkg/core/extra.py"):
            self.assertIn(path, health)

        def chips(text):
            return re.findall(r'<li class="(chip[^"]*)"><strong>(\d+)</strong>([^<]*)</li>', text)

        self.assertEqual(
            chips(health),
            [
                ("chip", "0", "Tangles"),
                ("chip alert", "1", "Unreadable"),
                ("chip", "1", "Large files"),
                ("chip", "3", "Apparently unused"),
            ],
        )
        self.assertEqual(health.count('<section class="card-box">'), 4)
        self.assertIn('<td class="num">403</td>', health)
        health = panel(render_html(sample_graph()), "health")
        self.assertIn("Tangles (2)", health)  # of areas and of files
        self.assertEqual(chips(health)[0], ("chip alert", "2", "Tangles"))

    def test_index(self):
        for scope, checked in (("package", False), ("area:core", False), ("full-repo", True)):
            document = self.html(brief=AtlasBrief(scope=scope))
            tags = Tags(panel(document, "index")).tags
            (box,) = (a for _, a in tags if a.get("type") == "checkbox")
            self.assertEqual("checked" in box, checked)
            self.assertEqual(sum(a.get("type") == "search" for _, a in tags), 1)
            rows = {
                a["data-search"].split()[0]: "data-test" in a for _, a in tags if "data-search" in a
            }
            self.assertEqual(rows, {path: path.startswith("tests/") for path in DEMO})
            index = panel(document, "index")
            self.assertRegex(index, r'^<section[^>]*>\n<div class="card-box">')
            self.assertIn('id="index-count" role="status"', index)
            self.assertIn("Include tests &amp; docs", index)
            self.assertEqual(index.count('<td class="num">'), 3 * len(DEMO))
        self.assertIn("' files shown'", document)
        self.assertIn("font-variant-numeric: tabular-nums", document)

    def test_audiences(self):
        pages = {
            name: self.html(brief=AtlasBrief(audience=name))
            for name in ("executive", "architect", "maintainer")
        }
        self.assertEqual(pages["architect"], self.html())
        self.assertEqual(tab_names(pages["executive"]), EXECUTIVE_TABS)
        for key in ("map", "areas", "index"):
            self.assertNotIn(f'id="tab-{key}"', pages["executive"])
            self.assertNotIn(f'id="panel-{key}"', pages["executive"])
        # Nothing looks as if it led to a tab that is not there.
        self.assertFalse(
            any({"data-area", "data-goto"} & set(a) for _, a in Tags(pages["executive"]).tags)
        )
        for name in ("architect", "maintainer"):
            self.assertEqual(tab_names(pages[name]), ALL_TABS)
        listed = '<span class="path">pkg/core/run.py</span> <span class="count">3 lines</span>'
        self.assertIn(listed, panel(pages["architect"], "areas"))
        importer = '1: <span class="path">pkg.core.run</span>'
        self.assertNotIn(importer, panel(pages["architect"], "index"))
        self.assertIn(importer, panel(pages["maintainer"], "index"))

    def test_the_scope_can_be_an_area(self):
        self.assertIn('data-start="tab-arch"', self.html())
        self.assertIn(
            'data-start="tab-arch"',
            self.html(brief=AtlasBrief(audience="executive", scope="area:store")),
        )
        document = self.html(brief=AtlasBrief(scope="area:store"))
        self.assertIn('data-start="tab-areas"', document)
        self.assertIn('<option value="store" selected>', document)
        with self.assertRaisesRegex(ValueError, "'nope'.*core, store"):
            self.html(brief=AtlasBrief(scope="area:nope"))

    def test_no_style_violations(self):
        base = load_profile()
        custom = replace(
            base,
            name="custom",
            light=replace(base.light, accent="#123456"),
            brand=replace(base.brand, label="Acme", subtitle="#abc", footer="x"),
        )
        self.assertEqual(
            set(BUILTIN_PRESETS), {"yggdrasil", "parchment", "claude-editorial", "cool-editorial"}
        )
        self.write(".atlas-arch.json", BLUEPRINT)
        for profile in (*BUILTIN_PRESETS.values(), custom):
            for audience in ("executive", "architect", "maintainer"):
                document = self.html(profile=profile, brief=AtlasBrief(audience=audience))
                self.assertEqual(lint_artifact(document, profile), [])
                hostile = render_html(
                    hostile_graph(), profile=profile, brief=AtlasBrief(audience=audience)
                )
                self.assertEqual(lint_artifact(hostile, profile), [])


class TestBuildAtlas(DemoCase):
    def test_returns_the_files_and_touches_nothing(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        with (
            mock.patch("builtins.print") as printed,
            mock.patch("builtins.input") as asked,
            mock.patch("sys.exit") as left,
        ):
            files = build_atlas(self.repo)
        self.assertFalse(printed.called or asked.called or left.called)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.root.rglob("*")}, before)
        self.assertEqual(list(files), ["graph.json", "report.md", "report.html"])
        self.assertEqual(len(json.loads(files["graph.json"])["modules"]), len(DEMO))
        # Files to share do not tell where on this machine the repository is.
        self.assertEqual(json.loads(files["graph.json"])["repo_root"], self.repo.name)
        for name, text in files.items():
            self.assertNotIn(self.repo.parent.as_posix(), text, name)
        self.assertNotIn("%%", files["report.md"])
        self.assertEqual(files["report.md"].count("```mermaid"), 3)
        self.assertEqual(build_atlas(self.repo), files)

    def test_a_blueprint_is_loaded_if_there_is_one(self):
        self.assertNotIn("Front door", self.html())
        self.write(".atlas-arch.json", BLUEPRINT)
        document = self.html()
        self.assertIn("Front door", panel(document, "arch"))
        self.assertIn("Knock", panel(document, "route"))
        for key in ("arch", "route"):  # an unknown area is no link
            self.assertEqual(re.findall(r'data-area="([^"]*)"', panel(document, key)), ["core"])
        document = self.html(session=self.session(rename_areas={"core": "Brain"}))
        for key in ("arch", "route"):
            self.assertEqual(re.findall(r'data-area="([^"]*)"', panel(document, key)), ["Brain"])
        self.write(".atlas-arch.json", {"nodes": []})
        with self.assertRaisesRegex(ValueError, "atlas-arch.json"):
            self.html()

    def test_same_as_the_cli(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.repo), "--out", str(self.root / "out")]), 0)
        for name, content in build_atlas(self.repo).items():
            self.assertEqual((self.root / "out" / name).read_bytes(), content.encode())

    def test_brief_and_design_come_from_the_repository(self):
        self.write(".atlas-brief.json", {"audience": "executive", "design": "looks/brand.json"})
        (self.repo / "looks").mkdir()
        self.write("looks/brand.json", {"light": {"accent": "#123456"}})
        document = self.html()
        self.assertEqual(tab_names(document), EXECUTIVE_TABS)
        self.assertIn("--accent: #123456;", document)
        document = self.html(brief=AtlasBrief(design="cool-editorial"))
        self.assertEqual(tab_names(document), ALL_TABS)
        self.assertIn("--accent: #bf4520;", document)
        self.assertIn(
            "--accent: #123456;",
            self.html(
                profile=load_profile(self.repo / "looks/brand.json"),
                brief=AtlasBrief(design="cool-editorial"),
            ),
        )

    def test_invalid_input(self):
        with self.assertRaises(OSError):
            build_atlas(self.root / "missing")
        for options in (
            {"detail": "x"},
            {"expand": ["x"]},
            {"max_depth": -1},
            {"session": self.session(focus_area="x")},
            {"session": self.session(rename_areas={"x": "y"})},
            {"session": self.session(rename_areas={"core": "store"})},
            {"session": self.session(exclude_paths=("x",))},
        ):
            with self.subTest(options), self.assertRaises(ValueError):
                build_atlas(self.repo, **options)

    def test_session_overrides(self):
        document = self.html(
            expand=["Brain"],
            session=self.session(
                AtlasBrief(scope="area:Brain"),
                rename_areas={"core": "Brain"},
                focus_area="core",
                title="My title",
                sentence="It works.",
                main_route_steps=({"name": "Go", "can_end_as": "Done"},),
            ),
        )
        self.assertRegex(document, 'class="at card focus" data-area="Brain"')
        self.assertNotIn('data-area="core"', document)
        self.assertIn('<option value="Brain" selected>', document)
        self.assertEqual(title_of(document), "My title")
        for text in ("It works.", "Done"):
            self.assertIn(text, document)

    def test_excluded_paths_leave_no_trace(self):
        self.write(
            ".atlas-areas.json",
            {
                "scope": "pkg",
                "areas": [
                    {"name": "Start", "paths": ["cli.py"]},
                    {"name": "Work", "paths": ["core/"]},
                    {"name": "Keep", "paths": ["store/"]},
                ],
            },
        )
        self.write(
            ".atlas-story.json",
            {
                "focus": "Keep",
                "show": ["store/disk.py"],
                "areas": [{"name": "Keep", "role": "Stores"}],
            },
        )
        self.assertIn("store/", self.html())
        files = build_atlas(self.repo, session=self.session(exclude_paths=("pkg/store/", "tests")))
        for name, content in files.items():
            self.assertNotIn("pkg.store", content, name)
            self.assertNotIn("test_run", content, name)
        self.assertEqual(json.loads(files["graph.json"])["parse_errors"], [])
        self.assertIn("2 areas", files["report.html"])


class TestDesign(unittest.TestCase):
    def test_tokens_are_the_only_colors(self):
        for profile in BUILTIN_PRESETS.values():
            document = render_html(sample_graph(), profile=profile)
            css = re.search(r"<style>(.*?)</style>", document, re.DOTALL)[1]
            tokens = render_tokens_css(profile)
            self.assertIn(tokens, css)
            css = css.replace(tokens, "")
            self.assertNotRegex(css, r"#[0-9a-fA-F]{3}|rgba?\(|hsla?\(")
            for name in (
                "paper",
                "paper-alt",
                "ink",
                "muted",
                "rule",
                "accent",
                "accent-tint",
                "danger",
                "danger-tint",
                "font-display",
                "font-body",
                "font-mono",
            ):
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

    def test_brand_text_is_escaped(self):
        base = load_profile()
        profile = replace(base, brand=replace(base.brand, label='A & B "x"', footer="&copy 'me'"))
        document = render_html(sample_graph(), profile=profile)
        for text in ("A &amp; B &quot;x&quot;", "&amp;copy &#x27;me&#x27;"):
            self.assertIn(text, document)

    def test_mermaid_has_no_directives(self):
        for graph in (sample_graph(), hostile_graph(), dense_graph()):
            for render in (
                render_architecture_mermaid,
                render_flow_mermaid,
                render_dependency_mermaid,
            ):
                source = render(graph)
                self.assertTrue(source.startswith("flowchart "))
                self.assertNotIn("%%", source)
        self.assertNotIn("%%", render_markdown(sample_graph()))


class TestCli(TempDirCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "main.py").write_text(
            "def work():\n    pass\n\ndef main():\n    work()\n", encoding="utf-8"
        )
        self.out = self.root / "out" / "nested"

    def run_main(self, *argv):
        status, _, stderr = run_cli(*argv)
        return status, stderr

    def test_writes_all_reports(self):
        status, errors = self.run_main(str(self.repo), "--out", str(self.out))
        self.assertEqual((status, errors), (0, NO_CONFIG_NOTICE))
        graph = json.loads((self.out / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(graph["flows"][0]["steps"], ["main:main", "main:work"])
        self.assertIn("```mermaid", (self.out / "report.md").read_text(encoding="utf-8"))
        self.assertIn("<!DOCTYPE html>", (self.out / "report.html").read_text(encoding="utf-8"))

    def test_default_output_directory(self):
        commands = (
            ([self.repo], "report.html"),
            (["export-images", self.repo, "--format", "svg"], "architecture.svg"),
            (["export-style"], "tokens.css"),
            (["session", "start", self.repo], "atlas-session.json"),
            (
                ["session", "refine", Path("atlas-out", "atlas-session.json"), "--feedback", "x"],
                "report.html",
            ),
        )
        with contextlib.chdir(self.root):
            for argv, name in commands:
                with self.subTest(argv=argv):
                    path = self.root / "atlas-out" / name
                    path.unlink(missing_ok=True)
                    self.assertEqual(self.run_main(*argv)[0], 0)
                    self.assertTrue(path.is_file())
        self.assertEqual([path.name for path in self.repo.iterdir()], ["main.py"])

    def test_max_depth(self):
        status, _ = self.run_main(str(self.repo), "--out", str(self.out), "--max-depth", "0")
        self.assertEqual(status, 0)
        graph = json.loads((self.out / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(graph["flows"][0]["steps"], ["main:main"])

    def test_surrogate_in_route_does_not_crash(self):
        (self.repo / "web.py").write_text(
            '@app.get("/\\ud800")\ndef handler():\n    pass\n', encoding="utf-8"
        )
        status, _ = self.run_main(str(self.repo), "--out", str(self.out))
        self.assertEqual(status, 0)

    def test_invalid_input_fails_without_output(self):
        cases = [
            [str(self.root / "missing"), "--out", str(self.out)],
            [str(self.repo / "main.py"), "--out", str(self.out)],
            ["", "--out", str(self.out)],
            [str(self.repo), "--out", ""],
            [str(self.repo), "--out", str(self.out), "--max-depth", "-1"],
            [],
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
        self.assertIn("atlas: error:", errors)

    def write_map_files(self):
        (self.repo / "other.py").write_text("import main\n", encoding="utf-8")
        for name, data in (
            (
                ".atlas-areas.json",
                {
                    "scope": ".",
                    "areas": [
                        {"name": "Start here", "paths": ["main.py"]},
                        {"name": "The rest", "paths": ["other.py"]},
                    ],
                },
            ),
            (".atlas-story.json", {"subject": "My system"}),
        ):
            (self.repo / name).write_text(json.dumps(data), encoding="utf-8")

    def test_map_files_and_options(self):
        base = [str(self.repo), "--out", str(self.out)]
        self.write_map_files()
        self.assertEqual(self.run_main(*base), (0, NO_CONFIG_NOTICE))
        overview = self.report()
        others = {name: (self.out / name).read_bytes() for name in ("graph.json", "report.md")}
        self.assertIn("My system", overview)
        self.assertNotIn('class="files"', overview)

        def listed(*options):
            self.assertEqual(self.run_main(*base, *options), (0, NO_CONFIG_NOTICE))
            for name, content in others.items():
                self.assertEqual((self.out / name).read_bytes(), content)
            return re.findall(r'class="path" title="([^"]*)"', self.report())

        self.assertEqual(listed("--detail", "overview"), [])
        self.assertEqual(self.report(), overview)
        self.assertEqual(listed("--detail", "standard"), ["main.py"])
        self.assertEqual(listed("--expand", "The rest"), ["other.py"])
        self.assertEqual(
            listed("--expand", "The rest", "--expand", "Start here"), ["other.py", "main.py"]
        )  # from the top of the map

    def test_invalid_map_input_fails_without_output(self):
        base = [str(self.repo), "--out", str(self.out)]
        self.write_map_files()
        for options, message in (
            (["--detail", "full"], "'full'.*overview, standard"),
            (["--expand", "Nope"], "'Nope'.*Start here, The rest"),
        ):
            status, errors = self.run_main(*base, *options)
            self.assertEqual(status, 1)
            self.assertRegex(errors, f"atlas: error: .*{message}")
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
        self.assertEqual(
            self.run_main(str(self.repo), "--out", str(self.out)), (0, NO_CONFIG_NOTICE)
        )
        self.assertIn(render_tokens_css(BUILTIN_PRESETS["yggdrasil"]), self.report())

    def test_faint_colors_give_a_warning(self):
        discovered = self.repo / ".atlas-design.json"
        self.write_profile(discovered, "#eeeeee")
        analyze = [str(self.repo), "--out", str(self.out)]
        export = ["export-style", "--out", str(self.out)]
        for argv in (
            analyze,
            [*analyze, "--design", str(discovered)],
            [*export, "--design", str(discovered)],
        ):
            with self.subTest(argv=argv):
                status, errors = self.run_main(*argv)
                self.assertEqual(status, 0)
                self.assertIn(
                    "atlas: warning: light theme: accent (#eeeeee) on paper (#f2f0e8)", errors
                )
                self.assertNotIn("dark theme", errors)
        # A preset is used as it is, even one with a faint accent.
        for argv, expected in ((analyze, NO_CONFIG_NOTICE), (export, "")):
            for name in BUILTIN_PRESETS:
                self.assertEqual(self.run_main(*argv, "--design", name), (0, expected))

    def test_invalid_design_fails_without_output(self):
        base = [str(self.repo), "--out", str(self.out)]
        for design in ("missing", ""):
            for argv in (base, ["export-style", "--out", str(self.out)]):
                status, errors = self.run_main(*argv, "--design", design)
                self.assertEqual(status, 1)
                self.assertIn("atlas: error:", errors)
        self.write_profile(self.repo / ".atlas-design.json", "red;}")
        self.assertEqual(self.run_main(*base)[0], 1)
        self.assertFalse(self.out.exists())

    def test_init_profile(self):
        path = self.root / "new" / "brand.json"
        self.assertEqual(
            self.run_main(
                "init-profile", str(path), "--name", "Acme", "--extends", "cool-editorial"
            ),
            (0, ""),
        )
        profile = load_profile(path)
        self.assertEqual((profile.name, profile.extends), ("Acme", "cool-editorial"))
        plain = self.root / "plain.json"
        self.assertEqual(self.run_main("init-profile", str(plain)), (0, ""))
        self.assertNotIn(b"\r", plain.read_bytes())
        self.assertEqual(load_profile(plain).extends, "yggdrasil")
        before = path.read_bytes()
        status, errors = self.run_main("init-profile", str(path))
        self.assertEqual(status, 1)
        self.assertIn("already exists", errors)
        self.assertEqual(path.read_bytes(), before)
        # A parent path is relative to the new file.
        child = path.with_name("child.json")
        self.assertEqual(self.run_main("init-profile", str(child), "--extends", "brand.json")[0], 0)
        self.assertEqual(load_profile(child).light, profile.light)

    def test_init_profile_in_a_directory_is_discovered(self):
        self.assertEqual(self.run_main("init-profile", str(self.repo), "--name", "Acme")[0], 0)
        self.assertEqual(self.run_main(str(self.repo), "--out", str(self.out))[0], 0)
        self.assertEqual(title_of(self.report()), "Acme")

    def test_init_profile_rejects_invalid_input(self):
        path = self.root / "bad" / "p.json"
        for argv in (
            [""],
            [str(path), "--name", "<b>"],
            [str(path), "--extends", "typo"],
            [str(path), "--extends", ""],
            [],
        ):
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
                    "export-style", "--out", str(self.out), "--design", spec
                )
                self.assertEqual((status, errors), (0, ""))
                profile = load_profile(spec)
                self.assertEqual(
                    (self.out / "tokens.css").read_text(encoding="utf-8"),
                    render_tokens_css(profile),
                )
                self.assertIn(
                    "# Design Contract", (self.out / "STYLE-GUIDE.md").read_text(encoding="utf-8")
                )
                # The export stands alone, without the profile's parents.
                exported = load_profile(self.out / "profile.json")
                self.assertEqual(
                    replace(exported, extends=None), replace(profile.filled(), extends=None)
                )
                self.assertEqual(render_tokens_css(exported), render_tokens_css(profile))
                data = json.loads((self.out / "profile.json").read_text(encoding="utf-8"))
                for theme in ("light", "dark"):
                    self.assertEqual(
                        set(data[theme]), {field.name for field in fields(ColorTokens)}
                    )
        self.assertEqual(self.run_main("export-style", "extra")[0], 2)

    def test_python_dash_m(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

        def run(target):
            return subprocess.run(
                [sys.executable, "-m", "atlas", str(target), "--out", str(self.out)],
                capture_output=True,
                text=True,
                env=env,
                cwd=self.root,
            )

        missing = run(self.root / "missing")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("target is not a directory", missing.stderr)
        self.assertEqual(run(self.repo).returncode, 0)
        for name in ("graph.json", "report.md", "report.html"):
            self.assertTrue((self.out / name).is_file(), name)


class TestMessages(DemoCase):
    def test_version(self):
        self.assertEqual(run_cli("--version"), (0, f"atlas {__version__}\n", ""))

    def test_errors_never_reach_the_terminal_unescaped(self):
        profile = self.root / "bad.json"
        profile.write_text('{"\\u001b[31mred": 1}', encoding="utf-8")
        page = self.root / "page.html"
        page.write_text("<p>", encoding="utf-8")
        for argv in (
            ("export-style", "--out", self.root / "kit", "--design", profile),
            ("check-style", page, "--design", profile),
            ("init-profile", self.root / "new.json", "--extends", profile),
            (self.repo, "--out", self.root / "out", "--design", profile),
        ):
            with self.subTest(command=argv[0]):
                status, _, stderr = run_cli(*argv)
                self.assertEqual(status, 1)
                self.assertIn(r"\x1b[31mred", stderr)
                self.assertNotIn("\x1b", stderr)


class TestSessionCli(DemoCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "out"
        self.file = self.root / "my.json"
        patch = mock.patch("atlas.output.export.find_headless_browser", return_value=None)
        self.browser = patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, *argv, status=0):
        found, stdout, stderr = run_cli(*argv)
        self.assertEqual(found, status, stderr)
        return stderr if status else stdout

    def report(self):
        return (self.out / "report.html").read_text(encoding="utf-8")

    def start(self, *options):
        return self.run_main(
            "session", "start", self.repo, "--out", self.out, "--session-file", self.file, *options
        )

    def refine(self, *options, **expected):
        return self.run_main(
            "session",
            "refine",
            self.file,
            "--feedback",
            "Better",
            "--out",
            self.out,
            *options,
            **expected,
        )

    def test_brief_options_of_the_main_command(self):
        base = [self.repo, "--out", self.out]
        self.run_main(
            *base, "--audience", "executive", "--target", "slides", "--scope", "area:core"
        )
        self.assertEqual(tab_names(self.report()), EXECUTIVE_TABS)
        self.assertIn("scope: area:core", self.report())
        brief = self.root / "brief.json"
        brief.write_text('{"audience": "maintainer", "scope": "full-repo"}', encoding="utf-8")
        self.run_main(*base, "--brief", brief, "--scope", "package")
        self.assertIn("scope: package", self.report())
        self.assertIn("1: <span", panel(self.report(), "index"))
        before = self.report()
        for options in (
            ["--audience", "x"],
            ["--target", "x"],
            ["--scope", "x"],
            ["--scope", "area:x"],
            ["--brief", self.root / "none.json"],
        ):
            self.assertIn("error", self.run_main(*base, *options, status=1))
        self.assertEqual(self.report(), before)

    def test_start(self):
        self.write(".atlas-brief.json", {"audience": "maintainer", "target": "slides"})
        self.start("--audience", "executive", "--design", "parchment")
        session = load_session(self.file)
        self.assertEqual(session.brief, AtlasBrief("executive", "slides", design="parchment"))
        self.assertEqual((Path(session.repo_root), session.revisions), (self.repo, ()))
        self.assertEqual(self.report(), build_atlas(self.repo, session=session)["report.html"])
        self.run_main("session", "start", self.repo, "--out", self.out)
        self.assertTrue((self.out / "atlas-session.json").is_file())

    def test_start_keeps_an_existing_session(self):
        self.start()
        before = self.file.read_bytes()
        self.assertIn(
            "already exists",
            self.run_main(
                "session",
                "start",
                self.repo,
                "--out",
                self.out,
                "--session-file",
                self.file,
                status=1,
            ),
        )
        self.assertEqual(self.file.read_bytes(), before)

    def test_refine(self):
        self.start()
        self.refine("--rename", "core=Brain", "--focus", "Brain", "--exclude", "tests")
        self.assertIn('class="at card focus" data-area="Brain"', self.report())
        self.refine(
            "--rename",
            "Brain=Mind",
            "--exclude",
            "pkg/core/extra.py",
            "--audience",
            "executive",
            "--focus",
            "store",
        )
        session = load_session(self.file)
        self.assertEqual(
            session.overrides,
            SessionOverrides(
                exclude_paths=("tests", "pkg/core/extra.py"),
                rename_areas={"core": "Mind"},
                focus_area="store",
            ),
        )
        self.assertEqual(session.brief.audience, "executive")
        self.assertEqual([r.feedback for r in session.revisions], ["Better", "Better"])
        self.assertEqual(
            session.revisions[-1].artifact_hashes,
            {
                name: hashlib.sha256((self.out / name).read_bytes()).hexdigest()
                for name in ("graph.json", "report.md", "report.html")
            },
        )

    def test_figures(self):
        figures = {"architecture.svg", "flowchart.svg"}
        self.start("--target", "slides")
        self.assertLessEqual(figures, {path.name for path in self.out.iterdir()})
        self.browser.return_value = Path("browser")
        with mock.patch("atlas.output.export.rasterize_svg_bytes", return_value=b"png"):
            self.refine("--rename", "core=Brain")
        hashes = load_session(self.file).revisions[-1].artifact_hashes
        self.assertLessEqual(figures | {"architecture.png", "flowchart.png"}, set(hashes))
        for name, value in hashes.items():
            self.assertEqual(hashlib.sha256((self.out / name).read_bytes()).hexdigest(), value)
        self.assertIn("Brain", (self.out / "architecture.svg").read_text(encoding="utf-8"))

    def test_a_failed_refinement_changes_nothing(self):
        self.start()
        before = self.file.read_bytes(), self.report()
        for options in (
            ["--focus", "x"],
            ["--rename", "x=y"],
            ["--exclude", "x"],
            ["--audience", "x"],
            ["--design", "x"],
            ["--design", ""],
        ):
            with self.subTest(options):
                self.assertIn("error", self.refine(*options, status=1))
        self.assertIn("OLD=NEW", self.refine("--rename", "x", status=2))
        self.assertEqual((self.file.read_bytes(), self.report()), before)

    def test_a_design_file_is_found_from_the_repository(self):
        design = self.root / "brand.json"
        design.write_text('{"light": {"accent": "#123456"}}', encoding="utf-8")
        self.write("inside.json", {"light": {"accent": "#654321"}})
        self.start("--design", design)
        self.assertIn("--accent: #123456;", self.report())
        self.refine("--design", self.repo / "inside.json")
        self.assertIn("--accent: #654321;", self.report())
        self.assertEqual(load_session(self.file).brief.design, "inside.json")

    def test_export(self):
        self.start()
        self.refine("--rename", "core=Brain", "--scope", "area:Brain")
        output = self.run_main("session", "export", self.file, "--repo", self.repo)
        self.assertIn("renamed areas", output)
        self.assertEqual(load_brief(repo_root=self.repo).scope, "area:core")
        self.run_main(self.repo, "--out", self.out)
        self.assertIn('<option value="core" selected>', self.report())

    def test_usage_errors(self):
        for argv in ([], ["start"], ["refine", self.file], ["export", self.file], ["stop"]):
            self.assertIn("usage", self.run_main("session", *argv, status=2))
        for argv in (
            ["start", self.root / "none", "--out", self.out],
            ["refine", self.file, "--feedback", "x", "--out", self.out],
            ["export", self.file, "--repo", self.repo],
            ["export", self.file, "--repo", self.root / "none"],
        ):
            self.assertIn("error", self.run_main("session", *argv, status=1))
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
