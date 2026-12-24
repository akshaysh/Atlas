import contextlib
import copy
import io
import json
import sys
import tempfile
import tomllib
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import calypso, dione, flow_view, maia  # noqa: E402
from repo_atlas.arch_view import ARCH_FILENAME, arch_schema, load_arch_spec  # noqa: E402
from repo_atlas.cli import main  # noqa: E402
from repo_atlas.session import create_session, refine_session  # noqa: E402

FILES = {
    "pyproject.toml": '[project]\nname = "shop"\ndescription = "Sells things."\n',
    "README.md": "# Shop\n\n[![build](x.svg)](x)\n\nA small shop.\nIt sells.\n\nMore text.\n",
    "src/shop/__init__.py": "",
    "src/shop/cli.py": (
        "import argparse\nfrom shop.core import run\n\n\ndef main():\n"
        "    run.go()\n\n\nif __name__ == '__main__':\n    main()\n"
    ),
    "src/shop/core/__init__.py": '"""Runs the orders."""\n',
    "src/shop/core/run.py": (
        "import subprocess\nimport requests\nfrom shop.db import disk\n\n\n"
        "def go():\n    subprocess.run(['git', 'status'])\n"
        "    disk.save()\n" + "# more\n" * 20
    ),
    "src/shop/db/__init__.py": "",
    "src/shop/db/disk.py": (
        "import json\nimport sqlite3\nimport numpy\n\n\ndef save():\n"
        "    pass\n" + "# more\n" * 20
    ),
    "tests/test_shop.py": "import httpx\n\nif __name__ == '__main__':\n    pass\n",
    "docs/conf.py": "import redis\n\n\ndef main():\n    pass\n",
}

SPEC = {
    "zones": [{"id": "z", "label": "Execution"}],
    "nodes": [
        {"id": "user", "title": "User", "kind": "external", "badge": "EXT"},
        {"id": "cli", "title": "CLI", "kind": "entry", "area": "Entry points"},
        {"id": "core", "title": "Core", "kind": "focal", "zone": "z", "area": "core"},
        {"id": "gate", "title": "Check", "badge": "GATE", "area": "core"},
        {"id": "db", "title": "Disk", "kind": "store", "area": "db"},
    ],
    "edges": [
        {"source": "user", "target": "cli", "label": "RUN"},
        {"source": "cli", "target": "user", "label": "STATUS", "kind": "secondary"},
        {"source": "cli", "target": "core"},
        {"source": "core", "target": "gate"},
        {"source": "gate", "target": "core", "kind": "change"},
        {"source": "core", "target": "db", "label": "SAVE", "kind": "async"},
    ],
    "flow": {
        "nodes": [
            {"id": "s", "label": "Order", "kind": "start"},
            {"id": "d", "label": "In stock?", "kind": "decision", "area": "core"},
            {"id": "e", "label": "Saved", "kind": "end"},
            {"id": "x", "label": "Refused", "kind": "stop"},
        ],
        "edges": [
            {"source": "s", "target": "d", "kind": "happy"},
            {"source": "d", "target": "e", "label": "YES", "kind": "happy"},
            {"source": "d", "target": "x", "label": "NO", "kind": "stop"},
        ],
    },
}


class RepoCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve() / "work"
        for path, text in FILES.items():
            self.write(path, text)
        self.spec = copy.deepcopy(SPEC)

    def write(self, path, text):
        path = self.repo / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        return path

    def run_main(self, *argv, status=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main([str(arg) for arg in argv]), status, err.getvalue())
        return out.getvalue(), err.getvalue()


class TestFacades(unittest.TestCase):
    def test_scripts(self):
        project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(
            project["scripts"],
            {"atlas": "repo_atlas.cli:main", "repo-atlas": "repo_atlas.cli:main"},
        )
        self.assertIn("Atlas", project["description"])
        self.assertEqual(project["dependencies"], [])

    def test_exports(self):
        expected = {
            calypso: "analyze_repo RepoGraph build_map SystemMap build_atlas_views "
            "build_llm_context",
            dione: "AtlasBrief load_brief AtlasSession create_session refine_session "
            "save_session load_session export_repo_config lint_artifact lint_file "
            "StyleViolation ArchValidationIssue ArchValidationResult validate_arch_spec",
            maia: "DesignProfile load_profile BUILTIN_PRESETS DEFAULT_PRESET render_tokens_css "
            "render_style_guide_md build_architecture_diagram render_architecture_panel "
            "build_flowchart render_flowchart_panel render_html render_markdown build_atlas",
        }
        for module, names in expected.items():
            self.assertEqual(set(module.__all__), set(names.split()))
            for name in module.__all__:
                self.assertTrue(hasattr(module, name), name)


class TestSchema(unittest.TestCase):
    def test_kinds_and_limits(self):
        schema = arch_schema()
        json.dumps(schema)
        parts = schema["properties"]

        def kinds(items):
            return items["items"]["properties"]["kind"]["enum"]

        self.assertEqual(kinds(parts["nodes"]), ["focal", "service", "entry", "store", "external"])
        self.assertEqual(
            kinds(parts["edges"]), ["primary", "secondary", "async", "change", "danger"]
        )
        flow = parts["flow"]["properties"]
        self.assertEqual(kinds(flow["nodes"]), list(flow_view.NODE_KINDS))
        self.assertEqual(kinds(flow["edges"]), list(flow_view.EDGE_KINDS))
        self.assertIn("zones", parts)
        self.assertEqual(schema["recommended_label_limits"]["edge_label"], 18)
        self.assertEqual(schema["recommended_label_limits"]["flow_node_subtitle"], 36)

    def test_is_fresh(self):
        arch_schema()["recommended_label_limits"].clear()
        arch_schema()["properties"].clear()
        self.assertTrue(arch_schema()["recommended_label_limits"])
        self.assertTrue(arch_schema()["properties"])


class TestContext(RepoCase):
    def test_context(self):
        context = calypso.build_llm_context(self.repo)
        self.assertEqual(json.loads(json.dumps(context)), context)
        self.assertEqual(context, calypso.build_llm_context(self.repo))
        self.assertEqual(
            list(context),
            [
                "project",
                "areas",
                "top_connections",
                "entrypoints",
                "external_signals",
                "arch_schema",
            ],
        )
        self.assertEqual(
            context["project"],
            {"name": "shop", "description": "Sells things.", "readme": "A small shop. It sells."},
        )
        areas = {area["name"]: area for area in context["areas"]}
        self.assertEqual(list(areas), ["Entry points", "core", "db"])
        self.assertEqual(
            areas["core"],
            {
                "name": "core",
                "files": 2,
                "lines": 29,
                "doc": "Runs the orders.",
                "paths": ["core/"],
                "is_foundation": False,
            },
        )
        self.assertEqual(
            context["top_connections"],
            [
                {"source": "Entry points", "target": "core", "imports": 1},
                {"source": "core", "target": "db", "imports": 1},
            ],
        )
        self.assertEqual(context["arch_schema"], arch_schema())

    def test_only_production_code(self):
        context = calypso.build_llm_context(self.repo)
        (entry,) = context["entrypoints"]
        self.assertEqual(entry["path"], "src/shop/cli.py")
        self.assertEqual(entry["areas"], ["Entry points", "core", "db"])
        self.assertEqual(
            {
                category: [signal["name"] for signal in signals]
                for category, signals in context["external_signals"].items()
            },
            {
                "cli": ["argparse"],
                "db": ["sqlite3"],
                "git": ["git"],
                "http": ["requests"],
                "subprocess": ["subprocess"],
                "other": ["numpy"],
            },
        )
        self.assertEqual(
            context["external_signals"]["git"],
            [{"name": "git", "file_count": 1, "files": ["src/shop/core/run.py"]}],
        )

    def test_max_depth(self):
        (entry,) = calypso.build_llm_context(self.repo, max_depth=0)["entrypoints"]
        self.assertEqual(entry["areas"], ["Entry points"])

    def test_missing_or_broken_project_files(self):
        (self.repo / "README.md").unlink()
        for content in ("[project", "project = 1", "[project]\nname = 1"):
            self.write("pyproject.toml", content)
            self.assertEqual(
                calypso.build_llm_context(self.repo)["project"],
                {"name": "work", "description": "", "readme": ""},
            )

    def test_repository_without_code(self):
        empty = self.repo / "empty"
        empty.mkdir()
        context = calypso.build_llm_context(empty)
        self.assertEqual((context["areas"], context["entrypoints"]), ([], []))

    def test_readme_paragraph(self):
        for text, expected in {
            "Title\n=====\n\nWords *here*.": "Words *here*.",
            "# Title\nDirectly below.\n": "Directly below.",
            "<!-- a\n\nb -->\n<p>x</p>\n\n```\ncode\n\nmore\n```\n\nProse.": "Prose.",
            "# Title\r\n\r\n- item\r\n\r\nProse.\r\n": "Prose.",
            "# Only a title": "",
        }.items():
            with self.subTest(text):
                self.assertEqual(calypso._first_paragraph(text), expected)
        self.assertEqual(len(calypso._first_paragraph("word " * 500)), 500)

    def test_areas_and_story_files(self):
        self.write(
            ".atlas-areas.json",
            {
                "scope": "shop",
                "areas": [
                    {"name": "All", "paths": ["cli.py", "core/"]},
                    {"name": "Data", "paths": ["db/"], "foundation": True},
                ],
            },
        )
        self.write(
            ".atlas-story.json",
            {
                "bands": [{"id": "b", "name": "Band"}],
                "areas": [{"name": "All", "role": "Everything", "band": "b"}],
                "main_route": [{"label": "Go"}],
            },
        )
        areas = calypso.build_llm_context(self.repo)["areas"]
        self.assertEqual(
            [(a["name"], a["is_foundation"]) for a in areas], [("All", False), ("Data", True)]
        )
        self.assertEqual(areas[0]["doc"], "Everything")


class TestValidation(RepoCase):
    def check(self, *expected, spec=None):
        """Validate, and compare the rules of all issues with ``expected``."""
        spec = self.spec if spec is None else spec
        result = dione.validate_arch_spec(self.repo, spec)
        strict = dione.validate_arch_spec(self.repo, spec, strict=True)
        self.assertEqual(
            [issue.rule for issue in (*result.errors, *result.warnings)], list(expected), result
        )
        self.assertEqual(result.valid, not result.errors)
        self.assertEqual(strict.valid, not expected)
        self.assertEqual((strict.errors, strict.warnings), (result.errors, result.warnings))
        for issue in (*result.errors, *result.warnings):
            self.assertEqual(issue.level, "error" if issue in result.errors else "warning")
        return result

    def node(self, name):
        return next(node for node in self.spec["nodes"] if node["id"] == name)

    def test_valid(self):
        before = copy.deepcopy(self.spec)
        self.check()
        self.assertEqual(self.spec, before)

    def test_values(self):
        issue = dione.ArchValidationIssue("error", "rule", "text")
        self.assertEqual(issue.to_dict(), {"level": "error", "rule": "rule", "message": "text"})
        result = dione.ArchValidationResult(False, (issue,), ())
        self.assertEqual(
            result.to_dict(), {"valid": False, "errors": [issue.to_dict()], "warnings": []}
        )
        with self.assertRaises(FrozenInstanceError):
            issue.level = "warning"
        with self.assertRaises(FrozenInstanceError):
            result.valid = True
        with self.assertRaises(ValueError):
            dione.ArchValidationIssue("info", "rule", "text")

    def test_missing_and_unreadable(self):
        def rules(**options):
            return [i.rule for i in dione.validate_arch_spec(self.repo, **options).errors]

        self.assertEqual(rules(), ["missing-blueprint"])
        self.assertEqual(rules(spec={}), ["missing-blueprint"])
        self.assertEqual(rules(spec={"flow": {}}), ["missing-blueprint"])
        self.assertEqual(rules(spec=[]), ["invalid-blueprint"])
        self.assertEqual(rules(arch_path=self.repo / "no.json"), ["missing-blueprint"])
        self.write(ARCH_FILENAME, "{")
        self.assertEqual(rules(), ["invalid-blueprint"])
        draft = self.write("draft.json", self.spec)
        self.assertEqual(rules(arch_path=draft), [])
        self.assertEqual(rules(spec=self.spec), [])
        self.write(ARCH_FILENAME, self.spec)
        self.assertEqual(rules(), [])
        self.assertEqual(load_arch_spec(self.repo), self.spec)

    def test_schema(self):
        self.node("core")["color"] = "red"
        self.spec["flow"]["nodes"][0]["kind"] = "begin"
        self.check("schema", "schema")

    def test_unknown_kinds(self):
        self.node("core")["kind"] = "core"  # drawn as focal, but not in the schema
        self.spec["edges"][2]["kind"] = "thick"
        self.check("schema", "schema")

    def test_unknown_areas(self):
        self.node("user")["area"] = "anything"  # not looked at for an external node
        self.check()
        self.node("gate")["area"] = "Core"
        self.spec["flow"]["nodes"][1]["area"] = "nowhere"
        result = self.check("unknown-area", "unknown-area")
        self.assertIn("valid: Entry points, core, db", result.errors[0].message)

    def test_orphans(self):
        self.spec["nodes"].append({"id": "alone", "title": "Alone"})
        self.spec["flow"]["nodes"] += [{"id": "p", "label": "P"}, {"id": "q", "label": "Q"}]
        self.spec["flow"]["edges"].append({"source": "p", "target": "q"})
        result = self.check("orphan-node", "orphan-node", "orphan-node")
        for name, issue in zip(("alone", "p", "q"), result.errors, strict=False):
            self.assertIn(repr(name), issue.message)

    def test_single_node_is_no_orphan(self):
        self.check(
            "unmapped-area",
            "unmapped-area",
            spec={"nodes": [{"id": "a", "title": "A", "area": "core"}]},
        )

    def test_focal(self):
        self.node("db")["kind"] = "focal"
        self.check("multiple-focal")

    def test_flow_ends(self):
        for node in self.spec["flow"]["nodes"]:
            node["kind"] = "step"
        self.check("flow-without-start", "flow-without-end")

    def test_decisions(self):
        del self.spec["flow"]["edges"][1]["label"]
        self.check("unlabeled-decision")
        self.spec["flow"]["edges"][1:] = [
            {"source": "x", "target": "d"},
            {"source": "s", "target": "e"},
        ]
        self.check("incomplete-decision")

    def test_return_path(self):
        del self.spec["edges"][1]
        self.check("missing-return-path")
        # An actor that is only ever used gets nothing back.
        self.spec["edges"][0] = {"source": "cli", "target": "user"}
        self.check()

    def test_gate_verdict(self):
        gate = self.spec["edges"].pop(4)
        self.check("gate-without-verdict")
        self.spec["edges"].append({"source": "gate", "target": "db"})
        self.check("gate-without-verdict")
        for label in ("SAVE", "PASSWORD", "NOTES"):  # says what is passed on, not a verdict
            self.spec["edges"][-1]["label"] = label
            self.check("gate-without-verdict")
        self.spec["edges"][-1]["kind"] = "change"  # only a color
        self.check("gate-without-verdict")
        for label in ("PASS", "Approved: save", "NOT_OK"):
            self.spec["edges"][-1] = {"source": "gate", "target": "db", "label": label}
            self.check()
        self.spec["edges"][-1] = {**gate, "kind": "primary"}  # it goes back
        self.node("gate")["badge"] = "review"
        self.check()

    def test_gate_branch(self):
        self.spec["flow"] = {
            "nodes": [
                {"id": "s", "label": "S", "kind": "start"},
                {"id": "e", "label": "E", "kind": "end"},
            ],
            "edges": [{"source": "s", "target": "e"}],
        }
        self.check("gate-without-branch")
        del self.spec["flow"]
        self.check("gate-without-branch")
        self.node("gate")["badge"] = "SVC"
        self.check()

    def test_major_areas(self):
        self.node("db")["area"] = ""
        self.check("unmapped-area")
        self.write(
            ".atlas-areas.json",
            {
                "scope": "shop",
                "areas": [
                    {"name": "Entry points", "paths": ["cli.py"]},
                    {"name": "core", "paths": ["core/"]},
                    {"name": "db", "paths": ["db/"], "foundation": True},
                ],
            },
        )
        self.check()
        self.write("src/shop/core/run.py", "# line\n" * 1000)
        self.node("cli")["area"] = ""  # no longer a major one
        self.check()

    def test_label_lengths(self):
        self.spec["edges"][0]["label"] = "x" * 18
        self.spec["flow"]["edges"][1]["label"] = "x" * 16
        self.spec["flow"]["nodes"][1]["subtitle"] = "x" * 36
        self.spec["flow"]["nodes"][0]["subtitle"] = "x" * 50  # not a diamond
        self.check()
        self.spec["edges"][0]["label"] += "x"
        self.spec["flow"]["edges"][1]["label"] += "x"
        self.spec["flow"]["nodes"][1]["subtitle"] += "x"
        self.check("long-label", "long-subtitle", "long-label")

    def test_every_limit_is_checked(self):
        nodes, zones = self.spec["nodes"], self.spec["zones"]
        for item, field, limit in (
            (nodes[2], "title", 20),
            (nodes[2], "subtitle", 28),
            (nodes[2], "badge", 12),
            (nodes[2], "step", 6),
            (zones[0], "label", 22),
            (self.spec["flow"]["nodes"][0], "label", 28),
        ):
            with self.subTest(field, limit=limit):
                before = item.get(field, "")
                item[field] = "x" * limit
                self.check()
                item[field] += "x"
                result = self.check("long-label")
                self.assertIn(
                    f"{limit + 1} characters, more than {limit}", result.warnings[0].message
                )
                item[field] = before

    def test_edges_need_an_import(self):
        edges = self.spec["edges"]
        edges.append({"source": "db", "target": "core", "label": "ROWS"})  # back is fine
        self.check()
        edges.append({"source": "cli", "target": "db", "label": "WRITE"})
        result = self.check("unbacked-edge")
        for text in ("'cli' -> 'db'", "'Entry points'", "async"):
            self.assertIn(text, result.warnings[0].message)
        edges[-1]["kind"] = "async"  # a handoff at runtime
        self.check()
        edges[-1] = {"source": "user", "target": "db"}  # from outside
        self.check()
        # Nothing is known about a node without an area.
        self.spec["nodes"].append({"id": "queue", "title": "Queue"})
        edges[-1] = {"source": "queue", "target": "db"}
        self.check()

    def test_edges_across_an_area_that_is_not_shown(self):
        self.spec["nodes"][2:4] = []
        self.spec["edges"] = [*self.spec["edges"][:2], {"source": "cli", "target": "db"}]
        self.check("unmapped-area")

    def test_session(self):
        def changed(**overrides):
            return refine_session(create_session(self.repo), feedback="", overrides_patch=overrides)

        session = changed(rename_areas={"core": "Engine"})
        for name in ("core", "Engine"):
            self.node("core")["area"] = self.node("gate")["area"] = name
            self.assertTrue(
                dione.validate_arch_spec(self.repo, self.spec, strict=True, session=session).valid
            )
        # Names that change places: only the edge from the entry to "core" has an import.
        session = changed(rename_areas={"core": "db", "db": "core"})
        for own, options in (("core", {}), ("db", {"session_names": True})):
            spec = {
                "nodes": [
                    {"id": "cli", "title": "CLI", "area": "Entry points"},
                    {"id": "x", "title": "X", "area": own},
                ],
                "edges": [{"source": "cli", "target": "x"}],
            }
            other = {"core": "db", "db": "core"}[own]
            for area, backed in ((own, True), (other, False)):
                spec["nodes"][1]["area"] = area
                # Shown, so that no chain of imports leads through it.
                hidden = {"id": "y", "title": "Y", "area": other if backed else own}
                result = dione.validate_arch_spec(
                    self.repo,
                    {**spec, "nodes": [*spec["nodes"], hidden]},
                    session=session,
                    **options,
                )
                self.assertEqual("unbacked-edge" not in [w.rule for w in result.warnings], backed)
        self.node("core")["area"] = self.node("gate")["area"] = "core"
        session = changed(exclude_paths=["src/shop/db"])
        [issue] = dione.validate_arch_spec(self.repo, self.spec, session=session).errors
        self.assertEqual(issue.rule, "unknown-area")
        self.assertNotIn("db", issue.message.partition("valid:")[2])
        self.assertEqual(
            [
                area["name"]
                for area in calypso.build_llm_context(self.repo, session=session)["areas"]
            ],
            ["Entry points", "core"],
        )

    def test_flow_only(self):
        # The areas of a flow do not count: no node of the architecture refers to any.
        result = self.check(*["unmapped-area"] * 3, spec={"flow": self.spec["flow"]})
        for name, issue in zip(("Entry points", "core", "db"), result.warnings, strict=False):
            self.assertIn(repr(name), issue.message)
        # An architecture that cannot be read is an error, and says nothing about areas.
        self.check("schema", spec={"nodes": [], "flow": self.spec["flow"]})

    def test_invalid_areas_file(self):
        self.write(".atlas-areas.json", "{}")
        with self.assertRaisesRegex(ValueError, "scope"):
            dione.validate_arch_spec(self.repo, self.spec)


class TestCommands(RepoCase):
    def test_context(self):
        out, _ = self.run_main("context", self.repo, "--json")
        self.assertEqual(json.loads(out), calypso.build_llm_context(self.repo))
        out, _ = self.run_main("context", self.repo)
        for text in (
            "Project: shop",
            "core: 2 file(s)",
            "core -> db",
            "src/shop/cli.py",
            "http: requests",
        ):
            self.assertIn(text, out)

    def test_validate(self):
        out, _ = self.run_main("validate-arch", self.repo, status=1)
        self.assertIn("error: [missing-blueprint]", out)
        self.write(ARCH_FILENAME, self.spec)
        out, _ = self.run_main("validate-arch", self.repo, "--strict")
        self.assertEqual(out, "The blueprint is valid: 0 error(s), 0 warning(s)\n")

        self.spec["edges"][0]["label"] = "x" * 19
        draft = self.write("draft.json", self.spec)
        out, _ = self.run_main("validate-arch", self.repo, "--arch", draft)
        self.assertIn("warning: [long-label]", out)
        out, _ = self.run_main(
            "validate-arch", self.repo, "--arch", draft, "--strict", "--json", status=1
        )
        self.assertEqual(
            json.loads(out), dione.validate_arch_spec(self.repo, self.spec, strict=True).to_dict()
        )

    def test_validate_flow_only(self):
        self.write(ARCH_FILENAME, {"flow": self.spec["flow"]})
        self.run_main("validate-arch", self.repo)
        out, _ = self.run_main("validate-arch", self.repo, "--strict", "--json", status=1)
        result = json.loads(out)
        self.assertFalse(result["valid"])
        self.assertEqual({issue["rule"] for issue in result["warnings"]}, {"unmapped-area"})

    def test_failures(self):
        for command in ("context", "validate-arch"):
            _, err = self.run_main(command, self.repo / "missing", status=1)
            self.assertIn("not a directory", err)
            self.run_main(command, status=2)
        _, err = self.run_main("validate-arch", self.repo, "--arch", "", status=1)
        self.assertIn("--arch", err)
        self.write(".atlas-areas.json", "{}")
        for command in ("context", "validate-arch"):
            _, err = self.run_main(command, self.repo, status=1)
            self.assertIn("scope", err)

    def test_facades_do_not_print(self):
        out = io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
            mock.patch("builtins.input", side_effect=AssertionError),
        ):
            calypso.build_llm_context(self.repo)
            dione.validate_arch_spec(self.repo, {"nodes": 1})
        self.assertEqual(out.getvalue(), "")

    def test_density_warnings(self):
        nodes = [{"id": "n0", "title": "Core", "kind": "focal", "area": "core", "column": 0}]
        nodes += [
            {"id": f"n{i}", "title": f"Svc {i}", "kind": "service", "area": "core", "column": 1}
            for i in range(1, 13)
        ]
        edges = [
            {"source": "n0", "target": f"n{i}", "label": "CALL", "kind": "primary"}
            for i in range(1, 13)
        ]
        edges += [
            {"source": f"n{i}", "target": f"n{i + 1}", "label": "NEXT", "kind": "secondary"}
            for i in range(1, 8)
        ]
        result = dione.validate_arch_spec(self.repo, {"nodes": nodes, "edges": edges}, strict=True)
        rules = {w.rule for w in result.warnings}
        self.assertIn("too-many-nodes", rules)
        self.assertIn("too-many-edges", rules)
        self.assertIn("crowded-column", rules)
        self.assertFalse(result.valid)

    def test_skill(self):
        skill = (_ROOT / ".agents/skills/atlas/SKILL.md").read_text(encoding="utf-8")
        for text in (
            "atlas context",
            "atlas validate-arch",
            "--strict",
            "Architecture Completeness Checklist",
            "Actors + return paths",
            "Control flow",
            "Artifact/isolation handoffs",
            "Feedback loops",
        ):
            self.assertIn(text, skill)


if __name__ == "__main__":
    unittest.main()
