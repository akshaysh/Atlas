import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import export, maia  # noqa: E402
from repo_atlas.arch_view import (  # noqa: E402
    ArchitectureDiagram,
    ArchNode,
    render_architecture_panel,
)
from repo_atlas.brief import AtlasBrief  # noqa: E402
from repo_atlas.cli import main  # noqa: E402
from repo_atlas.design import BUILTIN_PRESETS, load_profile  # noqa: E402
from repo_atlas.export import (  # noqa: E402
    ExportError,
    export_figures,
    export_static_artifacts,
    find_headless_browser,
    rasterize_svg_bytes,
    resolve_svg_standalone,
)
from repo_atlas.render import load_content  # noqa: E402
from repo_atlas.style_lint import lint_artifact  # noqa: E402

SVG = "{http://www.w3.org/2000/svg}"
PNG = b"\x89PNG\r\n\x1a\nimage"
JPEG = b"\xff\xd8\xff\xe0image"
SVG_NAMES = {"architecture.svg", "flowchart.svg"}
PNG_NAMES = {"architecture.png", "flowchart.png"}
BROWSER = Path("fake-browser")


def panel_of(*titles):
    return render_architecture_panel(
        ArchitectureDiagram(
            tuple(
                ArchNode(f"n{i}", title, area="core", kind="focal")
                for i, title in enumerate(titles)
            ),
            (),
            (),
        )
    )


def root_of(svg):
    return ElementTree.fromstring(svg)


class FakeBrowser:
    """Stands in for ``subprocess.run`` and keeps what the browser would have seen."""

    def __init__(self, data=PNG, status=0, error=None):
        self.data, self.status, self.error = data, status, error
        self.commands, self.pages, self.directories, self.timeouts = [], [], [], []

    def __call__(self, command, *, timeout, **_):
        image = Path(next(a for a in command if a.startswith("--screenshot=")).partition("=")[2])
        self.commands.append(command)
        self.timeouts.append(timeout)
        self.directories.append(image.parent)
        self.pages.append((image.parent / "figure.html").read_text(encoding="utf-8"))
        (image.parent / "profile").mkdir()
        (image.parent / "profile" / "lock").write_text("x", encoding="utf-8")
        if self.error:
            raise self.error
        if self.data is not None:
            image.write_bytes(self.data)
        return subprocess.CompletedProcess(command, self.status)

    def installed(self):
        return mock.patch.object(export.subprocess, "run", self)


class TestStandalone(unittest.TestCase):
    def test_every_preset_and_theme(self):
        panel = panel_of("Core", "Store")
        for profile in BUILTIN_PRESETS.values():
            for theme in ("light", "dark"):
                with self.subTest(profile=profile.name, theme=theme):
                    svg = resolve_svg_standalone(panel, profile, theme=theme)
                    root = root_of(svg)
                    self.assertEqual(root.tag, f"{SVG}svg")
                    self.assertNotIn("var(--", svg)
                    self.assertEqual(
                        re.findall(r"https?://[^\"]*", svg), ["http://www.w3.org/2000/svg"]
                    )
                    background = root.find(f"{SVG}rect")
                    self.assertEqual(background.get("fill"), getattr(profile, theme).paper)
                    self.assertEqual(
                        [background.get(key) for key in ("x", "y", "width", "height")],
                        root.get("viewBox").split(),
                    )
                    self.assertIn(getattr(profile, theme).surface, svg)
                    self.assertEqual(lint_artifact(svg, profile), [])

    def test_only_the_drawing_is_left(self):
        svg = resolve_svg_standalone(panel_of("Core"), load_profile())
        for text in ("data-area", "tabindex", 'role="button"', "legend-bar", "cursor", ":hover"):
            self.assertNotIn(text, svg)
        self.assertIn(".canvas-card .d-box {", svg)
        self.assertEqual(root_of(svg).get("aria-label"), "Architecture")

    def test_size(self):
        panel = '<svg viewBox="-10 0 200 100"><path d="M0 0"/></svg>'
        for given, size, view in (
            ({}, ("1200", "600"), "-10 0 200 100"),
            ({"width": 400}, ("400", "200"), "-10 0 200 100"),
            ({"height": 50}, ("100", "50"), "-10 0 200 100"),
            ({"width": 200, "height": 200}, ("200", "200"), "-10 -50 200 200"),
            ({"width": 400, "height": 100}, ("400", "100"), "-110 0 400 100"),
        ):
            with self.subTest(given):
                root = root_of(resolve_svg_standalone(panel, load_profile(), **given))
                self.assertEqual((root.get("width"), root.get("height")), size)
                self.assertEqual(root.get("viewBox"), view)

    def test_variables(self):
        def resolved(body):
            return resolve_svg_standalone(f'<svg viewBox="0 0 1 1">{body}</svg>', profile)

        profile = load_profile()
        self.assertIn(
            f'<path fill="{profile.light.ink}"/>', resolved('<path fill="var( --ink )"/>')
        )
        self.assertIn('<path fill="none"/>', resolved('<path fill="var(--other, none)"/>'))
        root_of(resolved('<text font-family="var(--font-display)">x</text>'))
        with self.assertRaisesRegex(ExportError, "--other"):
            resolved('<path fill="var(--other)"/>')
        # A text of the repository is no reference.
        self.assertIn(">var(--other)<", resolved("<text>var(--other)</text>"))

    def test_special_characters(self):
        profile = load_profile()
        profile = replace(profile, typography=replace(profile.typography, body='"A & B", serif'))
        root = root_of(resolve_svg_standalone(panel_of("<b>\"&' \u00e9"), profile))
        self.assertIn('"A & B", serif', root.find(f"{SVG}style").text)
        self.assertIn("<b>\"&' \u00e9", [text.text for text in root.iter(f"{SVG}text")])

    def test_invalid(self):
        profile = load_profile()
        for panel in (
            "",
            "<p>none</p>",
            "<svg></svg>",
            '<svg viewBox="0 0 x 1"></svg>',
            '<svg viewBox="0 0 0 1"></svg>',
        ):
            with self.subTest(panel), self.assertRaises(ExportError):
                resolve_svg_standalone(panel, profile)
        for options in ({"theme": "blue"}, {"width": 0}, {"height": 1.5}, {"width": True}):
            with self.subTest(options), self.assertRaises(ValueError):
                resolve_svg_standalone(panel_of("Core"), profile, **options)


class TestBrowser(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def program(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    def test_variable_replaces_the_search(self):
        chosen, other = self.program("mine"), self.program("other")
        with mock.patch.object(export, "_browser_places", lambda: iter([other])):
            with mock.patch.dict(os.environ, {"ATLAS_BROWSER": str(chosen)}):
                self.assertEqual(find_headless_browser(), chosen)
            with mock.patch.dict(os.environ, {"ATLAS_BROWSER": str(self.root / "none")}):
                self.assertIsNone(find_headless_browser())
            with mock.patch.dict(os.environ, {"ATLAS_BROWSER": ""}):
                self.assertEqual(find_headless_browser(), other)

    def test_windows(self):
        chrome = self.program("Google/Chrome/Application/chrome.exe")
        environment = {"ProgramFiles": str(self.root / "none"), "LOCALAPPDATA": str(self.root)}
        with (
            mock.patch.object(export.sys, "platform", "win32"),
            mock.patch.object(export.shutil, "which", side_effect=AssertionError),
            mock.patch.dict(os.environ, environment, clear=True),
        ):
            self.assertEqual(find_headless_browser(), chrome)
            chrome.unlink()
            self.assertIsNone(find_headless_browser())

    def test_mac(self):
        edge = self.program("Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
        with (
            mock.patch.object(export.sys, "platform", "darwin"),
            mock.patch.dict(os.environ, {"ATLAS_BROWSER": ""}),
            mock.patch.object(
                export.os.path, "expanduser", return_value=str(self.root / "Applications")
            ),
        ):
            self.assertIn(edge, export._browser_places())

    def test_linux(self):
        chromium = self.program("chromium")
        with (
            mock.patch.object(export.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"ATLAS_BROWSER": ""}),
            mock.patch.object(
                export.shutil, "which", lambda name: str(chromium) if name == "chromium" else None
            ),
        ):
            self.assertEqual(find_headless_browser(), chromium)


class TestRasterize(unittest.TestCase):
    def assert_clean(self, fake):
        self.assertTrue(fake.directories)
        for directory in fake.directories:
            self.assertFalse(directory.exists())

    def test_png(self):
        fake = FakeBrowser()
        with fake.installed():
            data = rasterize_svg_bytes(
                '<?xml version="1.0"?>\n<svg id="a{b}"/>',
                width=640,
                height=360,
                scale=1,
                browser=BROWSER,
                timeout_seconds=7,
            )
        self.assertEqual(data, PNG)
        command = fake.commands[0]
        self.assertEqual(command[0], str(BROWSER))
        for option in (
            "--headless=new",
            "--disable-gpu",
            "--force-device-scale-factor=1",
            "--window-size=640,360",
        ):
            self.assertIn(option, command)
        self.assertTrue(command[-1].startswith("file:///"))
        self.assertEqual(fake.timeouts, [7])
        self.assertIn('<body><svg id="a{b}"/></body>', fake.pages[0])
        self.assertIn("default-src 'none'", fake.pages[0])
        self.assert_clean(fake)

    def test_jpeg(self):
        for fmt in ("jpeg", "jpg"):
            fake = FakeBrowser(JPEG)
            with self.subTest(fmt), fake.installed():
                self.assertEqual(rasterize_svg_bytes("<svg/>", fmt=fmt, browser=BROWSER), JPEG)
                self.assertTrue(any(a.endswith("figure.jpg") for a in fake.commands[0]))

    def test_image_format_is_another_name_for_fmt(self):
        fake = FakeBrowser(JPEG)
        with fake.installed():
            data = rasterize_svg_bytes("<svg/>", image_format="jpeg", scale=1, browser=BROWSER)
        self.assertEqual(data, JPEG)
        self.assertTrue(any(a.endswith("figure.jpg") for a in fake.commands[0]))
        with self.assertRaisesRegex(ValueError, "scale must be 1 or 2"):
            rasterize_svg_bytes("<svg></svg>", image_format="png", scale=3)

    def test_failures_are_cleaned_up(self):
        for fake, message in (
            (FakeBrowser(error=subprocess.TimeoutExpired("x", 30)), "longer than 30 seconds"),
            (FakeBrowser(error=OSError("denied")), "cannot start"),
            (FakeBrowser(status=1), "exit status 1"),
            (FakeBrowser(data=None), "did not write"),
            (FakeBrowser(data=b"GIF89a"), "did not write"),
        ):
            with self.subTest(message), fake.installed():
                with self.assertRaisesRegex(ExportError, message):
                    rasterize_svg_bytes("<svg/>", browser=BROWSER)
                self.assert_clean(fake)

    def test_cleanup_waits_for_files_in_use(self):
        remove, failures = export.shutil.rmtree, [PermissionError("in use")] * 2

        def busy(path):
            if failures:
                raise failures.pop()
            remove(path)

        fake = FakeBrowser()
        with (
            fake.installed(),
            mock.patch.object(export.shutil, "rmtree", busy),
            mock.patch.object(export.time, "sleep"),
        ):
            self.assertEqual(rasterize_svg_bytes("<svg/>", browser=BROWSER), PNG)
        self.assert_clean(fake)

    def test_no_browser(self):
        with (
            mock.patch.object(export, "find_headless_browser", return_value=None),
            self.assertRaisesRegex(ExportError, "ATLAS_BROWSER"),
        ):
            rasterize_svg_bytes("<svg/>")

    def test_invalid(self):
        for options in (
            {"fmt": "gif"},
            {"image_format": "gif"},
            {"image_format": ""},
            {"width": 0},
            {"height": -1},
            *({"scale": scale} for scale in (0, 3, -1, 1.5, 1.0, True, "2", None)),
        ):
            with self.subTest(options), self.assertRaises(ValueError):
                rasterize_svg_bytes("<svg/>", browser=BROWSER, **options)


class RepoCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo, self.out = self.root / "shop", self.root / "out"
        for name, text in {
            "shop/__init__.py": "",
            "shop/core/__init__.py": "",
            "shop/db/__init__.py": "",
            "shop/cli.py": (
                "from shop.core import run\n\n\ndef main():\n    run.go()\n\n\n"
                "if __name__ == '__main__':\n    main()\n"
            ),
            "shop/core/run.py": "from shop.db import disk\n\n\ndef go():\n    disk.save()\n",
            "shop/db/disk.py": "def save():\n    pass\n",
        }.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


class TestArtifacts(RepoCase):
    def export(self, target="design-doc", **options):
        brief = AtlasBrief(target=target)
        content = load_content(self.repo, brief=brief)
        return export_static_artifacts(
            content.graph, content.system_map, profile=load_profile(), brief=brief, **options
        )

    def test_svg(self):
        for target, width, height in (
            ("design-doc", "1200", None),
            ("web", "1200", None),
            ("slides", "1600", "900"),
        ):
            files = self.export(target)
            self.assertEqual(set(files), SVG_NAMES)
            for name, data in files.items():
                with self.subTest(target=target, name=name):
                    root = root_of(data)
                    self.assertEqual(root.get("width"), width)
                    self.assertEqual(root.get("height"), height or root.get("height"))
                    self.assertNotIn(b"var(--", data)
                    self.assertEqual(lint_artifact(data.decode(), load_profile()), [])
        self.assertIn(b"core", files["architecture.svg"])

    def test_theme(self):
        paper = load_profile().dark.paper.encode()
        self.assertIn(paper, self.export(theme="dark")["flowchart.svg"])
        self.assertNotIn(paper, self.export()["flowchart.svg"])

    def test_blueprint(self):
        files = self.export(
            arch_spec={
                "nodes": [{"id": "a", "title": "My box"}],
                "flow": {"nodes": [{"id": "s", "label": "My step"}]},
            }
        )
        self.assertIn(b"My box", files["architecture.svg"])
        self.assertIn(b"My step", files["flowchart.svg"])

    def test_images(self):
        fake = FakeBrowser()
        with fake.installed():
            files = self.export("slides", formats=("svg", "png"), browser=BROWSER)
        self.assertEqual(set(files), SVG_NAMES | PNG_NAMES)
        self.assertEqual(files["flowchart.png"], PNG)
        for command in fake.commands:
            self.assertIn("--window-size=1600,900", command)
            self.assertIn("--force-device-scale-factor=2", command)
        with FakeBrowser(JPEG).installed():
            self.assertIn("architecture.jpg", self.export(formats=["jpeg"], browser=BROWSER))

    def test_errors(self):
        with mock.patch.object(export, "find_headless_browser", return_value=None):
            with self.assertRaises(ExportError):
                self.export(formats=("png",))
        with self.assertRaisesRegex(ValueError, "gif"):
            self.export(formats=("gif",))

    def test_scale(self):
        content = load_content(self.repo, brief=AtlasBrief(target="slides"))
        for options, factor in (({}, 2), ({"scale": 1}, 1), ({"scale": 2}, 2)):
            fake = FakeBrowser()
            with (
                self.subTest(options),
                fake.installed(),
                mock.patch.object(export, "find_headless_browser", return_value=BROWSER),
            ):
                files, notice = export_figures(content, load_profile(), **options)
                self.assertEqual((set(files), notice), (SVG_NAMES | PNG_NAMES, None))
                self.assertEqual(len(fake.commands), 2)
                for command in fake.commands:
                    self.assertIn(f"--force-device-scale-factor={factor}", command)
                    self.assertIn("--window-size=1600,900", command)
        for png in (True, False):
            with (
                self.subTest(png=png),
                mock.patch.object(export, "find_headless_browser", return_value=None),
                self.assertRaisesRegex(ValueError, "scale must be 1 or 2: 3"),
            ):
                export_figures(content, load_profile(), png=png, scale=3)

    def test_maia(self):
        for name in (
            "export_static_artifacts",
            "resolve_svg_standalone",
            "find_headless_browser",
            "ExportError",
        ):
            self.assertIs(getattr(maia, name), getattr(export, name))


class TestCli(RepoCase):
    def run_main(self, *argv, status=0, browser=BROWSER, fake=None):
        """The files that were written, and what was printed to stderr."""
        stderr = io.StringIO()
        self.fake = fake or FakeBrowser()
        with (
            self.fake.installed(),
            mock.patch("repo_atlas.export.find_headless_browser", return_value=browser),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(main(list(map(str, argv))), status, stderr.getvalue())
        names = {path.name for path in self.out.iterdir()} if self.out.is_dir() else set()
        return names, stderr.getvalue()

    def images(self, *options, **expected):
        return self.run_main("export-images", self.repo, "--out", self.out, *options, **expected)

    def root_of(self, name):
        return root_of((self.out / name).read_bytes())

    def test_formats(self):
        self.assertEqual(self.images(), (SVG_NAMES, ""))
        self.assertEqual(self.images("--target", "slides", "--format", "svg"), (SVG_NAMES, ""))
        self.assertEqual(self.fake.commands, [])
        self.assertEqual(self.root_of("architecture.svg").get("height"), "900")
        self.assertEqual(self.images("--format", "png"), (SVG_NAMES | PNG_NAMES, ""))
        jpeg_out = self.root / "jpeg-out"
        _, stderr = self.run_main(
            "export-images",
            self.repo,
            "--out",
            jpeg_out,
            "--format",
            "jpeg",
            fake=FakeBrowser(JPEG),
        )
        self.assertEqual(
            ({p.name for p in jpeg_out.iterdir()}, stderr),
            (SVG_NAMES | {"architecture.jpg", "flowchart.jpg"}, ""),
        )

    def test_target_adds_images(self):
        self.assertEqual(self.images("--target", "design-doc")[0], SVG_NAMES | PNG_NAMES)

    def test_scale(self):
        for options, factor in (((), 2), (("--scale", "1"), 1), (("--scale", "2"), 2)):
            with self.subTest(options):
                self.assertEqual(self.images("--format", "png", *options)[1], "")
                self.assertEqual(len(self.fake.commands), 2)
                for command in self.fake.commands:
                    self.assertIn(f"--force-device-scale-factor={factor}", command)

    def test_theme_and_design(self):
        self.images("--theme", "dark", "--design", "parchment")
        self.assertEqual(
            self.root_of("flowchart.svg").find(f"{SVG}rect").get("fill"),
            BUILTIN_PRESETS["parchment"].dark.paper,
        )

    def test_fallback(self):
        for options in ({"browser": None}, {"fake": FakeBrowser(status=1)}):
            for command in (
                ["export-images", self.repo, "--format", "png"],
                [self.repo, "--target", "slides"],
            ):
                with self.subTest(command=command, **options):
                    names, stderr = self.run_main(*command, "--out", self.out, **options)
                    self.assertLessEqual(SVG_NAMES, names)
                    self.assertTrue(PNG_NAMES.isdisjoint(names))
                    self.assertIn("notice: only SVG figures", stderr)

    def test_errors(self):
        self.assertIn(
            "not a directory",
            self.run_main("export-images", self.root / "none", "--out", self.out, status=1)[1],
        )
        self.images("--design", "none", status=1)
        for options in (
            ["--format", "gif"],
            ["--target", "web"],
            ["--theme", "x"],
            ["--scale", "3"],
        ):
            self.images(*options, status=2)
        self.assertFalse(self.out.exists())

    def test_main_command(self):
        reports = {"graph.json", "report.md", "report.html"}
        base = [self.repo, "--out", self.out]
        self.assertEqual(self.run_main(*base)[0], reports)
        self.assertEqual(
            self.run_main(*base, "--target", "slides"), (reports | SVG_NAMES | PNG_NAMES, "")
        )
        self.assertEqual(self.root_of("flowchart.svg").get("width"), "1600")

    def test_target_of_the_brief(self):
        (self.repo / ".atlas-brief.json").write_text('{"target": "slides"}', encoding="utf-8")
        self.assertLessEqual(SVG_NAMES | PNG_NAMES, self.run_main(self.repo, "--out", self.out)[0])
        self.images("--format", "svg")
        self.assertEqual(self.root_of("flowchart.svg").get("width"), "1600")


if __name__ == "__main__":
    unittest.main()
