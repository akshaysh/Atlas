import json
import tempfile
import time
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest import mock

from atlas import dione
from atlas.output.design import BUILTIN_PRESETS
from atlas.output.export import export_figures, resolve_svg_standalone
from atlas.output.geometry import crossings, path_lines
from atlas.output.layout_check import (
    LayoutIssue,
    LayoutReport,
    check_layout,
)
from atlas.output.reports import render_reports
from atlas.project.brief import load_brief
from atlas.project.content import AtlasContent, load_content
from tests.helpers import ROOT, run_cli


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


class TestSmallText(LayoutCase):
    text = '<text x="40" y="60" font-size="{}">word</text>'

    def test_size_at_1600_px(self):
        # 12 px in a view of 3200 is 6 px on 1600.
        report = self.check(svg(self.text.format(12), view="0 0 3200 400"), ("small-text", "word"))
        message = report.issues[0].message
        self.assertIn("smallest text is 6 px high where the figure is 1600 px wide", message)
        self.assertIn("move a path into a detail chart", message)
        self.assertIn("never drop a failure, an approval, a bypass or a write", message)
        self.check(svg(self.text.format(15), view="0 0 3200 400"))
        self.check(svg(self.text.format(14.9), view="0 0 3200 400"), ("small-text", "word"))
        # A narrower drawing is not blown up.
        self.check(svg(self.text.format(7.5)))
        self.check(svg(self.text.format(7.4)), ("small-text", "word"))

    def test_the_smallest_text_counts_with_its_scale(self):
        small = f'<g transform="scale(0.5)">{self.text.format(12).replace("word", "tiny")}</g>'
        self.check(svg(self.text.format(12), small), ("small-text", "tiny"))
        self.check(svg(self.text.format(12), '<text x="9" y="9" font-size="0">none</text>'))

    def test_width_of_the_drawing(self):
        wide = svg(node("A", 100, 100), node("B", 3000, 100), view="0 0 4000 400")
        report = self.check(wide, ("small-text", "Node"))
        self.assertIn("the drawing itself is 3000 px wide and 60 px high", report.issues[0].message)

    def test_own_size_of_a_figure(self):
        text, view = self.text.format(12), "0 0 1600 900"
        for size, found in (
            ('width="800" height="450"', True),
            ('width="800px"', True),
            ('width="1600" height="450"', True),  # as high as it may be, it is 800 wide
            ('width="1100" height="619"', False),
            ('width="1200" height="675"', False),
            ('width="100%"', False),
            ('width="10in"', False),
            ('width="0"', False),
        ):
            with self.subTest(size):
                expected = [("small-text", "word")] if found else []
                self.check(svg(text, view=view, attributes=size), *expected)

    def test_figure_for_a_document(self):
        view, size = "0 0 1600 900", 'width="1200" height="675"'
        # 9 px on 1600 is 6.75 px on 1200, and 10 px is 7.5 px.
        small = svg(self.text.format(9), view=view, attributes=size)
        report = self.check(small, ("small-text", "word"))
        self.assertIn(" 6.7 px high where the figure is 1200 px wide", report.issues[0].message)
        self.check(svg(self.text.format(10), view=view, attributes=size))
        self.check(svg(self.text.format(9), view=view))
        profile = BUILTIN_PRESETS["claude-editorial"]
        figure = resolve_svg_standalone(svg(self.text.format(9), view=view), profile)
        self.check(figure, ("small-text", "word"))

    def test_the_architecture_needs_fewer_columns(self):
        for name, found in (("Architecture", True), ("Flowchart", False)):
            drawing = svg(self.text.format(7), attributes=f'aria-label="{name}"')
            message = self.check(drawing, ("small-text", "word")).issues[0].message
            self.assertEqual("fewer columns" in message, found)
            self.assertIn("never drop a failure", message)

    def test_slide(self):
        panel = svg(self.text.format(12), view="0 0 1200 1500")
        profile = BUILTIN_PRESETS["claude-editorial"]
        # 12 px of a drawing that is 1500 high is 7.2 px on a slide that is 900 high.
        slide = resolve_svg_standalone(panel, profile, width=1600, height=900)
        report = self.check(slide, ("small-text", "word"))
        self.assertIn(" 7.2 px high", report.issues[0].message)
        self.check(resolve_svg_standalone(panel, profile, width=1200))
        lower = panel.replace("1500", "1400")
        self.check(resolve_svg_standalone(lower, profile, width=1600, height=900))


class TestCrossings(LayoutCase):
    across = [(0.0, 50.0), (100.0, 50.0)]

    def test_what_is_a_crossing(self):
        for other, count in (
            ([(50, 0), (50, 100)], 1),
            ([(50, 100), (50, 0)], 1),
            ([(0, 0), (100, 100)], 1),
            ([(20, 0), (20, 90), (60, 90), (60, 0)], 2),
            ([(50, 0), (50, 50), (50, 100)], 1),  # with a point on the way
            ([(20, 0), (50, 50), (90, 100)], 1),  # a corner on the line
            ([(50, 0), (50, 50)], 0),  # touches
            ([(50, 0), (50, 50.5)], 0),
            ([(20, 0), (50, 50), (90, 0)], 0),  # touches with a corner
            ([(50, 0), (50, 50), (90, 50), (90, 0)], 0),  # on top of it for a while
            ([(0, 50), (100, 50)], 0),
            ([(0, 50), (0, 0)], 0),  # the same start
            ([(0, 0), (0, 100)], 0),  # through its start
            ([(100, 0), (100, 50)], 0),  # the same end
            ([(0, 60), (100, 60)], 0),
            ([(50, 0), (50, 0)], 0),
            ([(50, 0)], 0),
        ):
            with self.subTest(other):
                self.assertEqual(crossings(self.across, other), count)
                self.assertEqual(crossings(other, self.across), count)

    def test_a_line_that_goes_back_the_way_it_came(self):
        back = [(20, 50), (100, 50), (20, 50), (20, 90)]
        for other, count in (
            ([(0, 70), (100, 70)], 1),  # across the part after the way back
            ([(60, 50), (60, 90)], 0),  # touches the way there and back
            ([(200, 0), (200, 100)], 0),
        ):
            with self.subTest(other):
                self.assertEqual(crossings(back, other), count)
                self.assertEqual(crossings(other, back), count)
        lines = (
            '<polyline id="b" points="20,50 100,50 20,50 20,90" fill="none" stroke="#000"/>'
            '<polyline id="o" points="0,70 100,70" fill="none" stroke="#000"/>'
        )
        report = self.check(svg(lines, attributes='aria-label="Flowchart"'))
        self.assertEqual([(c.arrows, c.crossings) for c in report.lines], [(2, 1)])

    def grid(self, count, name="Flowchart", length=100):
        """``count`` level lines and as many upright ones, which cross if they are long."""
        lines = [edge(f"l{i}", f"M20 {30 + 9 * i}H{20 + length}") for i in range(count)]
        lines += [edge(f"u{i}", f"M{30 + 9 * i} 20V{20 + length}") for i in range(count)]
        return svg(*lines, attributes=f'aria-label="{name}"')

    def test_more_than_once_per_arrow(self):
        self.check(self.grid(2))  # 4 arrows and 4 crossings
        report = self.check(self.grid(3), ("many-crossings", "Flow"))
        message = report.issues[0].message
        self.assertIn("6 arrows cross each other 9 times", message)
        self.assertIn("move a path into a detail chart", message)
        self.assertIn("never drop a failure, an approval, a bypass or a write", message)
        self.assertEqual(
            report.to_dict()["lines"], [{"diagram": "Flow", "arrows": 6, "crossings": 9}]
        )
        self.check(self.grid(3, "Chart 2: Repair"), ("many-crossings", "Chart 2: Repair"))

    def test_lines_that_only_touch(self):
        ends = [edge(f"e{i}", f"M100 100L{20 + 30 * i} 20") for i in range(9)]
        touching = [edge(f"t{i}", f"M{20 + 30 * i} 200V100") for i in range(9)]
        along = edge("a", "M20 100H400")
        report = self.check(svg(*ends, *touching, along, attributes='aria-label="Flowchart"'))
        self.assertEqual([count.crossings for count in report.lines], [0])

    def test_the_architecture_has_a_hint_of_its_own(self):
        report = self.check(self.grid(3, "Architecture"), ("many-crossings", "Architecture"))
        self.assertIn("neighbouring columns", report.issues[0].message)
        self.assertIn("never drop a failure", report.issues[0].message)
        self.assertNotIn("detail chart", report.issues[0].message)
        self.assertEqual(
            report.to_dict()["lines"], [{"diagram": "Architecture", "arrows": 6, "crossings": 9}]
        )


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
                self.assertEqual(path_lines(data), points)
        smooth = path_lines("M0 0Q5 10 10 0T20 0")[0]
        self.assertEqual(smooth[-1], (20, 0))
        self.assertAlmostEqual(min(y for _, y in smooth), -5)


class TestRobustness(unittest.TestCase):
    def test_coordinates_that_are_too_large(self):
        for part in (node("A", 1e308, 0, 1e308), '<text x="1e308" font-size="1e308">abc</text>'):
            with self.subTest(part), self.assertRaisesRegex(ValueError, "too large"):
                check_layout(svg(part))

    def test_a_transform_that_is_one_long_word(self):
        start = time.perf_counter()
        check_layout(svg(f'<g transform="{"a" * 100_000}"/>'))  # took 47 seconds
        self.assertLess(time.perf_counter() - start, 5)


class TestCommand(unittest.TestCase):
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
                self.assertEqual(run_cli("check-layout", path)[0], status)
                self.assertEqual(run_cli("check-layout", path, "--strict")[0], strict)
                for options, expected in ((["--json"], status), (["--json", "--strict"], strict)):
                    code, out, err = run_cli("check-layout", path, *options)
                    self.assertEqual((code, json.loads(out), err), (expected, report.to_dict(), ""))
            path.write_text(warning, encoding="utf-8")
            out = run_cli("check-layout", path)[1]
            self.assertIn("warning: figure: [pill-overlap]", out)
            self.assertIn("fix: move the label", out)
            self.assertIn("0 error(s), 1 warning(s) in 1 diagram(s)", out)

    def test_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "page.html")
            for content in (b"<p>none</p>", b"<svg>\xff</svg>", b""):
                path.write_bytes(content)
                status, out, err = run_cli("check-layout", path)
                self.assertEqual((status, out), (1, ""))
                self.assertIn("atlas: error:", err)
            self.assertEqual(run_cli("check-layout", Path(folder, "missing.svg"))[0], 1)
            self.assertEqual(run_cli("check-layout", "")[0], 1)
        self.assertEqual(run_cli("check-layout")[0], 2)


class TestOwnDiagrams(unittest.TestCase):
    """What Atlas draws of itself, with its blueprint and without."""

    content: AtlasContent

    @classmethod
    def setUpClass(cls):
        cls.content = load_content(ROOT, brief=load_brief(repo_root=ROOT))

    def assert_no_errors(self, text, diagrams):
        report = check_layout(text)
        self.assertEqual(report.diagrams_checked, diagrams)
        self.assertEqual([i for i in report.issues if i.severity == "error"], [])
        self.assertTrue(report.valid)

    def test_report_and_figures(self):
        profile = BUILTIN_PRESETS["claude-editorial"]
        blueprint = self.content
        for content, details in ((blueprint, 1), (replace(blueprint, arch_spec=None), 0)):
            with self.subTest(blueprint=content.arch_spec is not None):
                self.assert_no_errors(render_reports(content, profile)["report.html"], 3 + details)
                names = ["architecture.svg", "flowchart-2.svg", "flowchart.svg"]
                if not details:
                    names.remove("flowchart-2.svg")
                for target in ("design-doc", "slides"):
                    sized = replace(content, brief=replace(content.brief, target=target))
                    figures, _ = export_figures(sized, profile, png=False)
                    self.assertEqual(sorted(figures), names)
                    for figure in figures.values():
                        self.assert_no_errors(figure.decode("utf-8"), 1)

    def test_own_blueprint_can_be_read(self):
        content, profile = self.content, BUILTIN_PRESETS["claude-editorial"]
        assert content.arch_spec is not None
        self.assertGreaterEqual(len(content.arch_spec["paths"]), 2)
        self.assertEqual(check_layout(render_reports(content, profile)["report.html"]).issues, ())
        for target in ("design-doc", "slides"):
            sized = replace(content, brief=replace(content.brief, target=target))
            for name, figure in export_figures(sized, profile, png=False)[0].items():
                with self.subTest(target, name=name):
                    self.assertEqual(check_layout(figure.decode("utf-8")).issues, ())

    def test_no_shape_is_missed(self):
        # A checker that finds no shapes would have nothing to complain about either.
        profile = BUILTIN_PRESETS["claude-editorial"]
        content = self.content
        page = render_reports(content, profile)["report.html"]
        with mock.patch("atlas.output.layout_check._check", return_value=iter(())) as check:
            check_layout(page)
        architecture, flow, detail, code_map = (call.args[0] for call in check.call_args_list)
        self.assertEqual(
            [diagram.name for diagram in (architecture, flow, code_map)],
            ["Architecture", "Flow", "Code Map"],
        )
        spec = content.arch_spec
        assert spec is not None
        [described_detail] = spec["flow"]["details"]
        self.assertEqual(detail.name, f"Chart 2: {described_detail['title']}")
        for diagram, described in (
            (architecture, spec),
            (flow, spec["flow"]),
            (detail, described_detail),
        ):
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
