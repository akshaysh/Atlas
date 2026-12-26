"""What the figures and reports say next to a diagram, and the commit that they name."""

import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock
from xml.etree import ElementTree

from atlas.analysis.diff import diff_repo_refs
from atlas.common.git import read_commit
from atlas.common.text import text_width, wrap_text
from atlas.output.design import BUILTIN_PRESETS, load_profile
from atlas.output.export import TARGET_SIZES, THEMES, export_figures
from atlas.output.layout_check import check_layout
from atlas.output.reports import build_atlas, render_reports
from atlas.output.style_lint import lint_artifact
from atlas.project.brief import AtlasBrief
from atlas.project.content import load_content
from atlas.project.session import create_session, refine_session
from tests.helpers import TempDirCase, run_cli, write_files

SVG = "{http://www.w3.org/2000/svg}"
CHECKED = "structure and imports checked, completeness not checked"
FILES = {
    "shop/__init__.py": "",
    "shop/web/__init__.py": "",
    "shop/web/app.py": "from shop.core import run\n",
    "shop/core/__init__.py": "",
    "shop/core/run.py": "from shop.db import disk\nfrom shop.web import app\n",
    "shop/db/__init__.py": "",
    "shop/db/disk.py": "X = 1\n",
}
# Set while a Git hook runs these tests, they would lead to another repository.
GIT_VARIABLES = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_PREFIX", "GIT_COMMON_DIR")


def blueprint(**changes):
    return {
        "nodes": [
            {"id": "web", "title": "Website", "area": "web", "kind": "entry"},
            {
                "id": "core",
                "title": "Approval",
                "area": "core",
                "badge": "GATE",
                "bypass": "AUTO_APPROVE, off by default",
            },
            {"id": "db", "title": "Database", "area": "db", "kind": "store", "bypass": "none"},
        ],
        "edges": [
            {"source": "web", "target": "core"},
            {"source": "core", "target": "db"},
            {"source": "core", "target": "web", "label": "no", "kind": "danger"},
        ],
        "flow": {
            "note": "Only on weekdays.",
            "nodes": [
                {"id": "s", "label": "Order", "kind": "start"},
                {"id": "ok", "label": "Approved?", "kind": "decision", "bypass": "Flag --yes"},
                {"id": "no", "label": "Refused", "kind": "stop"},
                {"id": "e", "label": "Saved", "kind": "end"},
            ],
            "edges": [
                {"source": "s", "target": "ok", "kind": "happy"},
                {"source": "ok", "target": "e", "label": "yes", "kind": "happy"},
                {"source": "ok", "target": "no", "label": "no", "kind": "stop"},
            ],
        },
        "omitted": [
            {"what": "Coupons", "reason": "A detail", "node": "core"},
            {"what": "Backups", "reason": "Rare"},
            {"what": "Full disk", "reason": "Ends the run", "kind": "failure", "flow_node": "e"},
            {"what": "Admin", "reason": "Skips all", "kind": "bypass", "where": "shop/db/disk.py"},
        ],
        "guarantees": [
            {"text": "Nothing is sold twice."},
            {"text": "Each order is logged.", "bypass": "LOG=0"},
        ],
        "written_by": "person",
        **changes,
    }


# The legends of ``every_kind``: the boxes, then the arrows.
LEGENDS = (
    (
        *("Core", "Part of the system", "Entry", "Foundation or store", "Outside the repository"),
        *("Leads to", "Secondary", "Asynchronous", "Change", "Risk"),
    ),
    (
        *("Start", "Step", "Decision", "End", "Stops here"),
        *("Main route", "Branch", "Loop back", "Stop"),
    ),
)


def every_kind():
    """A blueprint with each kind of box and arrow."""
    spec = blueprint()
    spec["nodes"] = [
        {"id": "user", "title": "Buyer", "kind": "external"},
        {"id": "web", "title": "Website", "area": "web", "kind": "entry"},
        {"id": "core", "title": "Approval", "area": "core", "kind": "focal"},
        {"id": "log", "title": "Log", "area": "core", "kind": "service"},
        {"id": "db", "title": "Database", "area": "db", "kind": "store"},
    ]
    spec["edges"] = [
        {"source": "user", "target": "web", "kind": "primary"},
        {"source": "web", "target": "core", "kind": "secondary"},
        {"source": "core", "target": "log", "kind": "async"},
        {"source": "core", "target": "db", "kind": "change"},
        {"source": "log", "target": "db", "kind": "danger"},
    ]
    spec["flow"]["nodes"].append({"id": "pay", "label": "Pay", "kind": "step"})
    spec["flow"]["edges"] = [
        {"source": "s", "target": "ok", "kind": "happy"},
        {"source": "ok", "target": "pay", "label": "yes", "kind": "branch"},
        {"source": "pay", "target": "ok", "label": "again", "kind": "loop"},
        {"source": "ok", "target": "no", "label": "no", "kind": "stop"},
        {"source": "pay", "target": "e", "kind": "happy"},
    ]
    return spec


def many(count, words=2):
    return [
        {"what": f"Part{n} " + "thing " * words, "reason": f"Cause{n} " + "why " * words}
        for n in range(count)
    ]


def shown(svg):
    """The texts of a figure as one string, without its line breaks."""
    root = ElementTree.fromstring(svg)
    return " ".join("".join(text.itertext()) for text in root.iter(f"{SVG}text"))


class Case(TempDirCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "shop"
        write_files(self.repo, FILES)

    def content(self, spec=None, target="design-doc", **options):
        return load_content(self.repo, brief=AtlasBrief(target=target), arch_spec=spec, **options)

    def figures(self, spec=None, target="design-doc", profile=None, theme="light"):
        """The two SVG files."""
        content = self.content(spec, target)
        files, _ = export_figures(content, profile or load_profile(), theme=theme, png=False)
        return [files[name].decode() for name in ("architecture.svg", "flowchart.svg")]

    def texts(self, spec=None, target="design-doc"):
        return [shown(svg) for svg in self.figures(spec, target)]


class TestFigures(Case):
    def test_parts(self):
        architecture, flow = self.texts(blueprint())
        for text in (
            "Legend",
            "Entry",
            "Foundation or store",
            "Leads to",
            "Risk",
            "Approval *",
            "Can be bypassed",
            "Approval: AUTO_APPROVE, off by default",
            "Coupons: A detail",
            "Backups: Rare",
            "Nothing is sold twice.",
            "Each order is logged. Unless: LOG=0",
            "Import loop",
            f"Written by a person; {CHECKED}; commit unknown",
        ):
            self.assertIn(text, architecture)
        self.assertRegex(architecture, "Import loop • (core, web|web, core)")
        for text in ("Full disk", "Approved?", "Database *", "Database:", "Asynchronous", "Note"):
            self.assertNotIn(text, architecture)
        for text in (
            "Decision",
            "Main route",
            "Approved? *",
            "Approved?: Flag --yes",
            "Full disk: Ends the run",
            "Backups: Rare",
            "Only on weekdays.",
            f"Written by a person; {CHECKED}; commit unknown",
        ):
            self.assertIn(text, flow)
        for text in ("Coupons", "Guarantees", "Import loop", "Loop back"):
            self.assertNotIn(text, flow)
        # Bypasses and failures first, the others as they are in the blueprint.
        for text, order in (
            (architecture, ("Admin", "Coupons", "Backups")),
            (flow, ("Admin", "Full disk", "Backups")),
        ):
            places = [text.index(name) for name in order]
            self.assertEqual(places, sorted(places))

    def test_parts_without_content_are_not_there(self):
        spec = blueprint(omitted=[], guarantees=[])
        del spec["nodes"][1]["bypass"], spec["flow"]["nodes"][1]["bypass"], spec["flow"]["note"]
        for text in self.texts(spec):
            for title in ("Can be bypassed", "Left out", "Guarantees", "Note", "*"):
                self.assertNotIn(title, text)

    def test_the_mark_survives_a_long_title(self):
        spec = blueprint()
        spec["nodes"][1]["title"] = "Approval of every order " * 4
        spec["flow"]["nodes"][1]["label"] = "Does a person approve " * 6
        for svg in self.figures(spec):
            self.assertRegex(svg, r'class="d-title"[^>]*>[^<]*… \*</text>')
            # The mark does not hide from the check that the title is cut off.
            self.assertIn("is cut off", str(check_layout(svg).issues))

    def test_important_omissions_come_first(self):
        spec = blueprint()
        spec["omitted"] = [
            {"what": f"Item {n}", "reason": "Small", "kind": "failure", "node": "core"}
            for n in range(8)
        ]
        spec["omitted"].append(
            {"what": "Clean-up", "reason": "Rare", "kind": "step", "node": "db", "important": True}
        )
        for target in TARGET_SIZES:
            text = shown(self.figures(spec, target)[0])
            self.assertIn("Clean-up: Rare", text)
            self.assertLess(text.index("Clean-up"), text.index("Item 0"))
        self.assertNotIn("Item 7", shown(self.figures(spec, "design-doc")[0]))
        text = build_atlas(self.repo, arch_spec=spec)["report.md"]
        self.assertIn("| step, important | Clean-up |", text)

    def test_why_nothing_gets_around_a_check(self):
        spec = blueprint()
        spec["nodes"][1]["bypass"] = "None: only a <person> can do it"
        svg = self.figures(spec, "design-doc")[0]
        self.assertNotIn("Approval *", shown(svg))
        self.assertNotIn("can do it", shown(svg))
        self.assertNotIn("an be bypassed", shown(svg))
        reports = build_atlas(self.repo, arch_spec=spec)
        self.assertIn("<h3>Cannot be bypassed</h3>", reports["report.html"])
        self.assertIn("Approval: only a &lt;person&gt; can do it", reports["report.html"])
        table = reports["report.md"].partition("### Cannot be bypassed")[2]
        self.assertIn("| Architecture | Approval | only a", table)

    def test_more_than_six(self):
        spec = blueprint(omitted=many(9), guarantees=[{"text": f"Rule{n}"} for n in range(7)])
        architecture, flow = self.texts(spec)
        for text in (architecture, flow):
            self.assertIn("Cause5", text)
            self.assertNotIn("Cause6", text)
            self.assertIn("and 3 more in the report", text)
        self.assertIn("Rule5", architecture)
        self.assertNotIn("Rule6", architecture)
        self.assertIn("and 1 more in the report", architecture)
        for text in self.texts(blueprint(omitted=many(6))):
            self.assertNotIn("more in the report", text)
        for name in ("report.md", "report.html"):
            report = build_atlas(self.repo, arch_spec=spec)[name]
            self.assertNotIn("more in the report", report)
            for text in (*(f"Cause{n}" for n in range(9)), "Rule6"):
                self.assertIn(text, report)

    def test_more_than_six_kinds_in_the_legend(self):
        spec = every_kind()
        page = build_atlas(self.repo, arch_spec=spec)["report.html"]
        for target in TARGET_SIZES:
            for svg, names in zip(self.figures(spec, target), LEGENDS, strict=True):
                with self.subTest(target=target, first=names[0]):
                    text = shown(svg).partition("Legend ")[2]
                    self.assertTrue(text.startswith(" ".join(names)), text)
                    self.assertGreater(len(names), 6)
                    self.assertEqual(check_layout(svg).issues, ())
        # The report has every kind.
        bars = re.findall(r'<div class="legend-bar">.*?</div>', page, re.DOTALL)
        self.assertEqual(len(bars), 2)
        for bar, names in zip(bars, LEGENDS, strict=True):
            self.assertNotIn("more in the report", bar)
            for name in names:
                self.assertIn(name, bar)

    def test_six_kinds_in_the_legend_are_all_shown(self):
        spec = every_kind()
        spec["flow"]["edges"] = spec["flow"]["edges"][:1]
        text = self.texts(spec)[1]
        self.assertIn("Stops here Main route", text)
        self.assertNotIn("more in the report", text)

    def test_texts_are_not_cut(self):
        long = "word " * 39 + "x"
        spec = blueprint(omitted=[{"what": long, "reason": "y" * 200}])
        for text in self.texts(spec):
            self.assertIn(long, text)
            self.assertIn("y" * 200, text.replace(" ", ""))
            self.assertNotIn("…", text)

    def test_origin(self):
        for author, told in (
            ("agent", "AI-written"),
            ("person", "Written by a person"),
            (None, "Author not stated"),
        ):
            spec = blueprint(written_by=author)
            if author is None:
                del spec["written_by"]
            with self.subTest(author):
                for text in self.texts(spec):
                    self.assertIn(f"{told}; {CHECKED}; commit unknown", text)
                # An unknown area is an error of the check, but the blueprint can be drawn.
                spec["nodes"][0]["area"] = "nowhere"
                reports = build_atlas(self.repo, arch_spec=spec)
                for text in (*self.texts(spec), reports["report.md"], reports["report.html"]):
                    self.assertIn(f"{told}; not valid: see atlas validate-arch; commit", text)
                    self.assertNotIn("imports checked", text)

    def test_nothing_is_declared(self):
        spec = blueprint()
        del spec["omitted"]
        reports = build_atlas(self.repo, arch_spec=spec)
        for text in (*self.texts(spec), reports["report.md"], reports["report.html"]):
            self.assertIn("Not declared by the blueprint", text)
        reports = build_atlas(self.repo)
        for text in (*self.texts(), reports["report.md"], reports["report.html"]):
            self.assertIn("Drawn from the imports, without a blueprint; commit unknown", text)
            self.assertNotIn("Not declared", text)
        self.assertIn("## What the diagrams leave out\n", reports["report.md"])

    def test_each_diagram_has_its_own_origin(self):
        spec = blueprint()
        del spec["flow"]
        architecture, flow = self.texts(spec)
        self.assertIn("Written by a person", architecture)
        self.assertIn("without a blueprint", flow)
        report = build_atlas(self.repo, arch_spec=spec)["report.md"]
        self.assertIn("- Architecture: Written by a person", report)
        self.assertIn("- Flow: Drawn from the imports, without a blueprint", report)
        route = {"title": "Main route", "steps": [{"label": "Look"}, {"label": "Buy"}]}
        (self.repo / ".atlas-story.json").write_text(json.dumps({"routes": [route]}), "utf-8")
        self.assertIn("Drawn from the story, without a blueprint", self.texts()[1])

    def test_import_loop_only_with_a_drawn_node(self):
        spec = blueprint()
        for node in spec["nodes"]:
            node["area"] = "db"
        self.assertNotIn("Import loop", self.texts(spec)[0])
        self.assertIn("Import loop", self.texts()[0])

    def test_names_of_a_session(self):
        session = refine_session(
            create_session(self.repo),
            feedback="",
            overrides_patch={"rename_areas": {"core": "Order desk"}},
        )
        content = self.content(blueprint(), session=session)
        self.assertTrue(content.origin.valid)
        svg = export_figures(content, load_profile(), png=False)[0]["architecture.svg"]
        self.assertRegex(shown(svg), "Order desk, web|web, Order desk")

    def test_texts_are_escaped(self):
        evil = '<script>alert("1")</script> & | `x` [a](b)'
        spec = blueprint(
            omitted=[{"what": evil, "reason": evil}], guarantees=[{"text": evil, "bypass": evil}]
        )
        spec["nodes"][1] |= {"title": evil, "bypass": evil}
        spec["flow"]["note"] = evil
        for svg in self.figures(spec):
            self.assertNotIn("<script", svg)
            self.assertIn(evil, shown(svg))
        reports = build_atlas(self.repo, arch_spec=spec)
        self.assertNotIn("<script>alert", reports["report.html"])
        section = reports["report.md"].partition("## What the diagrams")[2]
        self.assertNotIn("<script", section)
        self.assertIn(r"&lt;script&gt;", section)
        self.assertIn(r"&amp; \| \`x\` \[a\](b)", section)

    def test_no_claim_beyond_the_checks(self):
        reports = build_atlas(self.repo, arch_spec=blueprint())
        section = reports["report.md"].partition("## What the diagrams")[2].partition("\n## ")[0]
        for text in (*self.texts(blueprint()), *self.texts(), section):
            self.assertNotRegex(text.lower(), r"verified|\bcomplete\b")

    def test_same_input_same_output(self):
        self.assertEqual(self.figures(blueprint()), self.figures(blueprint()))


class TestLayout(Case):
    def test_every_design_is_clean(self):
        spec = blueprint(
            omitted=many(9, words=20),
            guarantees=[{"text": "A rule " * 20, "bypass": "x" * 180}] * 9,
        )
        default_profile = load_profile()
        cases = [
            (name, load_profile(name), theme, "design-doc")
            for name in BUILTIN_PRESETS
            for theme in THEMES
        ] + [
            (default_profile.name, default_profile, "light", target)
            for target in TARGET_SIZES
            if target != "design-doc"
        ]
        for name, profile, theme, target in cases:
            for given in (None, blueprint(), spec):
                for svg in self.figures(given, target, profile, theme):
                    with self.subTest(name=name, theme=theme, target=target):
                        self.assertEqual(lint_artifact(svg, profile), [])
                        self.assertEqual(check_layout(svg).issues, ())

    def test_document_keeps_its_scale(self):
        few, more = blueprint(omitted=[], guarantees=[]), blueprint(omitted=many(6, words=20))
        for small, large in zip(self.figures(few), self.figures(more), strict=True):
            small, large = ElementTree.fromstring(small), ElementTree.fromstring(large)
            self.assertEqual(small.get("width"), large.get("width"))
            self.assertGreater(int(large.get("height", "")), int(small.get("height", "")))
            views = [list(map(float, root.get("viewBox", "").split())) for root in (small, large)]
            self.assertEqual(views[0][:3], views[1][:3])
            boxes = [
                [node.attrib for node in root.iter() if node.get("class") == "d-box"]
                for root in (small, large)
            ]
            self.assertEqual(*boxes)

    def test_slides_leave_room_for_the_drawing(self):
        spec = blueprint(omitted=many(9, words=20), guarantees=[{"text": "A rule " * 20}] * 9)
        for svg in self.figures(spec, "slides"):
            root = ElementTree.fromstring(svg)
            self.assertEqual((root.get("width"), root.get("height")), ("1600", "900"))
            left, top, width, height = map(float, root.get("viewBox", "").split())
            place = [g for g in root.iter(f"{SVG}g") if g.get("transform", "").count("(") == 2][-1]
            x, y = map(float, re.findall(r"-?[\d.]+", place.get("transform", ""))[:2])
            self.assertTrue((y - top) / height >= 0.7499 or (x - left) / width >= 0.7499)
            self.assertRegex(shown(svg), r"and \d more in the report")
            self.assertIn("commit unknown", shown(svg))

    def test_wrap_text(self):
        for text in ("", "one", "some words that need more than a line", "x" * 90, "a " + "m" * 40):
            for width in (5, 60, 200):
                lines = wrap_text(text, width, 12)
                self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""))
                for line in lines:
                    self.assertTrue(len(line) == 1 or text_width(line, 12) <= width)


class TestReports(Case):
    def test_markdown(self):
        report = build_atlas(self.repo, arch_spec=blueprint())["report.md"]
        for line in (
            "## What the diagrams leave out",
            f"Written by a person; {CHECKED}; commit unknown",
            "| bypass | Admin | Skips all | shop/db/disk.py |",
            "| failure | Full disk | Ends the run |  |",
            "| component | Coupons | A detail |  |",
            r"| Architecture | Approval | AUTO\_APPROVE, off by default |",
            "| Flow | Approved? | Flag --yes |",
            "| Each order is logged. | LOG=0 |  |",
        ):
            self.assertIn(f"\n{line}\n", report)
        report = build_atlas(self.repo, arch_spec=blueprint(omitted=[]))["report.md"]
        self.assertIn("The blueprint states that nothing is left out.", report)

    def test_html_has_no_part_twice(self):
        page = build_atlas(self.repo, arch_spec=blueprint())["report.html"]
        architecture, flow = (
            page.partition(f'id="panel-{key}"')[2].partition("</section>")[0]
            for key in ("arch", "route")
        )
        for text in ("Coupons: A detail", "Guarantees", "Import loop", "Can be bypassed"):
            self.assertEqual(architecture.count(text), 1, text)
        for text in ("Full disk: Ends the run", "Only on weekdays.", "Can be bypassed"):
            self.assertEqual(flow.count(text), 1, text)
        for panel in (architecture, flow):
            self.assertEqual(panel.count('class="legend-bar"'), 1)
            self.assertEqual(panel.count(CHECKED), 1)

    def test_written_by_the_command(self):
        (self.repo / ".atlas-arch.json").write_text(json.dumps(blueprint()), encoding="utf-8")
        out = self.root / "out"
        self.assertEqual(run_cli("export-images", self.repo, "--format", "svg", "--out", out)[0], 0)
        for name in ("architecture.svg", "flowchart.svg"):
            self.assertIn(CHECKED, (out / name).read_text(encoding="utf-8"))
            self.assertEqual(run_cli("check-layout", out / name, "--strict")[0], 0)


class TestCommit(Case):
    def setUp(self):
        super().setUp()
        without = {key: value for key, value in os.environ.items() if key not in GIT_VARIABLES}
        patch = mock.patch.dict(os.environ, without, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *arguments):
        return subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *arguments],
            cwd=self.repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self):
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")[:12]

    def test_commit_and_local_changes(self):
        commit = self.commit()
        changed = f"{commit} and local changes"
        self.assertEqual(read_commit(self.repo), commit)
        self.assertEqual(read_commit(self.repo / "shop"), commit)
        (self.repo / "notes.txt").write_text("x", encoding="utf-8")
        self.assertEqual(read_commit(self.repo), commit)
        extra = self.repo / "shop" / "extra.py"
        extra.write_text("", encoding="utf-8")
        self.assertEqual(read_commit(self.repo), changed)
        extra.unlink()
        (self.repo / "shop/db/disk.py").write_text("X = 2\n", encoding="utf-8")
        self.assertEqual(read_commit(self.repo), changed)
        reports = render_reports(self.content(blueprint()), load_profile())
        for text in (*self.texts(blueprint()), reports["report.md"], reports["report.html"]):
            self.assertIn(f"commit {changed}", text)
        self.git("add", ".")
        self.assertEqual(read_commit(self.repo), changed)

    def test_unknown(self):
        self.assertEqual(read_commit(self.repo), "")
        self.assertEqual(read_commit(self.root / "missing"), "")
        self.git("init", "-q")
        self.assertEqual(read_commit(self.repo), "")  # nothing is committed
        self.commit()
        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(read_commit(self.repo), "")
            self.assertIn("commit unknown", self.texts()[0])
        with mock.patch(
            "atlas.common.git.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 30)
        ):
            self.assertEqual(read_commit(self.repo), "")
        (self.repo / ".git" / "config").write_text("[broken", encoding="utf-8")
        self.assertEqual(read_commit(self.repo), "")

    def test_no_program_of_the_repository_runs(self):
        commit = self.commit()
        proof = self.root / "proof"
        script = self.root / "program.py"
        script.write_text(
            f"import sys\nopen({str(proof)!r}, 'a').write(' '.join(sys.argv[1:]) + ';')\n"
            "sys.stdout.buffer.write(b'X = 1\\n')\n",
            encoding="utf-8",
        )
        command = f'"{sys.executable}" "{script}"'.replace("\\", "/")
        hooks = self.root / "hooks"
        hooks.mkdir()
        for name in ("post-index-change", "fsmonitor"):
            (hooks / name).write_text(
                f"#!/bin/sh\n{command} {name}\n", encoding="utf-8", newline=""
            )
            (hooks / name).chmod(0o755)
        (self.repo / ".gitattributes").write_text("*.py filter=evil diff=evil\n", encoding="utf-8")
        for key, value in (
            ("core.fsmonitor", (hooks / "fsmonitor").as_posix()),
            ("core.hooksPath", hooks.as_posix()),
            ("filter.evil.clean", f"{command} clean"),
            ("filter.evil.smudge", f"{command} smudge"),
            ("filter.evil.process", f"{command} process"),
            ("filter.evil.required", "true"),
            ("diff.external", f"{command} external"),
            ("diff.evil.textconv", f"{command} textconv"),
            ("core.pager", f"{command} pager"),
            ("alias.status", f"!{command} alias"),
        ):
            self.git("config", key, value)
        # The same content at another time, so that Git has to read the files again.
        for path in self.repo.rglob("*.py"):
            os.utime(path, (1, 1))
        before = (self.repo / ".git" / "index").read_bytes()
        self.assertEqual(read_commit(self.repo), commit)
        self.assertFalse(proof.exists(), proof.exists() and proof.read_text(encoding="utf-8"))
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), before)
        diff_repo_refs(self.repo, "HEAD")
        self.assertFalse(proof.exists())
        # The trap works: without the protection, the programs do run.
        subprocess.run(["git", "status"], cwd=self.repo, capture_output=True, check=False)
        self.assertTrue(proof.exists())


if __name__ == "__main__":
    unittest.main()
