import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import dione  # noqa: E402
from repo_atlas.arch_view import ARCH_FILENAME  # noqa: E402
from repo_atlas.brief import load_brief  # noqa: E402
from repo_atlas.cli import main  # noqa: E402
from repo_atlas.design import BUILTIN_PRESETS  # noqa: E402
from repo_atlas.export import export_figures  # noqa: E402
from repo_atlas.layout_check import (  # noqa: E402
    LayoutIssue,
    LayoutReport,
    _path_lines,
    check_layout,
)
from repo_atlas.render import load_content, render_reports  # noqa: E402
from repo_atlas.system_map import AREAS_FILENAME  # noqa: E402


def svg(*parts, view="0 0 600 400", attributes=""):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}" {attributes}>'
        f'{"".join(parts)}</svg>'
    )


def node(name, x, y, width=100, height=60, title="Node"):
    return (
        f'<g class="a-service"><title>{name}</title><rect class="d-box" x="{x}" y="{y}" '
        f'width="{width}" height="{height}" rx="4"/><text class="d-title" x="{x + 14}" '
        f'y="{y + 35}">{title}</text></g>'
    )


def edge(name, path, extra=""):
    return f'<g class="d-primary"><title>{name}</title><path class="d-line" d="{path}"/>{extra}</g>'


def pill(text, x, y, width=60):
    return (
        f'<rect class="d-pill" x="{x}" y="{y}" width="{width}" height="16" rx="8"/>'
        f'<text class="d-mono" x="{x + width / 2}" y="{y + 12}" text-anchor="middle">{text}</text>'
    )


A, B, C = node("A", 20, 100), node("B", 220, 100), node("C", 420, 100)


class LayoutCase(unittest.TestCase):
    def check(self, markup, *expected):
        """Compare the rule and the element of every issue."""
        report = check_layout(markup)
        found = [(issue.rule, issue.element_id) for issue in report.issues]
        self.assertEqual(found, list(expected), report.issues)
        for issue in report.issues:
            severe = issue.rule in ("box-overlap", "out-of-frame")
            self.assertEqual(issue.severity, "error" if severe else "warning")
            self.assertTrue(issue.message)
            self.assertTrue(issue.suggested_fix)
        return report


class TestReport(unittest.TestCase):
    def test_validity_and_dict(self):
        warning = LayoutIssue("Flow", "pill-overlap", "warning", "x", "m", "f")
        error = replace(warning, rule="box-overlap", severity="error")
        for issues, valid, strict in (
            ((), True, True),
            ((warning,), True, False),
            ((warning, error), False, False),
        ):
            report = LayoutReport("a.svg", 1, issues)
            self.assertEqual((report.valid, report.strict_valid), (valid, strict))
            data = report.to_dict()
            self.assertEqual(json.loads(json.dumps(data)), data)
            self.assertEqual(data["issues"], [issue.to_dict() for issue in issues])
        self.assertEqual(
            warning.to_dict(),
            {
                "diagram": "Flow",
                "rule": "pill-overlap",
                "severity": "warning",
                "element_id": "x",
                "message": "m",
                "suggested_fix": "f",
            },
        )
        with self.assertRaises(FrozenInstanceError):
            warning.rule = "x"

    def test_exported_by_dione(self):
        self.assertIs(dione.LayoutIssue, LayoutIssue)
        self.assertIs(dione.LayoutReport, LayoutReport)
        self.assertIs(dione.check_layout, check_layout)


class TestBoxOverlap(LayoutCase):
    def test_overlap(self):
        report = self.check(svg(A, node("B", 100, 110)), ("box-overlap", "B"))
        self.assertIn("20 px x 50 px", report.issues[0].message)
        self.assertIn("20 px right", report.issues[0].suggested_fix)

    def test_tolerance(self):
        self.check(svg(A, node("B", 119, 100)))
        self.check(svg(A, node("B", 118.5, 100)), ("box-overlap", "B"))
        self.check(svg(A, node("B", 30, 159)))

    def test_shapes(self):
        rect = '<rect id="r" x="100" y="100" width="100" height="60"/>'
        for other in (
            '<polygon id="o" points="230,90 280,130 230,170 180,130"/>',
            '<ellipse id="o" cx="230" cy="130" rx="50" ry="30"/>',
            '<rect id="o" x="180" y="100" width="100" height="60" rx="30"/>',
        ):
            with self.subTest(other=other):
                self.check(svg(rect, other), ("box-overlap", "o"))

    def test_nested_nodes_are_an_overlap_but_frames_are_not(self):
        self.check(svg(A, node("B", 30, 110, 60, 30, "x")), ("box-overlap", "B"))
        frame = '<rect x="10" y="60" width="350" height="150"/>'
        zone = '<rect class="a-zone" x="10" y="60" width="150" height="150"/>'
        grid = '<rect width="100%" height="100%" fill="url(#dots)"/>'
        self.check(svg(grid, frame, zone, A, B))

    def test_badge_in_a_node(self):
        for style in ('class="a-badge"', ""):
            badge = f'<rect {style} x="30" y="105" width="40" height="22"/></g>'
            self.check(svg(A.replace("</g>", badge)))

    def test_transform(self):
        moved = f'<g transform="translate(-100 0)">{B}</g>'
        self.check(svg(node("A", 40, 100), moved), ("box-overlap", "B"))
        scaled = f'<g transform="matrix(2 0 0 2 0 0)">{node("S", 100, 60)}</g>'
        self.check(svg(B, scaled), ("box-overlap", "S"))
        self.check(
            svg(B, f'<g transform="translate(100, 100) scale(0.5)">{B}</g>'),
            *([("box-overlap", "B")]),
        )


class TestOutOfFrame(LayoutCase):
    def test_node(self):
        report = self.check(svg(node("A", 520, 100)), ("out-of-frame", "A"))
        self.assertIn("20 px at the right", report.issues[0].message)
        self.assertIn('"0 0 620 400"', report.issues[0].suggested_fix)
        self.check(svg(node("A", -10, 350)), ("out-of-frame", "A"))

    def test_tolerance_and_origin(self):
        self.check(svg(node("A", 501, 100)))
        self.check(svg(node("A", -40, 100), view="-50 0 600 400"))

    def test_pill_and_text(self):
        self.check(svg(pill("yes", 545, 20)), ("out-of-frame", "yes"))
        text = '<text x="590" y="20" font-size="12">outside</text>'
        self.check(svg(text), ("out-of-frame", "outside"))
        self.check(svg(text.replace("<text", '<text text-anchor="end"')))
        self.check(svg('<text x="10" y="2">above</text>'), ("out-of-frame", "above"))

    def test_hidden_and_definitions(self):
        outside = '<rect class="d-box" x="900" y="0" width="90" height="50"/>'
        self.check(svg(f"<defs>{outside}</defs>", f'<g display="none">{outside}</g>'))


class TestEdgeCrossesNode(LayoutCase):
    crossing = ("edge-crosses-node", "From A to C")

    def test_crossing(self):
        for shape in (
            '<path class="d-line" d="M120 130L420 130"/>',
            '<path class="d-line" d="m120 130h300"/>',
            '<path class="d-line" d="M120 130C200 100 300 160 420 130"/>',
            '<polyline points="120,130 300,130 420,130" fill="none"/>',
            '<line x1="120" y1="130" x2="420" y2="130"/>',
        ):
            with self.subTest(shape=shape):
                group = f"<g><title>From A to C</title>{shape}</g>"
                report = self.check(svg(A, B, C, group), self.crossing)
                self.assertIn("'B'", report.issues[0].message)
                self.assertIn("y=100", report.issues[0].suggested_fix)

    def test_around(self):
        self.check(
            svg(A, B, C, edge("From A to C", "M120 130L170 130L170 80L400 80L400 130L420 130"))
        )
        # Along the border is not through the inside.
        self.check(svg(A, B, C, edge("From A to C", "M120 100L420 100")))

    def test_endpoints(self):
        self.check(svg(A, B, edge("e", "M117 130L223 130")))
        self.check(svg(A, B, edge("e", "M124 130L216 130")))
        # The line stops where the arrowhead begins, which leads to the target.
        for tip in (
            '<path class="d-head" d="M220 130L212 126L212 134z"/>',
            '<polygon points="220,130 212,126 212,134"/>',
        ):
            self.check(svg(A, B, edge("e", "M120 130L212 130", tip)))

    def test_icon_in_a_node_is_no_edge(self):
        icon = '<path d="M100 105L110 115"/></g>'
        self.check(svg(A.replace("</g>", icon)))


class TestLabelOverflow(LayoutCase):
    def test_node_and_pill(self):
        report = self.check(
            svg(node("A", 20, 100, title="A title that is too long")), ("label-overflow", "A")
        )
        self.assertIn("shorten it to about", report.issues[0].suggested_fix)
        self.check(svg(pill("much too long", 100, 100)), ("label-overflow", "much too long"))
        self.check(svg(pill("command", 100, 100)))

    def test_diamond_is_narrow_above_its_middle(self):
        diamond = '<polygon class="d-box" id="d" points="200,100 300,150 200,200 100,150"/>'
        text = '<text class="d-title" x="200" y="{}" text-anchor="middle">Is it whole?</text>'
        self.check(svg(diamond, text.format(155)))
        self.check(svg(diamond, text.format(125)), ("label-overflow", "d"))

    def test_text_that_starts_too_far_right(self):
        box = '<rect class="d-box" id="b" x="100" y="100" width="100" height="60"/>'
        report = self.check(
            svg(box, '<text class="d-title" x="180" y="130">Node</text>'), ("label-overflow", "b")
        )
        self.assertIn("inwards", report.issues[0].suggested_fix)

    def test_truncated_title(self):
        for title in ("Node…", "Node..."):
            self.check(svg(node("A", 20, 100, title=title)), ("label-overflow", "A"))
        subtitle = '<text class="d-sub" x="34" y="150">more…</text></g>'
        self.check(svg(A.replace("</g>", subtitle)))
        plain = '<rect x="20" y="20" width="200" height="60"/><text x="30" y="50">Abc…</text>'
        self.check(svg(plain), ("label-overflow", "Abc…"))

    def test_lines_of_a_text(self):
        lines = '<text x="30" y="130" font-size="12">{}</text>'
        box = '<rect id="b" x="20" y="100" width="100" height="60"/>'
        spans = '<tspan x="30">One short line</tspan><tspan x="30" dy="1.2em">and one more</tspan>'
        self.check(svg(box, lines.format(spans)))
        joined = "<tspan>One short line</tspan> <tspan>and one more</tspan>"
        self.check(svg(box, lines.format(joined)), ("label-overflow", "b"))


class TestPillOverlap(LayoutCase):
    def test_pills(self):
        self.check(svg(pill("one", 100, 100), pill("two", 150, 104)), ("pill-overlap", "two"))
        self.check(svg(pill("one", 100, 100), pill("two", 159, 100)))

    def test_node(self):
        report = self.check(svg(pill("one", 110, 120), A), ("pill-overlap", "one"))
        self.assertIn("10 px right", report.issues[0].suggested_fix)
        self.check(svg(A, pill("one", 119, 120)))

    def test_box_beside_a_line_is_a_pill(self):
        label = '<rect id="l" x="205" y="120" width="40" height="20"/>'
        self.check(svg(A, B, edge("e", "M120 130L220 130", label)), ("pill-overlap", "l"))


class TestDocuments(LayoutCase):
    def page(self, *diagrams):
        icon = '<svg class="icon" aria-hidden="true" viewBox="0 0 9 9"><path d="M0 0h99"/></svg>'
        return f"<!DOCTYPE html><html><body><br>{icon}{icon.join(diagrams)}" "</body></html>"

    def test_page(self):
        page = self.page(
            svg(A, attributes='aria-label="Architecture"'),
            "<script>'<svg viewBox=\"0 0 1 1\">'</script>",
            svg("&nbsp;", node("A", 580, 9), attributes='aria-label="Flowchart"'),
        )
        report = self.check(page, ("out-of-frame", "A"), ("out-of-frame", "Node"))
        self.assertEqual(report.diagrams_checked, 2)
        self.assertEqual({issue.diagram for issue in report.issues}, {"Flow"})

    def test_cards_of_the_map(self):
        def card(name, x, title):
            return (
                f'<div class="at card" data-area="{name}" style="left:{x}px;top:100px;'
                f'width:100px;height:60px"><h4 class="name">{title}</h4></div>'
            )

        line = '<g class="line w1" aria-label="A to C"><path d="M120 130L412 130"/></g>'
        lines = svg(line, attributes='class="at lines"')
        cards = card("A", 20, "A &amp; more") + card("B", 220, "B…") + card("C", 412, "C")
        report = self.check(
            self.page(lines + cards), ("edge-crosses-node", "edge 1"), ("label-overflow", "B")
        )
        self.assertEqual({issue.diagram for issue in report.issues}, {"Code Map"})

    def test_files_and_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "figure.svg")
            path.write_text(svg(node("A", 580, 9, title="")), encoding="utf-8-sig")
            for given in (path, str(path)):
                report = check_layout(given)
                self.assertEqual(report.source, str(path))
                self.assertEqual([issue.diagram for issue in report.issues], ["figure"])
            self.assertEqual(check_layout(path, source="x").source, "x")
        self.assertEqual(check_layout(svg()).source, "<memory>")

    def test_unusable(self):
        for text in (
            "",
            "<p>No diagram</p>",
            "<svg></svg>",
            svg(view="0 0 0 9"),
            svg()[:-6],
            svg("<g>"),
            svg("<b & c/>"),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_layout(text)
        with self.assertRaises(OSError):
            check_layout("no such file.svg")

    def test_deeply_nested(self):
        self.check(
            svg("<g>" * 3000, node("A", 580, 9, title=""), "</g>" * 3000),
            *([("out-of-frame", "A")]),
        )

    def test_paths(self):
        for data, points in (
            ("M1 2 3 4", [[(1, 2), (3, 4)]]),
            ("m1,2l3-4zl1 1", [[(1, 2), (4, -2), (1, 2)], [(1, 2), (2, 3)]]),
            ("M0 0A5 5 0 0110 10", [[(0, 0), (10, 10)]]),
            ("M0 0V5H.5.6", [[(0, 0), (0, 5), (0.5, 5), (0.6, 5)]]),
            ("M0 0L5 5L6 oops", [[(0, 0), (5, 5)]]),
            ("L5 5", []),
            ("", []),
        ):
            with self.subTest(data=data):
                self.assertEqual(_path_lines(data), points)
        smooth = _path_lines("M0 0Q5 10 10 0T20 0")[0]
        self.assertEqual(smooth[-1], (20, 0))
        self.assertAlmostEqual(min(y for _, y in smooth), -5)


class TestCommand(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(["check-layout", *map(str, args)])
        return status, out.getvalue(), err.getvalue()

    def test_exit_status_and_output(self):
        warning = svg(pill("one", 100, 100), pill("two", 150, 104))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "figure.svg")
            for markup, status, strict in (
                (svg(A), 0, 0),
                (warning, 0, 1),
                (svg(node("A", 580, 9)), 1, 1),
            ):
                path.write_text(markup, encoding="utf-8")
                report = check_layout(path)
                self.assertEqual(self.run_cli(path)[0], status)
                self.assertEqual(self.run_cli(path, "--strict")[0], strict)
                for options, expected in ((["--json"], status), (["--json", "--strict"], strict)):
                    code, out, err = self.run_cli(path, *options)
                    self.assertEqual((code, json.loads(out), err), (expected, report.to_dict(), ""))
            path.write_text(warning, encoding="utf-8")
            out = self.run_cli(path)[1]
            self.assertIn("warning: figure: [pill-overlap]", out)
            self.assertIn("fix: move the label", out)
            self.assertIn("0 error(s), 1 warning(s) in 1 diagram(s)", out)

    def test_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "page.html")
            for content in (b"<p>none</p>", b"<svg>\xff</svg>", b""):
                path.write_bytes(content)
                status, out, err = self.run_cli(path)
                self.assertEqual((status, out), (1, ""))
                self.assertIn("atlas: error:", err)
            self.assertEqual(self.run_cli(Path(folder, "missing.svg"))[0], 1)
            self.assertEqual(self.run_cli("")[0], 1)
        self.assertEqual(self.run_cli()[0], 2)


class TestOwnDiagrams(unittest.TestCase):
    """What Atlas draws of itself, with its blueprint and without."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        repo = Path(folder.name, "atlas")
        shutil.copytree(
            _ROOT / "src", repo / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info")
        )
        shutil.copy(_ROOT / ARCH_FILENAME, repo)
        # Every module has to be in an area, so these tests add the checker if it is in none.
        areas = json.loads((_ROOT / AREAS_FILENAME).read_text(encoding="utf-8"))
        if not any("layout_check.py" in area["paths"] for area in areas["areas"]):
            checks = next(area for area in areas["areas"] if "style_lint.py" in area["paths"])
            checks["paths"].append("layout_check.py")
        (repo / AREAS_FILENAME).write_text(json.dumps(areas), encoding="utf-8")
        cls.content = load_content(repo, brief=load_brief(repo_root=repo))

    def assert_no_errors(self, text, diagrams):
        report = check_layout(text)
        self.assertEqual(report.diagrams_checked, diagrams)
        self.assertEqual([i for i in report.issues if i.severity == "error"], [])
        self.assertTrue(report.valid)

    def test_report_and_figures(self):
        profile = BUILTIN_PRESETS["claude-editorial"]
        blueprint = self.content
        for content in (blueprint, replace(blueprint, arch_spec=None)):
            with self.subTest(blueprint=content.arch_spec is not None):
                self.assert_no_errors(render_reports(content, profile)["report.html"], 3)
                for target in ("design-doc", "slides"):
                    sized = replace(content, brief=replace(content.brief, target=target))
                    figures, _ = export_figures(sized, profile, png=False)
                    self.assertEqual(sorted(figures), ["architecture.svg", "flowchart.svg"])
                    for figure in figures.values():
                        self.assert_no_errors(figure.decode("utf-8"), 1)

    def test_no_shape_is_missed(self):
        # A checker that finds no shapes would have nothing to complain about either.
        profile = BUILTIN_PRESETS["claude-editorial"]
        content = self.content
        page = render_reports(content, profile)["report.html"]
        with mock.patch("repo_atlas.layout_check._check", return_value=iter(())) as check:
            check_layout(page)
        architecture, flow, code_map = (call.args[0] for call in check.call_args_list)
        self.assertEqual(
            [diagram.name for diagram in (architecture, flow, code_map)],
            ["Architecture", "Flow", "Code Map"],
        )
        spec = content.arch_spec
        for diagram, described in ((architecture, spec), (flow, spec["flow"])):
            self.assertEqual(len(diagram.of("node")), len(described["nodes"]))
            self.assertEqual(len(diagram.lines), len(described["edges"]))
            labels = [item for item in described["edges"] if item.get("label")]
            self.assertEqual(len(diagram.of("pill")), len(labels))
        self.assertEqual(len(code_map.of("node")), len(content.system_map.areas))
        drawn = [c for c in content.system_map.connections if c.drawn]
        self.assertGreater(len(code_map.lines), 0)
        self.assertLessEqual(len(code_map.lines), len(drawn))


if __name__ == "__main__":
    unittest.main()
