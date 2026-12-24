import contextlib
import io
import json
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas.cli import main  # noqa: E402
from repo_atlas.design import BUILTIN_PRESETS, load_profile, render_tokens_css  # noqa: E402
from repo_atlas.models import Dependency, Flow, Module, ParseError, RepoGraph  # noqa: E402
from repo_atlas.render import render_html  # noqa: E402
from repo_atlas.style_lint import StyleViolation, lint_artifact, lint_file  # noqa: E402

CLAUDE = BUILTIN_PRESETS["claude-editorial"]
SHADOWS = replace(CLAUDE, layout=replace(CLAUDE.layout, allow_shadows=True))
CUSTOM = replace(
    CLAUDE, name="custom",
    light=replace(CLAUDE.light, accent="#ABC", danger="#11223344"),
    dark=replace(CLAUDE.dark, accent="rgb(1, 2, 3)"))
HOSTILE = ('<style>a{color:#bad;box-shadow:0 0}</style><filter fill="#123456">'
           '<script src="https://x.test/a.js"></script>')


def sample_graph(text="app"):
    return RepoGraph(
        repo_root=f"/tmp/{text}",
        modules=(Module(f"{text}.a", "a.py", text, "controller"),
                 Module(f"{text}.b", "b.py", text, "service")),
        dependencies=(Dependency(f"{text}.a", f"{text}.b"),
                      Dependency(f"{text}.b", f"{text}.a")),
        cycles=((f"{text}.a", f"{text}.b"),),
        flows=(Flow("http_route", text, f"{text}.a", f"{text}.a:f", (f"{text}.a:f",)),),
        parse_errors=(ParseError(text, text),),
    )


class LintCase(unittest.TestCase):
    def check(self, content, *rules, profile=CLAUDE):
        with self.subTest(content=content):
            found = lint_artifact(content, profile)
            self.assertEqual([v.rule for v in found], list(rules), found)


class TestStyleViolation(unittest.TestCase):
    def test_to_dict_and_frozen(self):
        violation = StyleViolation("r", "m")
        self.assertEqual(violation.to_dict(),
                         {"rule": "r", "message": "m", "line": None, "snippet": ""})
        with self.assertRaises(FrozenInstanceError):
            violation.rule = "x"


class TestExternalAssets(LintCase):
    def test_external(self):
        for content in (
                '<script src="https://cdn.test/a.js"></script>',
                "<SCRIPT SRC=HTTP://cdn.test/a.js></SCRIPT>",
                '<script src="//cdn.test/a.js"></script>',
                '<svg><script xlink:href="https://cdn.test/a.js"/></svg>',
                '<link rel="stylesheet" href=" https://cdn.test/a.css">',
                "<style>@import url(https://cdn.test/a;b.css);</style>",
                "<style>@IMPORT URL( 'http://cdn.test/a.css' ) print;</style>",
                '<style>@import "https://cdn.test/a.css";</style>',
                "<style>@import/**/url(https://cdn.test/a.css)",
                "<svg><style><![CDATA[@import url(https://cdn.test/a.css);]]></style></svg>",
                "@import url(https://cdn.test/a.css);",
                '<img src="https://cdn.test/a.png">',
                '<img srcset="a.png 1x, //cdn.test/b.png 2x">',
                '<iframe src="https://cdn.test"></iframe>',
                '<video poster="https://cdn.test/a.png"></video>',
                '<object data="https://cdn.test/a.svg"></object>',
                '<svg><image href="https://cdn.test/a.png"/></svg>',
                '<svg><use xlink:href="https://cdn.test/a.svg#b"/></svg>',
                '<svg><rect fill="url(https://cdn.test/a.svg#b)"/></svg>',
                '<svg><rect mask="url(//cdn.test/a.svg#b)"/></svg>',
                "<style>a { background: url(https://cdn.test/a.png) }</style>",
                "<style>@font-face { src: URL( '//cdn.test/a.woff2' ) }</style>",
                '<p style="background-image:url(https://cdn.test/a.png)">x</p>'):
            self.check(content, "no-external-assets")

    def test_local_or_inert(self):
        for content in (
                '<script src="a.js"></script><link href="/a.css">',
                "<style>@import url(a.css); /* @import url(https://x.test/a.css); */</style>",
                "<script>var s = '<link href=\"https://x.test\">';</script>",
                '<a href="https://x.test">https://x.test</a>',
                '<!-- <script src="https://x.test"></script> -->',
                '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                '<img src="a.png" srcset="b.png 2x" alt="https://x.test">',
                '<img src="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\'/%3E">',
                "@namespace url(http://www.w3.org/1999/xhtml);",
                "@namespace svg url(http://www.w3.org/2000/svg);",
                "a { background: url(a.png); content: 'url(https://x.test)' }"):
            self.check(content)


class TestShadows(LintCase):
    def test_forbidden_unless_allowed(self):
        for content in (
                "<style>a { box-shadow: 0 1px 2px var(--ink) }</style>",
                "<style>@media print { a { -webkit-BOX-SHADOW : 0 0 } }</style>",
                "<style>h1{text-shadow:1px 1px 2px}</style>",
                '<p style="TEXT-SHADOW: 0 0 2px">x</p>',
                "<style>a { filter: drop-shadow(0 0 2px) }</style>",
                "<style>a{filter:blur(2px)}</style>",
                "<style>a { -webkit-filter: url(#f) !important }</style>",
                "<style>a { backdrop-filter: blur(2px) }</style>",
                '<svg><g filter="url(#f)"/></svg>',
                "<style>a { filter: url('drop-shadow(1).svg#f') }</style>",
                '<p style="margin:0;box-shadow:0 0 2px">x</p>',
                '<svg><g filter="drop-shadow(0 0 2px)"/></svg>',
                '<svg><feDropShadow dx="1"/></svg>',
                '<svg><filter id="f"></filter></svg>',
                "a { box-shadow: 0 0 2px }"):
            self.check(content, "no-shadows")
            self.check(content, profile=SHADOWS)

    def test_inert(self):
        self.check("<style>.box-shadow { margin: 0 } /* box-shadow: 0 */</style>"
                   "<p>box-shadow: 0 0; drop-shadow(0) &lt;filter</p>")
        self.check("<style>.filter { transition: filter 1s; --filter: 0 }</style>")

    def test_none_is_not_an_effect(self):
        self.check("<style>a { box-shadow: none; text-shadow: NONE !important; "
                   "filter:none; backdrop-filter: none }</style>"
                   '<svg><g filter="none"/></svg>')


class TestPalette(LintCase):
    def test_off_palette(self):
        for content in (
                "<style>a { color: #123456 }</style>",
                "<style>a{color:#fab}",
                "<style>p{border:1px solid#123456}</style>",
                '<p style="border:1px solid#123456">x</p>',
                "<style>a { b:hover { color: var(--ink, #12345678) } }</style>",
                "<style>:root { --x: #abcd; }</style>",
                "<p style='color:#123456'>x</p>",
                '<svg><rect fill="#123456"/></svg>',
                '<svg><path stroke="#FAB"/></svg>',
                '<svg><stop stop-color="#123456"/></svg>',
                '<svg><g color="&#35;123456"/></svg>',
                "a { color: #123456 }"):
            self.check(content, "palette-compliance")
        self.check('<p style="color:#123456;background:#654321">x</p>',
                   "palette-compliance", "palette-compliance")

    def test_palette_colors_in_any_form(self):
        for theme in (CLAUDE.light, CLAUDE.dark):
            for color in vars(theme).values():
                self.check(f"<style>a {{ color: {color.upper()} }}</style>"
                           f'<svg><rect fill="{color}"/></svg>')
        self.check('<svg><g fill="#FFF" stroke="#000"/></svg>')
        self.check('<svg><g fill="#aabbcc" stroke="#AbC" color="#11223344"/></svg>',
                   profile=CUSTOM)
        self.check('<svg><g fill="#aabbcc"/></svg>', "palette-compliance")

    def test_rgb_colors_are_checked(self):
        self.check("a { color: rgb(20, 20, 19); background: rgb(250 249 245) }")  # ink, surface
        self.check("a { color: rgb(1, 2, 3) }", "palette-compliance")
        self.check('<p style="color: RGBA(1 2 3 / 50%)">x</p>', "palette-compliance")
        self.check('<svg><rect fill="rgb(1,2,3)"/></svg>', "palette-compliance")
        self.check("a { color: rgb(var(--r), var(--g), var(--b)) }")

    def test_named_colors_and_other_functions(self):
        for content in ("a { color: red }", "a { border: 1px solid Tomato }",
                        "a { background: linear-gradient(red, var(--ink)) }", ":root { --x: red }",
                        '<svg><rect fill="red"/></svg>', '<p style="color:red">x</p>',
                        "a { color: hsl(0 100% 50%) }", "a { color: oklch(0.6 0.2 20 / 50%) }",
                        '<svg><rect fill="hsl(0, 100%, 50%)"/></svg>'):
            self.check(content, "palette-compliance")
        for content in ("a { filter: drop-shadow(0 2px 4px red) }", ":root { --x: red !important }",
                        "a { -webkit-text-stroke-color: red }",
                        '<svg><g filter="drop-shadow(0 0 2px red)"/></svg>'):
            self.check(content, "palette-compliance", profile=SHADOWS)
        for content in ("a { color: black; background: White }",  # ink_strong of each theme
                        "a { color: currentColor; background: transparent; border: none }",
                        "a { color: var(--red); font-family: Linen, Snow; animation: red 1s }",
                        "a { width: tan(45deg); --font: Red Hat }", ".red { margin: 0 }",
                        "a { color: hsl(var(--h), 1%, 2%) }"):
            self.check(content)

    def test_unusual_rgb_numbers(self):
        # Browsers clamp these to white and black, which only the first palette has.
        white = replace(CLAUDE, light=replace(CLAUDE.light, accent="#fff", danger="#000"))
        for color in ("rgb(300, 255, 1e999)", f"rgb({'9' * 5000} 999 999 / 7)",
                      "rgb(-1, -2, -3)", "rgb(+0 0 0/100%)"):
            self.check(f"a {{ color: {color} }}", profile=white)
        self.check("a { color: rgb(300, -1, 0) }", "palette-compliance")
        for invalid in ("rgb(1.2.3, 4, 5)", "rgb(., ., .)", "rgb()", "rgb(1, 2)"):
            self.check(f"a {{ color: {invalid} }}")

    def test_rgb_palette_colors_match_equivalent_hex(self):
        self.check("<style>a { color: #010203 }</style>"
                   '<svg><rect fill="#010203" stroke="#010203FF"/></svg>', profile=CUSTOM)
        self.check('<svg><rect fill="#010203"/></svg>', "palette-compliance")
        for color, equivalent, different in (
                ("rgb(1, 2, 3)", "#010203", "#010204"),
                ("rgb(1 2 3)", "#010203", "#01020380"),
                ("rgba(170,187,204,1)", "#abc", "#abd"),
                ("rgba(1,2,3,.5)", "#01020380", "#010203"),
                ("rgba(1, 2, 3, 50%)", "#01020380", "#0102037f"),
                ("rgba(201, 100, 66, 0.10)", "#c964421a", "#c96442ff"),
                ("rgb(100%, 0%, 0%)", "#f00", "#0f0"),
                ("rgb(10% 20% 30% / 40%)", "#1a334d66", "#1a334d"),
                ("rgb(1.4, 2.5, 254.6)", "#0103ff", "#0102fe"),
                ("#010203ff", "#010203", "#010203fe")):
            for theme in ("light", "dark"):
                # Every other color is white, so that only this one can match.
                blank = replace(CLAUDE.light, **dict.fromkeys(vars(CLAUDE.light), "#fff"))
                profile = replace(CLAUDE, light=blank, dark=blank)
                profile = replace(profile, **{theme: replace(blank, accent=color)})
                with self.subTest(color=color, theme=theme):
                    self.check(f"a {{ color: {equivalent} }}", profile=profile)
                    self.check(f'<svg><g fill="{different}"/></svg>', "palette-compliance",
                               profile=profile)

    def test_not_colors(self):
        for content in (
                "<pre>style a fill:#fde2e2,color:#611</pre>",
                "<p title='#123456'>Issue #123: color: #123456;</p>",
                '<a href="#facade">x</a>',
                "<style>#fade, a:not(#bad) { margin: 0 } a:hover #bed { margin: 0 }</style>",
                "<style>a:hover#bed { margin: 0 }</style>",
                "<style>a { fill: url(#fade); content: '#123456; color: #bad' }</style>",
                "<style>/* color: #123456 */ a { color: var(--ink) }</style>",
                "<script>var color = '#123456';</script>",
                "<p>&#123;</p>",
                '<svg><rect fill="url(#fade)"/></svg>'):
            self.check(content)

    def test_order_lines_and_snippets(self):
        found = lint_artifact(
            '<html>\n<style>\na {\n  color: #123456;\n}\n</style>\n'
            '<rect x="1"\n  fill="#654321"/>\n<filter>', CLAUDE)
        self.assertEqual([(v.line, v.snippet) for v in found], [
            (4, "color: #123456"), (8, 'fill="#654321"'), (9, "<filter>")])
        self.assertIn("#123456", found[0].message)


class TestReports(LintCase):
    def test_rendered_reports_are_clean(self):
        for profile in (*BUILTIN_PRESETS.values(), CUSTOM):
            for graph in (sample_graph(), sample_graph(HOSTILE), RepoGraph(repo_root="/tmp/x")):
                self.assertEqual(lint_artifact(render_html(graph, profile=profile), profile), [])
            self.assertEqual(lint_artifact(render_tokens_css(profile), profile), [])

    def test_report_of_another_profile_is_not(self):
        report = render_html(sample_graph(), profile=CUSTOM)
        self.assertEqual({v.rule for v in lint_artifact(report, CLAUDE)}, {"palette-compliance"})


class TestCheckStyle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, content, name="a.html"):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return str(path)

    def run_main(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(["check-style", *argv])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_clean(self):
        path = self.write(render_html(sample_graph()))
        status, output, errors = self.run_main(path)
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("No style violation(s)", output)
        status, output, _ = self.run_main(path, "--json")
        self.assertEqual((status, json.loads(output)), (0, []))

    def test_violations(self):
        path = self.write('<p>\n<b style="color:#123456;x:\x1b\u2192">')
        status, output, errors = self.run_main(path)
        self.assertEqual((status, errors), (1, ""))
        self.assertIn(":2: [palette-compliance] color #123456", output)
        self.assertTrue(output.replace("\n", "").isprintable() and output.isascii())
        status, output, _ = self.run_main(path, "--json")
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output),
                         [v.to_dict() for v in lint_file(Path(path), load_profile())])

    def test_text_shadow(self):
        path = self.write("<style>h1{text-shadow:1px 1px 2px}</style>")
        status, output, _ = self.run_main(path)
        self.assertEqual(status, 1)
        self.assertIn(":1: [no-shadows] text-shadow", output)

    def test_design(self):
        design = self.write(json.dumps({"light": {"accent": "#123456"}}), "p.json")
        self.assertIn("#123456", render_tokens_css(load_profile(design)))
        path = self.write('<b style="color:#123456">')
        self.assertEqual(self.run_main(path, "--design", design)[0], 0)
        self.assertEqual(self.run_main(path, "--design", "cool-editorial")[0], 1)

    def test_invalid_input(self):
        path = self.write("<p>")
        binary = self.root / "binary"
        binary.write_bytes(b"\xff\xfe\x00")
        for argv in ([str(self.root / "missing")], [str(self.root)], [""], [str(binary)],
                     [path, "--design", "missing"], [path, "--design", ""]):
            with self.subTest(argv=argv):
                status, output, errors = self.run_main(*argv, "--json")
                self.assertEqual((status, output), (1, ""))
                self.assertIn("repo-atlas: error:", errors)


if __name__ == "__main__":
    unittest.main()
