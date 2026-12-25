import contextlib
import copy
import io
import json
import os
import re
import time
import tomllib
import unittest
from dataclasses import FrozenInstanceError
from unittest import mock

from atlas import calypso, dione, maia
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    FLOW_EDGE_KINDS,
    FLOW_NODE_KINDS,
    OMISSION_KINDS,
    ArchNode,
    BlueprintNotes,
    FlowNode,
    Guarantee,
    Omission,
    arch_schema,
    architecture_from_blueprint,
    flow_from_blueprint,
    load_arch_spec,
    notes_from_blueprint,
)
from atlas.project.session import create_session, refine_session
from tests.helpers import ROOT, TempDirCase, make_reparse_point, run_cli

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

SPEC: dict = {
    "zones": [{"id": "z", "label": "Execution"}],
    "nodes": [
        {"id": "user", "title": "User", "kind": "external", "badge": "EXT"},
        {"id": "cli", "title": "CLI", "kind": "entry", "area": "Entry points"},
        {"id": "core", "title": "Core", "kind": "focal", "zone": "z", "area": "core"},
        {"id": "gate", "title": "Check", "badge": "GATE", "area": "core", "bypass": "none"},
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
    "omitted": [
        {"what": "The tables", "reason": "They change often", "node": "db"},
        {"what": "The queue", "reason": "It is a detail", "node": "core"},
    ],
}


class RepoCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "work"
        for path, text in FILES.items():
            self.write(path, text)
        self.spec = copy.deepcopy(SPEC)

    def write(self, path, text):
        path = self.repo / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        return path

    def run_main(self, *argv, status=0):
        found, out, err = run_cli(*argv)
        self.assertEqual(found, status, err)
        return out, err


class TestFacades(unittest.TestCase):
    def test_scripts(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(
            project["scripts"],
            {"atlas": "atlas.cli:main"},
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
        self.assertEqual(kinds(flow["nodes"]), list(FLOW_NODE_KINDS))
        self.assertEqual(kinds(flow["edges"]), list(FLOW_EDGE_KINDS))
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

    def test_readme_with_many_unclosed_comments(self):
        (self.repo / "README.md").write_text("Shop.\n\n" + "<!--" * 60_000, encoding="utf-8")
        start = time.perf_counter()
        calypso.build_llm_context(self.repo)  # took 18 seconds when each searched the rest
        self.assertLess(time.perf_counter() - start, 5)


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
            result.to_dict(),
            {"valid": False, "errors": [issue.to_dict()], "warnings": [], "advice": []},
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
        self.spec["flow"]["nodes"] += [
            {"id": "p", "label": "P", "can_fail": False},
            {"id": "q", "label": "Q", "can_fail": False},
        ]
        self.spec["flow"]["edges"].append({"source": "p", "target": "q"})
        result = self.check("orphan-node", "orphan-node", "orphan-node")
        for name, issue in zip(("alone", "p", "q"), result.errors, strict=False):
            self.assertIn(repr(name), issue.message)

    def test_single_node_is_no_orphan(self):
        self.check(
            "unmapped-area",
            "unmapped-area",
            spec={
                "nodes": [{"id": "a", "title": "A", "area": "core"}],
                "omitted": [{"what": "Its parts", "reason": "One box", "node": "a"}],
            },
        )

    def test_focal(self):
        self.node("db")["kind"] = "focal"
        self.check("multiple-focal")

    def test_flow_ends(self):
        for node in self.spec["flow"]["nodes"]:
            node.update(kind="step", can_fail=False)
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
        self.spec["omitted"].pop()  # it names one of these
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
        flow = {"flow": self.spec["flow"], "omitted": []}
        result = self.check(*["unmapped-area"] * 3, spec=flow)
        for name, issue in zip(("Entry points", "core", "db"), result.warnings, strict=False):
            self.assertIn(repr(name), issue.message)
        # An architecture that cannot be read is an error, and says nothing about areas.
        self.check("schema", spec={**flow, "nodes": []})

    def test_invalid_areas_file(self):
        self.write(".atlas-areas.json", "{}")
        with self.assertRaisesRegex(ValueError, "scope"):
            dione.validate_arch_spec(self.repo, self.spec)


class TestNotes(RepoCase):
    """What a blueprint says that it leaves out, and what is asked of it."""

    def rules(self, **options):
        result = dione.validate_arch_spec(self.repo, self.spec, **options)
        issues = (*result.errors, *result.warnings, *result.advice)
        return [(issue.level, issue.rule) for issue in issues]

    def omit(self, **item):
        self.spec["omitted"].append({"what": "Something", "reason": "A reason", **item})

    def flow_step(self, **fields):
        """Put a step with only one way out before the decision."""
        step = {"id": "p", "label": "Pack", **fields}
        self.spec["flow"]["nodes"].append(step)
        self.spec["flow"]["edges"][0] = {"source": "s", "target": "p", "kind": "happy"}
        self.spec["flow"]["edges"].append({"source": "p", "target": "d", "kind": "happy"})
        return step

    def test_reading(self):
        self.assertEqual(notes_from_blueprint({}), BlueprintNotes(None, (), ""))
        self.assertEqual(notes_from_blueprint({"omitted": []}).omitted, ())
        notes = notes_from_blueprint(
            {
                "omitted": [
                    {"what": "W", "reason": "R"},
                    {
                        "what": "W",
                        "reason": "R",
                        "kind": "failure",
                        "node": "a",
                        "flow_node": "b",
                        "where": "c.py:1",
                    },
                ],
                "guarantees": [{"text": "T"}, {"text": "T", "bypass": "B", "where": "c.py"}],
                "written_by": "person",
            }
        )
        self.assertEqual(
            notes.omitted, (Omission("W", "R"), Omission("W", "R", "failure", "a", "b", "c.py:1"))
        )
        self.assertEqual(notes.guarantees, (Guarantee("T"), Guarantee("T", "B", "c.py")))
        self.assertEqual(notes.written_by, "person")

    def test_refuses_wrong_notes(self):
        omission, guarantee = {"what": "W", "reason": "R"}, {"text": "T"}
        for spec, message in (
            ({"omitted": None}, "omitted"),
            ({"omitted": {}}, "omitted"),
            ({"omitted": [omission, 1]}, "item 2 of omitted"),
            ({"omitted": [{"what": "W"}]}, "reason of item 1 of omitted"),
            ({"omitted": [{**omission, "what": " "}]}, "what of item 1 of omitted"),
            ({"omitted": [{**omission, "what": "x" * 201}]}, "200"),
            ({"omitted": [{**omission, "kind": "bug"}]}, "kind of item 1 of omitted"),
            ({"omitted": [{**omission, "kind": []}]}, "kind of item 1 of omitted"),
            ({"omitted": [{**omission, "why": "x"}]}, "unknown keys: 'why'"),
            ({"omitted": [{**omission, "node": 1}]}, "node of item 1 of omitted"),
            ({"omitted": [{**omission, "where": None}]}, "where of item 1 of omitted"),
            ({"omitted": [omission] * 41}, "more than 40 omitted"),
            ({"guarantees": "x"}, "guarantees"),
            ({"guarantees": [{}]}, "text of item 1 of guarantees"),
            ({"guarantees": [{**guarantee, "bypass": True}]}, "bypass of item 1"),
            ({"guarantees": [{**guarantee, "kind": "rule"}]}, "unknown keys"),
            ({"guarantees": [guarantee] * 13}, "more than 12 guarantees"),
            ({"written_by": "robot"}, "written_by"),
            ({"written_by": None}, "written_by"),
        ):
            with self.subTest(message=message, spec=str(spec)[:60]):
                with self.assertRaisesRegex(ValueError, message):
                    notes_from_blueprint(spec)
                self.write(ARCH_FILENAME, spec)
                with self.assertRaisesRegex(ValueError, message):
                    load_arch_spec(self.repo)
                result = dione.validate_arch_spec(self.repo, {**self.spec, **spec})
                self.assertEqual([issue.rule for issue in result.errors], ["schema"])
                self.assertEqual(result.warnings, ())

    def test_node_fields(self):
        self.assertEqual(architecture_from_blueprint(self.spec).nodes[3].bypass, "none")
        plain, full = flow_from_blueprint(
            {
                "nodes": [
                    {"id": "a", "label": "A"},
                    {
                        "id": "b",
                        "label": "B",
                        "actor": "person",
                        "bypass": "--yes",
                        "can_fail": False,
                    },
                ]
            }
        ).nodes
        self.assertEqual((plain.actor, plain.bypass, plain.can_fail), ("system", "", None))
        self.assertEqual((full.actor, full.bypass, full.can_fail), ("person", "--yes", False))
        for field, value in (
            ("actor", "robot"),
            ("actor", None),
            ("bypass", 1),
            ("can_fail", None),
            ("can_fail", 0),
            ("can_fail", "false"),
        ):
            with (
                self.subTest(field, value=value),
                self.assertRaisesRegex(ValueError, f"{field} of item 1 of nodes"),
            ):
                flow_from_blueprint({"nodes": [{"id": "a", "label": "A", field: value}]})

    def test_schema_describes_the_notes(self):
        parts = arch_schema()["properties"]
        for key, cls, required, most in (
            ("omitted", Omission, ["what", "reason"], 40),
            ("guarantees", Guarantee, ["text"], 12),
        ):
            self.assertEqual(set(parts[key]["items"]["properties"]), set(cls.__dataclass_fields__))
            self.assertEqual(parts[key]["items"]["required"], required)
            self.assertEqual(parts[key]["maxItems"], most)
        self.assertEqual(
            parts["omitted"]["items"]["properties"]["kind"]["enum"], list(OMISSION_KINDS)
        )
        self.assertEqual(parts["written_by"]["enum"], ["agent", "person"])
        for nodes, fields in (
            (parts["nodes"], ArchNode.__dataclass_fields__),
            (parts["flow"]["properties"]["nodes"], FlowNode.__dataclass_fields__),
        ):
            self.assertEqual(set(nodes["items"]["properties"]), set(fields))

    def test_undeclared_omissions(self):
        del self.spec["omitted"]
        del self.spec["nodes"][3]["bypass"]  # not asked for without the list
        self.flow_step(actor="person")
        box = ("warning", "oversized-box")
        self.assertEqual(self.rules(), [box, ("warning", "undeclared-omissions")])
        self.assertEqual(
            self.rules(require_omissions=True), [("error", "undeclared-omissions"), box]
        )
        self.assertTrue(dione.validate_arch_spec(self.repo, self.spec).valid)
        self.assertFalse(
            dione.validate_arch_spec(self.repo, self.spec, require_omissions=True).valid
        )

    def test_unexplained_failure(self):
        step = self.flow_step()
        found = [("error", "unexplained-failure")]
        self.assertEqual(self.rules(), found)
        step["can_fail"] = True
        self.assertEqual(self.rules(), found)
        step["can_fail"] = False
        self.assertEqual(self.rules(), [])
        del step["can_fail"]

        self.omit(kind="step", flow_node="p")
        self.assertEqual(self.rules(), found)
        self.spec["omitted"][-1]["kind"] = "failure"
        self.assertEqual(self.rules(), [])
        self.spec["omitted"].pop()

        edges = self.spec["flow"]["edges"]
        edges.append({"source": "p", "target": "x", "kind": "happy"})
        self.assertEqual(self.rules(), found)
        for kind in ("branch", "loop", "stop"):
            edges[-1]["kind"] = kind
            self.assertEqual(self.rules(), [], kind)
        edges.pop()
        edges[-1]["kind"] = "branch"  # the only way out is no exit
        self.assertEqual(self.rules(), found)

    def test_undeclared_bypass(self):
        found = [("error", "undeclared-bypass")]
        gate = self.spec["nodes"][3]
        del gate["bypass"]
        for gate["badge"] in ("GATE", "review"):
            self.assertEqual(self.rules(), found)
        for gate["bypass"] in ("NONE", "--force, off by default"):
            self.assertEqual(self.rules(), [])

        decision = self.spec["flow"]["nodes"][1]
        decision["actor"] = "person"
        self.assertEqual(self.rules(), found)
        decision["bypass"] = "None"
        self.assertEqual(self.rules(), [])
        step = self.flow_step(actor="person", can_fail=False)
        self.assertEqual(self.rules(), found)
        step["bypass"] = "none"
        self.assertEqual(self.rules(), [])
        self.spec["flow"]["nodes"][0]["actor"] = "person"  # a start asks for no approval
        self.assertEqual(self.rules(), [])

    def test_an_edge_for_two_outcomes(self):
        found = [("warning", "mixed-outcome")]
        for edges in (self.spec["edges"], self.spec["flow"]["edges"]):
            edge = next(edge for edge in edges if edge.get("label"))
            before = edge["label"]
            for edge["label"] in ("PASS or REJECTED", "PASS / FAIL", "next, conflict"):
                self.assertEqual(self.rules(), found, edge["label"])
            for edge["label"] in ("failed or busy", "PASS", "not valid, error", "yes, all PASS"):
                self.assertNotIn(found[0], self.rules(), edge["label"])
            edge["label"] = before
        # Two edges between the same nodes are fine.
        edge = next(edge for edge in self.spec["edges"] if edge.get("label"))
        self.spec["edges"].append({**edge, "label": "FAILED", "kind": "danger"})
        self.assertEqual(self.rules(), [])

    def test_unclear_bypass(self):
        found = [("warning", "unclear-bypass")]
        for node in (self.spec["nodes"][3], self.spec["flow"]["nodes"][1]):
            before = node.get("bypass", "none")
            for node["bypass"] in ("No automatic way, but --by is any name", "None automatic"):
                self.assertEqual(self.rules(), found)
            for node["bypass"] in ("none: this is no approval", "None.", "--force", "Notes: yes"):
                self.assertEqual(self.rules(), [], node["bypass"])
            node["bypass"] = before

    def test_important_omissions(self):
        self.spec["omitted"] = [
            {"what": f"Part {n}", "reason": "Small", "important": True} for n in range(6)
        ]
        self.assertNotIn(("error", "schema"), self.rules())
        self.spec["omitted"].append({"what": "One more", "reason": "Small", "important": True})
        self.assertIn(("error", "schema"), self.rules())
        self.spec["omitted"][-1]["important"] = "no"
        self.assertIn(("error", "schema"), self.rules())

    def test_unknown_omission_node(self):
        self.omit(node="d")  # of the other diagram
        self.omit(flow_node="db")
        result = dione.validate_arch_spec(self.repo, self.spec)
        self.assertEqual([i.rule for i in result.errors], ["unknown-omission-node"] * 2)
        self.assertIn("node of item 3 of omitted is unknown: 'd'", result.errors[0].message)
        self.assertIn("flow_node of item 4 of omitted is unknown: 'db'", result.errors[1].message)
        self.spec["omitted"][2:] = []
        self.omit(node="db", flow_node="d")
        self.assertEqual(self.rules(), [])
        del self.spec["flow"]
        self.assertIn(("error", "unknown-omission-node"), self.rules())

    def test_locations(self):
        self.write("src/shop/two.txt", "one\ntwo")
        self.write("src/shop/ended.txt", "one\ntwo\n")
        self.write("src/shop/empty.txt", "")
        for where in (
            "src/shop/two.txt",
            "src/shop/two.txt:2",
            "src/shop/ended.txt:2",
            "README.md:1",
        ):
            with self.subTest(where):
                self.spec["omitted"][0]["where"] = where
                self.spec["guarantees"] = [{"text": "T", "where": where}]
                self.assertEqual(self.rules(), [])
        for where in (
            "missing.py",
            "src/shop",
            "src/shop/",
            "src//shop/two.txt",
            "./README.md",
            "README.md/x",
            "src/shop/two.txt:0",
            "src/shop/two.txt:3",
            "src/shop/ended.txt:3",
            "src/shop/empty.txt:1",
            "src/shop/two.txt:" + "9" * 100,
            "src/shop/two.txt:x",
            "src/shop/two.txt:1:1",
            "src/shop/two.txt:",
            "src/shop/two.txt::$DATA",
            "src/shop/two.txt.",
            "src/shop/TWO.txt",
            "src/../README.md",
            "../work/README.md",
            "src\\shop\\two.txt",
            "/README.md",
            "//server/share/x",
            "C:/README.md",
            "C:README.md",
            (self.repo / "README.md").as_posix(),
            ":1",
        ):
            with self.subTest(where):
                self.spec["omitted"][0]["where"] = where
                self.spec["guarantees"] = [{"text": "T", "where": where}]
                self.assertEqual(self.rules(), [("error", "unknown-location")] * 2)
        # The rule also holds for a blueprint that does not say what it leaves out.
        del self.spec["omitted"]
        self.assertIn(("error", "unknown-location"), self.rules())

    def test_a_late_line(self):
        path = self.write("long.txt", "")
        path.write_bytes(b"x\n" * 300_000)  # longer than what is read at once
        for number, refused in ((300_000, False), (300_001, True)):
            self.spec["guarantees"] = [{"text": "T", "where": f"long.txt:{number}"}]
            self.assertEqual(bool(self.rules()), refused)

    def test_locations_never_follow_links(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret\n", encoding="utf-8")
        folder, hard = self.repo / "linked", self.repo / "hard.txt"
        os.link(outside / "secret.txt", hard)
        if os.name == "nt":  # a junction needs no privilege
            import _winapi

            _winapi.CreateJunction(str(outside), str(folder))
        else:
            folder.symlink_to(outside, target_is_directory=True)
        self.addCleanup(os.unlink, folder)
        for where in ("linked/secret.txt:1", "linked", "hard.txt:1"):
            self.spec["guarantees"] = [{"text": "T", "where": where}]
            with (
                self.subTest(where),
                mock.patch("atlas.common.files._has_line", side_effect=AssertionError),
            ):
                result = dione.validate_arch_spec(self.repo, self.spec)
                self.assertEqual([i.rule for i in result.errors], ["unknown-location"])
                self.assertIn("link", result.errors[0].message)

    @unittest.skipUnless(os.name == "nt", "only Windows has reparse points")
    def test_locations_refuse_other_reparse_points(self):
        make_reparse_point(self.write("app.txt", "x\n"), 0x8000001B)
        self.spec["guarantees"] = [{"text": "T", "where": "app.txt:1"}]
        self.assertEqual(self.rules(), [("error", "unknown-location")])

    def test_catch_all_area(self):
        for number in range(10):
            self.write(f"src/shop/part{number}/__init__.py", "# line\n" * (number + 1))
        areas = [area["name"] for area in calypso.build_llm_context(self.repo)["areas"]]
        self.assertIn("Other", areas)
        self.spec["nodes"].append({"id": "rest", "title": "Rest", "area": "Other"})
        self.spec["edges"].append({"source": "core", "target": "rest", "kind": "async"})
        found = ("warning", "catch-all-area")
        self.assertIn(found, self.rules())
        self.omit(node="rest")
        self.assertNotIn(found, self.rules())
        self.spec["omitted"].pop()
        self.spec["nodes"][-1]["kind"] = "external"
        self.assertNotIn(found, self.rules())

    def test_an_area_that_somebody_called_other(self):
        self.write(
            ".atlas-areas.json",
            {
                "scope": "shop",
                "areas": [
                    {"name": "Entry points", "paths": ["cli.py"]},
                    {"name": "core", "paths": ["core/"]},
                    {"name": "Other", "paths": ["db/"]},
                ],
            },
        )
        self.spec["nodes"][4]["area"] = "Other"
        self.assertEqual(self.rules(), [])

    def test_oversized_box(self):
        self.spec["omitted"] = []
        result = dione.validate_arch_spec(self.repo, self.spec)
        self.assertEqual([issue.rule for issue in result.warnings], ["oversized-box"])
        self.assertRegex(result.warnings[0].message, r"'db'.*4\d\.\d%.*split")
        self.assertTrue(result.valid)
        self.omit(node="db")
        self.assertEqual(self.rules(), [])
        self.spec["omitted"] = []
        self.spec["nodes"].append({"id": "db2", "title": "Index", "area": "db"})
        self.spec["edges"].append({"source": "db", "target": "db2"})
        self.assertEqual(self.rules(), [])

    def test_too_many_edges_is_advice(self):
        edges = self.spec["edges"]
        edges += [{"source": "core", "target": "db", "label": f"E{n}"} for n in range(2)]
        self.assertEqual(self.rules(), [])  # 8 edges for 5 nodes
        edges.append({"source": "db", "target": "core"})
        self.assertEqual(self.rules(), [("advice", "too-many-edges")])
        result = dione.validate_arch_spec(self.repo, self.spec, strict=True)
        self.assertTrue(result.valid)
        for word in ("approval", "bypass", "failure", "write", "never"):
            self.assertIn(word, result.advice[0].message)
        self.assertEqual(result.to_dict()["advice"], [result.advice[0].to_dict()])

        self.write(ARCH_FILENAME, self.spec)
        out, _ = self.run_main("validate-arch", self.repo, "--strict")
        self.assertIn("advice: [too-many-edges]", out)
        self.assertIn("0 error(s), 0 warning(s), 1 piece(s) of advice\n", out)
        out, _ = self.run_main("validate-arch", self.repo, "--strict", "--json")
        self.assertEqual(json.loads(out), result.to_dict())

    def test_own_blueprint(self):
        spec = load_arch_spec(ROOT)
        assert spec is not None
        self.assertTrue(notes_from_blueprint(spec).omitted)
        result = dione.validate_arch_spec(ROOT, strict=True, require_omissions=True)
        self.assertTrue(result.valid, result)

    def test_notes_do_not_change_the_drawings(self):
        plain = copy.deepcopy(self.spec)
        del plain["omitted"], plain["nodes"][3]["bypass"]
        self.spec["nodes"][3]["bypass"] = "FORCE=1"
        self.spec["guarantees"] = [{"text": "<script>", "bypass": "<b>"}]
        self.spec["written_by"] = "agent"
        noted, other = (maia.build_atlas(self.repo, arch_spec=spec) for spec in (self.spec, plain))
        self.assertEqual(noted["graph.json"], other["graph.json"])
        drawings = [
            re.findall(r'<svg class="diagram-svg".*?</svg>', reports["report.html"], re.DOTALL)
            for reports in (noted, other)
        ]
        self.assertEqual(len(drawings[0]), 2)
        # Only a mark says that a node can be bypassed.
        self.assertIn(" *</text>", drawings[0][0])
        self.assertEqual([d.replace(" *</text>", "</text>") for d in drawings[0]], drawings[1])
        self.assertIn("&lt;script&gt;. Unless: &lt;b&gt;", noted["report.html"])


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
        self.assertEqual(
            {issue["rule"] for issue in result["warnings"]},
            {"unmapped-area", "undeclared-omissions"},
        )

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
            for i in range(1, 10)
        ]
        result = dione.validate_arch_spec(self.repo, {"nodes": nodes, "edges": edges}, strict=True)
        rules = {w.rule for w in result.warnings}
        self.assertIn("too-many-nodes", rules)
        self.assertNotIn("too-many-edges", rules)
        self.assertEqual([issue.rule for issue in result.advice], ["too-many-edges"])
        self.assertIn("crowded-column", rules)
        self.assertFalse(result.valid)

    def test_skill(self):
        skill = (ROOT / ".agents/skills/atlas/SKILL.md").read_text(encoding="utf-8")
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
