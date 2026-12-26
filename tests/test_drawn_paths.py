"""How the paths of a blueprint and its detail charts are drawn, and their colors."""

import json
import math
import re
import unittest
from dataclasses import replace
from itertools import combinations
from xml.etree import ElementTree

from atlas.blueprint.spec import flow_from_blueprint, paths_from_blueprint
from atlas.output import flow_view
from atlas.output.arch_view import build_architecture_diagram, render_architecture_panel
from atlas.output.design import (
    BUILTIN_PRESETS,
    PATH_COLORS,
    create_profile_template,
    load_profile,
    render_style_guide_md,
    weak_contrast,
)
from atlas.output.export import TARGET_SIZES, THEMES, export_figures, older_charts
from atlas.output.flow_view import render_flowchart_panel
from atlas.output.layout_check import check_layout
from atlas.output.notes import DiagramNotes, Section, draw_notes
from atlas.output.reports import build_atlas, render_reports
from atlas.output.style_lint import lint_artifact
from atlas.project.session import create_session, refine_session
from tests.helpers import NO_CONFIG_NOTICE, Page, TempDirCase, run_cli
from tests.test_notes import SVG, Case, blueprint, every_kind, shown

NAMES = ("Main path", "Repair", "A person decides", "Way around")


def edge(source, target, kind, path="", label=""):
    given = {"source": source, "target": target, "kind": kind, "label": label}
    return {**given, "path": path} if path else given


def drawn_spec():
    """A valid blueprint with four paths and two detail charts, of which one opens the other."""
    spec = every_kind()
    spec["paths"] = [{"id": key, "name": name} for key, name in zip("mrpa", NAMES, strict=True)]
    for item, path in zip(spec["edges"], ("m", "p", "r", "a", ""), strict=True):
        if path:
            item["path"] = path
    spec["flow"] |= {
        "nodes": [
            {"id": "s", "label": "Order", "kind": "start"},
            {"id": "ok", "label": "Approved?", "kind": "decision", "bypass": "Flag --yes"},
            {"id": "pay", "label": "Take the payment", "opens": "payment", "area": "core"},
            {"id": "fix", "label": "Correct it", "can_fail": False},
            {"id": "no", "label": "Refused", "kind": "stop"},
            {"id": "auto", "label": "Skip it", "opens": "skip"},
            {"id": "e", "label": "Saved", "kind": "end"},
        ],
        "edges": [
            edge("s", "ok", "happy", "m"),
            edge("ok", "pay", "happy", "m", "yes"),
            edge("ok", "fix", "branch", "r", "unclear"),
            edge("fix", "ok", "loop", "r", "again"),
            edge("ok", "no", "stop", "", "no"),
            edge("s", "auto", "branch", "a", "--yes"),
            edge("auto", "pay", "branch", "a"),
            edge("pay", "e", "happy", "m"),
        ],
        "details": [
            {
                "id": "payment",
                "title": "How a payment is taken",
                "path": "r",
                "note": "Cards only.",
                "nodes": [
                    {"id": "p1", "label": "Card is entered", "kind": "start"},
                    {"id": "p2", "label": "Accepted?", "kind": "decision", "area": "db"},
                    {"id": "p3", "label": "Ask", "actor": "person", "bypass": "PAY_AUTO=1"},
                    {"id": "p4", "label": "Declined", "kind": "stop"},
                    {"id": "p5", "label": "Paid", "kind": "end"},
                ],
                "edges": [
                    edge("p1", "p2", "happy", "m"),
                    edge("p2", "p5", "happy", "m", "yes"),
                    edge("p2", "p3", "branch", "p", "unsure"),
                    edge("p3", "p2", "loop", "p", "retry"),
                    edge("p2", "p4", "stop", "", "no"),
                ],
            },
            {
                "id": "skip",
                "title": "What the flag does",
                "nodes": [
                    {"id": "a1", "label": "Flag is read", "kind": "start"},
                    {"id": "a2", "label": "Log it", "opens": "payment"},
                    {"id": "a3", "label": "Go on", "kind": "end"},
                ],
                "edges": [edge("a1", "a2", "branch", "a"), edge("a2", "a3", "branch", "a")],
            },
        ],
    }
    spec["omitted"].append(
        {"what": "The bank is away.", "reason": "It ends.", "kind": "failure", "flow_node": "p3"}
    )
    return spec


def classes(element):
    return element.get("class", "").split()


def having(root, tag, name):
    return [item for item in root.iter(f"{SVG}{tag}") if name in classes(item)]


def flow_panel(page):
    """The content of the tab "Flow" of a report."""
    return re.findall(r'id="panel-route"[^>]*>(.*?)</section>', page, re.DOTALL)[0]


def rules(svg):
    """The declarations of each selector in a figure."""
    css = svg.partition("<style>")[2].partition("</style>")[0]
    return {
        selector.strip(): body.strip()
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        for selector in selectors.split(",")
    }


class DrawnCase(Case):
    def files(self, spec=None, target="design-doc", profile=None, theme="light"):
        content = self.content(spec or drawn_spec(), target)
        files, _ = export_figures(content, profile or load_profile(), theme=theme, png=False)
        return {name: data.decode() for name, data in files.items()}


class TestArrows(DrawnCase):
    def test_each_arrow_has_the_look_of_its_path(self):
        files = self.files()
        looks: dict[str, set[str]] = {}
        for svg in files.values():
            for selector, body in rules(svg).items():
                if re.search(r"\.d-(path-\d|danger) \.d-line$", selector):
                    looks.setdefault(selector, set()).add(body)
            self.assertNotIn("d-no-path", re.sub(r"<style>.*?</style>", "", svg, flags=re.DOTALL))
        self.assertEqual(len(looks), 5)
        self.assertTrue(all(len(found) == 1 for found in looks.values()), looks)
        colors, lines = zip(
            *(next(iter(found)).split(";", 1) for name, found in looks.items() if "path" in name),
            strict=True,
        )
        self.assertEqual((len(set(colors)), len(set(lines))), (4, 4))
        self.assertNotIn("dasharray", lines[0])
        for line in lines[1:]:
            self.assertIn("stroke-dasharray", line)
        danger = next(iter(looks[".canvas-card .d-danger .d-line"]))
        self.assertNotIn("dash", danger)
        self.assertNotIn(danger.split(";")[0], colors)

    def test_all_arrows_have_the_same_width(self):
        for name, svg in self.files().items():
            css = "".join(re.findall(r"<style>(.*?)</style>", svg, re.DOTALL))
            widths = [
                (selector.strip(), width)
                for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                if ".d-line" in selector and "d-strong" not in selector
                for width in re.findall(r"stroke-width: ([\d.]+)", body)
            ]
            with self.subTest(name):
                # None is for a single path.
                self.assertEqual({width for _, width in widths}, {"1.5"})
                self.assertFalse([s for s, _ in widths if "path" in s or "danger" in s])
                self.assertNotIn('class="d-strong"', svg)

    def test_all_boxes_have_the_same_border(self):
        for name, svg in self.files().items():
            css = "".join(re.findall(r"<style>(.*?)</style>", svg, re.DOTALL))
            widths = {
                width
                for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                if re.search(r"\.d-(box|outline)\b", selector) and ":focus" not in selector
                for width in re.findall(r"stroke-width: ([\d.]+)", body)
            }
            with self.subTest(name):
                self.assertEqual(widths, {"1.25"})

    def test_a_dot_where_each_arrow_starts(self):
        for name, svg in self.files().items():
            root = ElementTree.fromstring(svg)
            arrows = [
                (classes(group), line.get("d", ""))
                for group in root.iter(f"{SVG}g")
                for line in having(group, "path", "d-line")
                if re.match(r"d-(path-\d|danger)$", group.get("class", ""))
            ]
            legend = {
                id(dot)
                for inner in root.iter(f"{SVG}svg")
                if inner is not root
                for dot in inner.iter(f"{SVG}circle")
            }
            dots = [dot for dot in having(root, "circle", "d-origin") if id(dot) not in legend]
            self.assertTrue(arrows)
            starts = [(style, *map(float, re.findall(r"[\d.]+", way)[:2])) for style, way in arrows]
            with self.subTest(name):
                self.assertEqual(
                    [
                        (classes(dot)[1:], float(dot.get("cx", "")), float(dot.get("cy", "")))
                        for dot in dots
                    ],
                    starts,
                )
                self.assertEqual({dot.get("r") for dot in dots}, {"3.5"})
                # Above the boxes, as they are drawn later.
                self.assertGreater(svg.index('<circle class="d-origin'), svg.index("d-title"))

    def test_arrows_between_the_same_boxes_stay_apart(self):
        spec = drawn_spec()
        spec["omitted"] = []
        spec["flow"] = {
            "nodes": [
                {"id": "s", "label": "Start", "kind": "start"},
                {"id": "a", "label": "Check", "can_fail": False},
                {"id": "b", "label": "Settle", "can_fail": False},
                {"id": "e", "label": "End", "kind": "end"},
            ],
            "edges": [
                edge("s", "a", "happy", "m"),
                edge("a", "e", "happy", "m"),
                *(edge("a", "b", "branch", path, f"to {path}") for path in "mrpa"),
                edge("a", "b", "stop", "", "failed"),
                edge("b", "a", "loop", "r", "back"),
            ],
        }
        svg = self.files(spec)["flowchart.svg"].partition('class="n-frame"')[0]
        ways = re.findall(r'<path class="d-line" d="M([^"]*)"', svg)
        self.assertEqual(len(ways), 8)
        self.assertEqual(len(set(re.findall(r'<path class="d-head" d="([^"]*)"', svg))), 8)
        parts = []
        for number, way in enumerate(ways):
            points = [tuple(map(float, point.split())) for point in way.split("L")]
            parts += [(number, *sorted(pair)) for pair in zip(points, points[1:], strict=False)]
        for (one, first, last), (other, start, end) in combinations(parts, 2):
            for along, across in ((0, 1), (1, 0)):
                if one != other and len({p[across] for p in (first, last, start, end)}) == 1:
                    shared = min(last[along], end[along]) - max(first[along], start[along])
                    self.assertLessEqual(shared, 0, (ways[one], ways[other]))

    def test_architecture_kinds(self):
        svg = self.files()["architecture.svg"]
        body = svg.partition("</style>")[2]
        for style in ("d-primary", "d-dashed", "d-change"):
            self.assertNotIn(style, body)
        # One on the drawing and one in the legend.
        self.assertEqual(body.count('class="d-open-head"'), 2)
        self.assertRegex(body, r'<g class="d-path-2"><title>From Approval to Log \(Repair\)<')

    def test_arrow_without_its_path(self):
        spec = drawn_spec()
        del spec["flow"]["edges"][0]["path"]
        svg = self.files(spec)["flowchart.svg"]
        self.assertIn('<g class="d-no-path">', svg)
        self.assertIn("Without a path", shown(svg))

    def test_blueprint_without_paths(self):
        for spec in (blueprint(), every_kind()):
            for svg in self.figures(spec):
                self.assertNotRegex(svg, r"d-path|d-origin|d-strip|d-outline|d-open")
                self.assertIn('<g class="d-danger">', svg)

    def test_automatic_architecture_has_no_paths(self):
        spec = drawn_spec()
        del spec["nodes"], spec["edges"]
        files = self.files(spec)
        self.assertNotIn("d-path", files["architecture.svg"])
        self.assertIn("d-path-1", files["flowchart.svg"])

    def test_names_are_escaped(self):
        evil = '<i>"&amp;</i>'
        spec = drawn_spec()
        spec["paths"][0]["name"] = evil
        spec["flow"]["details"][0]["title"] = evil
        files = self.files(spec)
        for svg in files.values():
            self.assertNotIn("<i>", svg)
        self.assertIn(f"Chart 2: {evil}", shown(files["flowchart-2.svg"]))
        self.assertIn(evil, shown(files["architecture.svg"]))
        reports = build_atlas(self.repo, arch_spec=spec)
        self.assertNotIn("<i>", reports["report.html"] + reports["report.md"])
        Page(flow_panel(reports["report.html"]))


class TestBoxes(DrawnCase):
    def test_strips(self):
        files = self.files()
        for name, expected in (
            ("architecture.svg", []),
            ("flowchart.svg", ["d-path-2", "d-path-4"]),
            ("flowchart-2.svg", ["d-path-3"]),
            ("flowchart-3.svg", ["d-path-4"]),
        ):
            strips = having(ElementTree.fromstring(files[name]), "rect", "d-strip")
            self.assertEqual([classes(strip)[1] for strip in strips], expected, name)
            self.assertEqual({strip.get("width") for strip in strips}, {"7"} if strips else set())

    def test_no_strip_with_another_arrow(self):
        for changed in (edge("fix", "no", "stop"), edge("fix", "e", "happy", "m")):
            spec = drawn_spec()
            spec["flow"]["edges"].append(changed)
            strips = having(
                ElementTree.fromstring(self.files(spec)["flowchart.svg"]), "rect", "d-strip"
            )
            self.assertEqual([classes(strip)[1] for strip in strips], ["d-path-4"])

    def test_a_node_names_the_chart_that_it_opens(self):
        files = self.files()
        for name, charts in (("flowchart.svg", [2, 3]), ("flowchart-3.svg", [2])):
            root = ElementTree.fromstring(files[name])
            groups = [g for g in root.iter(f"{SVG}g") if having(g, "rect", "d-outline")]
            last = [list(group.iter(f"{SVG}text"))[-1].text for group in groups]
            self.assertEqual(last, [f"See chart {chart}" for chart in charts])
        # Chart 3 is about no path.
        outlines = having(ElementTree.fromstring(files["flowchart.svg"]), "rect", "d-outline")
        self.assertEqual([classes(o) for o in outlines], [["d-outline", "d-path-2"], ["d-outline"]])
        self.assertNotIn("See chart", files["flowchart-2.svg"])
        self.assertIn(".d-outline.d-path-2", "".join(rules(files["flowchart.svg"])))

    def test_details_without_paths(self):
        spec = drawn_spec()
        del spec["paths"]
        files = self.files(spec)
        self.assertEqual(len(files), 4)
        for svg in files.values():
            self.assertNotRegex(svg, r"d-path|d-origin|d-strip")
            self.assertEqual(check_layout(svg).issues, ())
        self.assertIn("See chart 2", shown(files["flowchart.svg"]))

    def test_long_texts_stay_inside(self):
        spec = drawn_spec()
        for node in spec["flow"]["nodes"]:
            node |= {"label": "Wide words " * 9, "subtitle": "And more of them " * 9}
        svg = self.files(spec)["flowchart.svg"]
        self.assertEqual({i.rule for i in check_layout(svg).issues}, {"label-overflow"})
        for issue in check_layout(svg).issues:
            self.assertIn("is cut off", issue.message)
        self.assertIn("See chart 3", shown(svg))


class TestLegend(DrawnCase):
    def legend(self, svg):
        return shown(svg).partition("Legend ")[2]

    def test_only_the_paths_of_the_figure(self):
        others = ("Failure or stop", "Risk or failure", "Asynchronous")
        for target in TARGET_SIZES:
            for name, present in (
                ("architecture.svg", (*NAMES, "Risk or failure", "Asynchronous")),
                ("flowchart.svg", ("Main path", "Repair", "Way around", "Failure or stop")),
                ("flowchart-2.svg", ("Main path", "A person decides", "Failure or stop")),
                ("flowchart-3.svg", ("Way around",)),
            ):
                with self.subTest(name, target=target):
                    svg = self.files(target=target)[name]
                    text = self.legend(svg)
                    places = [text.find(entry) for entry in present]
                    self.assertNotIn(-1, places)
                    self.assertEqual(places, sorted(places))
                    for other in {*NAMES, *others} - {*present}:
                        self.assertNotIn(other, text)
                    for other in ("Main route", "Branch", "Leads to", "Secondary"):
                        self.assertNotIn(other, text)

    def test_entries_have_the_line_and_the_dot(self):
        root = ElementTree.fromstring(self.files()["flowchart.svg"])
        entries = [svg for svg in root.iter(f"{SVG}svg") if svg.get("class") != "canvas-card"]
        entries = [svg for svg in entries if having(svg, "circle", "d-origin")]
        self.assertEqual(
            [classes(entry) for entry in entries],
            [["d-path-1"], ["d-path-2"], ["d-path-4"], ["d-danger"]],
        )
        for entry in entries:
            self.assertEqual(len(having(entry, "path", "d-line")), 1)
            self.assertEqual(classes(having(entry, "circle", "d-origin")[0])[1:], classes(entry))

    def test_long_names_wrap(self):
        spec = drawn_spec()
        for number, path in enumerate(spec["paths"]):
            path["name"] = f"{number} " + "W" * 26
        for target in TARGET_SIZES:
            for name, svg in self.files(spec, target).items():
                with self.subTest(name, target=target):
                    self.assertEqual(check_layout(svg).issues, ())
        for number in range(4):
            self.assertIn(f"{number} WWW", self.legend(self.files(spec)["architecture.svg"]))


class TestDetails(DrawnCase):
    def test_files(self):
        files = self.files()
        self.assertEqual(
            list(files),
            ["architecture.svg", "flowchart.svg", "flowchart-2.svg", "flowchart-3.svg"],
        )
        main, payment, skip = (shown(files[name]) for name in list(files)[1:])
        self.assertIn("Chart 2: How a payment is taken", payment)
        self.assertIn("Ask *", payment)
        self.assertIn("Ask: PAY_AUTO=1", payment)
        self.assertIn("The bank is away: It ends.", payment)
        self.assertIn("Cards only.", payment)
        self.assertNotIn("Only on weekdays.", payment)
        self.assertIn("Chart 3: What the flag does", skip)
        for text in ("Can be bypassed", "Left out", "bank", "Cards"):
            self.assertNotIn(text, skip)
        for text in ("Admin", "Full disk", "Only on weekdays.", "Approved?: Flag --yes"):
            self.assertIn(text, main)
            self.assertNotIn(text, payment + skip)
        self.assertNotIn("bank", main)
        for text in (main, payment, skip):
            self.assertIn("Written by a person", text)

    def test_undeclared_omissions(self):
        spec = drawn_spec()
        del spec["omitted"]
        for svg in self.files(spec).values():
            self.assertIn("Not declared by the blueprint", shown(svg))

    def test_no_links_in_a_figure(self):
        for svg in self.files().values():
            self.assertNotRegex(svg, r"<a\b|href|data-|tabindex|\[data")

    def test_every_figure_is_clean(self):
        for name in BUILTIN_PRESETS:
            profile = load_profile(name)
            for theme in THEMES:
                for target in TARGET_SIZES:
                    for file, svg in self.files(None, target, profile, theme).items():
                        with self.subTest(file, name=name, theme=theme, target=target):
                            self.assertEqual(lint_artifact(svg, profile), [])
                            self.assertEqual(check_layout(svg).issues, ())
                            if target == "slides":
                                root = ElementTree.fromstring(svg)
                                self.assertEqual(
                                    (root.get("width"), root.get("height")), ("1600", "900")
                                )

    def test_same_input_same_output(self):
        self.assertEqual(self.files(), self.files())

    def test_report(self):
        page = build_atlas(self.repo, arch_spec=drawn_spec())["report.html"]
        self.assertEqual(lint_artifact(page, load_profile()), [])
        self.assertTrue(check_layout(page).strict_valid)
        flow = flow_panel(page)
        places = [flow.index(f'id="chart-{number}"') for number in (1, 2, 3)]
        self.assertEqual(places, sorted(places))
        main = flow[places[0] : places[1]]
        self.assertEqual(main.count('<svg class="diagram-svg"'), 1)
        self.assertIn("</article>", main)
        self.assertNotIn('id="chart-4"', page)
        for text, count in (
            ("Chart 2: How a payment is taken</h2>", 1),
            ("The bank is away: It ends.", 1),
            ("Cards only.", 1),
            ("Full disk: Ends the run", 1),
        ):
            self.assertEqual(flow.count(text), count, text)
        tags = Page(flow).tags
        links = [attrs for tag, attrs in tags if tag == "a" and "data-node" in attrs]
        self.assertEqual([link["href"] for link in links], ["#chart-2", "#chart-3", "#chart-2"])
        self.assertEqual(links[0]["aria-label"], "Take the payment. See chart 2")
        self.assertNotIn("data-area", links[0])
        ids = re.findall(r'<[^>]* id="([^"]*)"', page)
        self.assertEqual(len(ids), len(set(ids)))
        # Nodes of a detail lead to their area too.
        self.assertIn('data-area="db"', flow.partition('id="chart-2"')[2])

    def test_arrows_tell_which_boxes_they_touch(self):
        page = build_atlas(self.repo, arch_spec=drawn_spec())["report.html"]
        for drawing in re.findall(r'<svg class="diagram-svg".*?</svg>', page, re.DOTALL):
            boxes = re.findall(r'data-node="(\d+)"', drawing)
            self.assertEqual(sorted(map(int, boxes)), list(range(len(boxes))))
            ends = re.findall(r'data-from="(\d+)" data-to="(\d+)"', drawing)
            self.assertTrue(ends)
            self.assertTrue({end for pair in ends for end in pair} <= {*boxes})
        # Whatever fades does so by the script only, and not with reduced motion.
        self.assertNotRegex(page.partition("</style>")[0], r'class="[^"]*faded')
        inside = page.partition("(prefers-reduced-motion: no-preference) {")[2].partition("\n}")[0]
        self.assertIn(".faded { opacity", inside)
        self.assertEqual(page.count(".faded {"), 1)

    def test_other_reports(self):
        reports = render_reports(self.content(drawn_spec()), load_profile())
        for row in (
            "| Flow, chart 2 | Ask | PAY\\_AUTO=1 |",
            "| 2 | How a payment is taken | Repair | "
            "Take the payment (Main chart), Log it (Chart 3) |",
            "| 3 | What the flag does |  | Skip it (Main chart) |",
            "| failure | The bank is away. | It ends. |  |",
        ):
            self.assertIn(f"\n{row}\n", reports["report.md"])
        charts = json.loads(reports["graph.json"])["flow_charts"]
        self.assertEqual([chart["number"] for chart in charts], [1, 2, 3])
        self.assertEqual(charts[1]["title"], "How a payment is taken")
        self.assertEqual([node["id"] for node in charts[2]["nodes"]], ["a1", "a2", "a3"])
        plain = json.loads(build_atlas(self.repo, arch_spec=blueprint())["graph.json"])
        self.assertNotIn("flow_charts", plain)

    def test_markdown_report_draws_the_details(self):
        spec = drawn_spec()
        payment = spec["flow"]["details"][0]
        payment["nodes"][2]["subtitle"] = "At the desk"
        report = build_atlas(self.repo, arch_spec=spec)["report.md"]
        inside = report.partition("### Detail charts of the flow")[2]
        first, second = inside.split("\n#### ")[1:]
        self.assertTrue(first.startswith("Chart 2: How a payment is taken\n\nNote: Cards only.\n"))
        self.assertTrue(second.startswith("Chart 3: What the flag does\n\n```mermaid\n"))
        for line in (
            'n_p1(["Card is entered"])',
            'n_p2{"Accepted?"}',
            'n_p3["Ask: At the desk"]',
            'n_p1 -->|"Main path"| n_p2',
            'n_p2 -->|"unsure (A person decides)"| n_p3',
            'n_p2 -->|"no (Failure or stop)"| n_p4',
        ):
            self.assertIn(f"\n    {line}\n", first)
        self.assertIn('\n    n_a2["Log it (see chart 2)"]\n', second)
        self.assertNotIn("####", build_atlas(self.repo, arch_spec=blueprint())["report.md"])

    def test_markdown_report_escapes_the_details(self):
        evil = '"] ``` # <img src=x> | `y`'
        spec = drawn_spec()
        spec["paths"][1]["name"] = evil[:40]
        chart = spec["flow"]["details"][0]
        chart["title"] = chart["note"] = evil
        chart["nodes"][0] |= {"label": evil, "subtitle": evil}
        chart["edges"][0]["label"] = evil
        report = build_atlas(self.repo, arch_spec=spec)["report.md"]
        self.assertNotIn("<img", report)
        # The three diagrams of the code and the two details, each opened and closed.
        self.assertEqual(len(re.findall("(?m)^```", report)), 10)

    def test_names_of_a_session(self):
        session = refine_session(
            create_session(self.repo),
            feedback="",
            overrides_patch={"rename_areas": {"db": "core", "core": "db"}},
        )
        content = self.content(drawn_spec(), session=session)
        flow = content.arch_spec["flow"]
        self.assertEqual(flow["nodes"][2]["area"], "db")
        self.assertEqual(flow["details"][0]["nodes"][1]["area"], "core")

    def test_older_charts_are_named_and_kept(self):
        out = self.root / "out"
        path = self.repo / ".atlas-arch.json"
        command = ("export-images", self.repo, "--format", "svg", "--out", out)
        path.write_text(json.dumps(drawn_spec()), encoding="utf-8")
        status, printed, errors = run_cli(*command)
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("flowchart-3.svg", printed)
        (out / "flowchart-2.png").write_bytes(b"x")
        (out / "flowchart-notes.svg").write_bytes(b"x")
        spec = drawn_spec()
        spec["flow"]["details"].pop()
        spec["flow"]["nodes"][5] = {"id": "auto", "label": "Skip it"}
        path.write_text(json.dumps(spec), encoding="utf-8")
        status, _, errors = run_cli(*command)
        self.assertEqual(status, 0)
        self.assertIn("flowchart-2.png, flowchart-3.svg\n", errors)
        self.assertNotIn("flowchart-2.svg", errors)
        self.assertNotIn("flowchart-notes", errors)
        self.assertTrue((out / "flowchart-3.svg").is_file())
        # A run that writes no charts says nothing of them.
        self.assertEqual(run_cli(self.repo, "--out", out)[2], NO_CONFIG_NOTICE)
        self.assertEqual(older_charts(self.root / "missing", ["flowchart.svg"]), "")

    def test_panels_alone(self):
        spec = drawn_spec()
        content = self.content(spec)
        paths = paths_from_blueprint(spec)
        architecture = build_architecture_diagram(content.graph, content.system_map, arch_spec=spec)
        self.assertIn('class="d-path-4"', render_architecture_panel(architecture, paths))
        flow = flow_from_blueprint(spec["flow"])
        panel = render_flowchart_panel(flow, paths)
        self.assertIn("See chart 3", panel)
        self.assertNotIn("<a ", panel)
        shapes = flow_view._place(flow, paths, flow_view.numbered_details(flow))[2]
        for shape in shapes:
            lines = flow_view._text_lines(shape)
            self.assertLessEqual(sum(height for _, height, _ in lines), shape.height - 16)


class TestRoomOnASlide(unittest.TestCase):
    def notes(self, bypasses, omissions, guarantees, loops=2, words=6):
        def items(name, count):
            return tuple(f"{name}{n} " + "word " * words for n in range(count))

        sections = (
            Section("Can be bypassed", items("Bypass", bypasses), "*", rank=2),
            Section("Left out", items("Omission", omissions), rank=1),
            Section("Guarantees", items("Rule", guarantees)),
            Section("Import loop", items("Loop", loops)),
        )
        return DiagramNotes((), "", sections, "Origin")

    def test_bypasses_go_last(self):
        for bypasses, omissions, guarantees in ((3, 9, 9), (9, 9, 9), (1, 1, 1), (12, 2, 5)):
            notes = self.notes(bypasses, omissions, guarantees)
            seen = set()
            for at_most in (*range(40, 260, 12), *range(260, 900, 36)):
                markup = draw_notes(notes, 1400, at_most).markup
                kept = {
                    name: len(re.findall(rf">{name}\d+ ", markup))
                    for name in ("Bypass", "Omission", "Rule", "Loop")
                }
                seen.add(tuple(kept.values()))
                with self.subTest(at_most=at_most, kept=kept):
                    if kept["Bypass"] < bypasses:
                        self.assertEqual(kept["Omission"] + kept["Rule"] + kept["Loop"], 0)
                    if kept["Omission"] < min(omissions, 6):
                        self.assertEqual(kept["Rule"] + kept["Loop"], 0)
            self.assertGreaterEqual(len(seen), 3)

    def test_document_has_six(self):
        markup = draw_notes(self.notes(9, 9, 9), 1200).markup
        for name in ("Bypass", "Omission", "Rule"):
            self.assertEqual(len(re.findall(rf">{name}\d+ ", markup)), 6)
        self.assertEqual(markup.count("and 3 more in the report"), 3)


class TestSentences(Case):
    def test_joined_sentences(self):
        spec = blueprint(
            omitted=[{"what": "Coupons are not shown.", "reason": "They are rare."}],
            guarantees=[
                {"text": "Nothing is lost.", "bypass": "LOG=0"},
                {"text": "Is it safe?", "bypass": "Hope"},
                {"text": "All is logged", "bypass": "none"},
            ],
        )
        spec["nodes"][1]["title"] = "It is approved."
        reports = build_atlas(self.repo, arch_spec=spec)
        architecture, flow = self.texts(spec)
        for text in (architecture, flow, reports["report.html"]):
            self.assertIn("Coupons are not shown: They are rare.", text)
            self.assertNotIn(".:", text)
        for text in (architecture, reports["report.html"]):
            self.assertIn("Nothing is lost. Unless: LOG=0", text)
            self.assertIn("Is it safe? Unless: Hope", text)
            self.assertIn("It is approved: AUTO_APPROVE, off by default", text)
            self.assertNotIn("Unless: none", text)


# -- Colors ----------------------------------------------------------------

# Worked out here again, apart from the code of Atlas. Machado et al. 2009, full severity.
VISION = {
    "normal": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
}


def linear(color):
    channels = (int(color[start : start + 2], 16) / 255 for start in (1, 3, 5))
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]


def contrast(first, second):
    def luminance(color):
        return sum(a * b for a, b in zip((0.2126, 0.7152, 0.0722), linear(color), strict=True))

    low, high = sorted(map(luminance, (first, second)))
    return (high + 0.05) / (low + 0.05)


def oklab(color, matrix):
    r, g, b = (
        min(1, max(0, sum(x * y for x, y in zip(row, linear(color), strict=True))))
        for row in matrix
    )
    l, m, s = (  # noqa: E741
        math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b),
        math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b),
        math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b),
    )
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


class TestColors(TempDirCase):
    def load(self, data, name="p.json"):
        path = self.root / name
        path.write_text(json.dumps({"schema_version": 2, **data}), encoding="utf-8")
        return load_profile(path)

    def paths(self, profile, theme="light"):
        tokens = getattr(profile.filled(), theme)
        return [getattr(tokens, name) for name in PATH_COLORS]

    def test_built_in_colors(self):
        for name, light, dark in (
            ("yggdrasil", "#a87400 #2a78d6 #6b2fa0", "#8f7a1e #6c9af6 #8f5fc0"),
            ("claude-editorial", "#a37f00 #2a78d6 #6b2fa0", "#e0b020 #3b86e0 #d9a0f2"),
            ("parchment", "#a37f00 #2a78d6 #6b2fa0", "#e0b020 #3b86e0 #d9a0f2"),
            ("cool-editorial", "#a87400 #2a78d6 #6b2fa0", "#f2d24a #3f92f5 #dcb0f5"),
        ):
            for theme, expected in (("light", light), ("dark", dark)):
                profile = load_profile(name)
                tokens = getattr(profile.filled(), theme)
                colors = self.paths(profile, theme)
                with self.subTest(name, theme=theme):
                    self.assertEqual(colors, [tokens.ink, *expected.split()])
                    for color in colors:
                        self.assertGreaterEqual(contrast(color, tokens.paper), 3)
                    for pair in combinations([*colors, tokens.danger], 2):
                        for matrix in VISION.values():
                            distance = 100 * math.dist(*(oklab(color, matrix) for color in pair))
                            self.assertGreaterEqual(distance, 8, pair)
                    self.assertFalse([m for m in weak_contrast(profile) if "path_" in m])

    def test_each_token_alone(self):
        default = self.paths(load_profile())
        for index, name in enumerate(PATH_COLORS):
            profile = self.load({"light": {name: "#0a5c36"}})
            expected = [*default[:index], "#0a5c36", *default[index + 1 :]]
            self.assertEqual(self.paths(profile), expected)
            self.assertEqual(self.paths(profile, "dark"), self.paths(load_profile(), "dark"))

    def test_left_out_colors_come_from_the_parent(self):
        self.load({"light": {"path_3": "#0a5c36", "path_1": "#334455"}}, "company.json")
        child = self.load({"extends": "company.json", "light": {"path_2": "#804000"}})
        self.assertEqual(self.paths(child), ["#334455", "#804000", "#0a5c36", "#6b2fa0"])
        cool = self.load({"extends": "cool-editorial", "dark": {"path_4": "#ffffff"}})
        self.assertEqual(self.paths(cool, "dark"), ["#f5f5f5", "#f2d24a", "#3f92f5", "#ffffff"])

    def test_the_main_path_follows_the_ink(self):
        self.load({"light": {"ink": "#202020"}}, "company.json")
        self.assertEqual(self.paths(self.load({"extends": "company.json"}))[0], "#202020")
        child = self.load({"extends": "company.json", "light": {"ink": "#303030"}})
        self.assertEqual(self.paths(child)[0], "#303030")

    def test_a_paper_of_the_other_theme(self):
        other = self.paths(load_profile(), "dark")
        dark = {"paper": "#101820", "ink": "#ffffff"}
        for parent in BUILTIN_PRESETS:
            profile = self.load({"extends": parent, "light": dark}, "company.json")
            self.assertEqual(self.paths(profile), ["#ffffff", *other[1:]])
            for color in self.paths(profile):
                self.assertGreaterEqual(contrast(color, "#101820"), 3)
            # A color that it sets stays, also a weak one, and a child has the same.
            own = self.load(
                {"extends": parent, "light": {**dark, "path_3": "#223"}}, "company.json"
            )
            self.assertEqual(self.paths(own), ["#ffffff", other[1], "#223", other[3]])
            self.assertEqual(self.paths(self.load({"extends": "company.json"})), self.paths(own))
        light = self.load({"dark": {"paper": "#ffffff", "ink": "#111111"}})
        self.assertEqual(self.paths(light, "dark"), ["#111111", *self.paths(load_profile())[1:]])
        # Back on a light paper, the light colors can be seen again.
        self.load({"light": dark}, "company.json")
        back = self.load({"extends": "company.json", "light": {"paper": "#ffffff"}})
        self.assertEqual(self.paths(back)[1:], self.paths(load_profile())[1:])
        # Without an ink of its own, the main path can be seen as well.
        for parent in BUILTIN_PRESETS:
            for theme, there in (("light", "dark"), ("dark", "light")):
                paper = getattr(load_profile(), there).paper
                given: dict = {"extends": parent, theme: {"paper": paper}}
                profile = self.load(given, "company.json")
                with self.subTest(parent, theme=theme):
                    self.assertEqual(self.paths(profile, theme), self.paths(load_profile(), there))
                    for color in self.paths(profile, theme):
                        self.assertGreaterEqual(contrast(color, paper), 3)
                    child = self.load({"extends": "company.json"})
                    self.assertEqual(self.paths(child, theme), self.paths(profile, theme))
                    # It follows the ink again once a child has one that suits the paper.
                    ink = "#fefefe" if theme == "light" else "#010101"
                    child = self.load({"extends": "company.json", theme: {"ink": ink}})
                    self.assertEqual(
                        self.paths(child, theme), [ink, *self.paths(profile, theme)[1:]]
                    )
                    # One that a profile sets is used, also a weak one.
                    given[theme]["path_1"] = paper
                    own = self.load(given)
                    self.assertEqual(self.paths(own, theme)[0], paper)
        # A profile that no file describes.
        claude = BUILTIN_PRESETS["claude-editorial"].light
        bare = replace(claude, paper="#000", path_2=None, path_3=None, path_4=None)
        self.assertEqual(self.paths(replace(load_profile(), light=bare)), other)

    def test_weak_and_similar_colors_are_named(self):
        profile = self.load(
            {"light": {"path_2": "#e8e0c8", "path_3": "#8a4037"}, "dark": {"path_4": "#6c9af0"}}
        )
        self.assertEqual(self.paths(profile)[1:3], ["#e8e0c8", "#8a4037"])
        messages = "\n".join(weak_contrast(profile))
        self.assertRegex(messages, r"light theme: path_2 \(#e8e0c8\) on paper .* below 3:1")
        self.assertRegex(messages, r"light theme: path_3 \(#8a4037\) and danger \(#883e35\)")
        self.assertRegex(messages, r"dark theme: path_3 \(#6c9af6\) and path_4 \(#6c9af0\)")
        self.assertEqual(len(messages.splitlines()), 3, messages)
        # These two only look alike to some readers.
        profile = self.load({"light": {"path_2": "#5f7a1e", "path_3": "#a0621e"}})
        self.assertRegex("\n".join(weak_contrast(profile)), "path_2 .*path_3 .* with (prot|deut)")

    def test_unsafe_colors_are_refused(self):
        for value in ("red", "#12", 1, "#fff;}"):
            for more in ({}, {"paper": "#000000"}):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "path_2"):
                    self.load({"light": {"path_2": value, **more}})
        with self.assertRaisesRegex(ValueError, "needs schema_version 2 for: light.path_1"):
            self.load({"schema_version": 1, "light": {"path_1": "#000000"}})
        with self.assertRaisesRegex(ValueError, "unknown keys"):
            self.load({"light": {"path_5": "#000000"}})

    def test_template_offers_the_tokens(self):
        for parent in BUILTIN_PRESETS:
            template = create_profile_template("acme", extends=parent)
            for theme in THEMES:
                self.assertEqual(list(template[theme]), list(PATH_COLORS))
            profile = self.load(template)
            for theme in THEMES:
                self.assertEqual(
                    self.paths(profile, theme), self.paths(load_profile(parent), theme)
                )
        self.assertIn(
            "| `--path-2` | `#a87400` | `#8f7a1e` |", render_style_guide_md(load_profile())
        )


class TestProfileInUse(DrawnCase):
    def test_figures_and_report_have_the_colors(self):
        (self.repo / ".atlas-arch.json").write_text(json.dumps(drawn_spec()), encoding="utf-8")
        design = self.repo / ".atlas-design.json"
        data = {"schema_version": 2, "name": "x", "light": {"path_2": "#fafafa"}}
        design.write_text(json.dumps(data), encoding="utf-8")
        out = self.root / "out"
        status, _, errors = run_cli("export-images", self.repo, "--format", "svg", "--out", out)
        self.assertEqual(status, 0)
        self.assertIn("atlas: warning: light theme: path_2 (#fafafa) on paper", errors)
        self.assertEqual(run_cli(self.repo, "--out", out)[0], 0)
        for name in ("architecture.svg", "flowchart.svg", "flowchart-2.svg", "report.html"):
            text = (out / name).read_text(encoding="utf-8")
            self.assertIn("#fafafa", text)
            self.assertEqual(run_cli("check-style", out / name, "--design", design)[0], 0)
            self.assertEqual(run_cli("check-layout", out / name, "--strict")[0], 0)
        self.assertEqual(run_cli("check-style", out / "architecture.svg")[0], 1)


if __name__ == "__main__":
    unittest.main()
