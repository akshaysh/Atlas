import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from repo_atlas import calypso
from repo_atlas.analysis import diff as diff_module
from repo_atlas.analysis.diff import ArchDiff, AreaDelta, diff_repo_refs
from repo_atlas.output import diff_report
from repo_atlas.output.design import BUILTIN_PRESETS, load_profile
from repo_atlas.output.diff_report import render_diff_html, render_diff_markdown
from repo_atlas.output.style_lint import lint_artifact
from tests.helpers import ROOT, TempDirCase, run_cli

HOSTILE = '<script>alert("x")</script> | `a`\n```'
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
_BASE = {
    "app/__init__.py": "",
    "app/api/__init__.py": "",
    "app/api/web.py": "from app.core import logic\n",
    "app/core/__init__.py": "",
    "app/core/logic.py": "X = 1\n",
    "app/core/left.py": "from app.core import right\n",
    "app/core/right.py": "from app.core import left\n",
    "app/old/__init__.py": "",
    "app/old/legacy.py": "from app.core import logic\n",
    "tests/test_app.py": "import app\n",
}
_HEAD = {
    "app/core/logic.py": "from app.api import web\nX = 1\n",  # closes a cycle with web
    "app/core/right.py": "Y = 1\n",  # resolves the other one
    "app/old/__init__.py": None,
    "app/old/legacy.py": None,
    "app/new/__init__.py": "",
    "app/new/feature.py": "from app.core import logic\n",
    "tests/test_more.py": "import app\n",
}


class Repo:
    """A Git repository in a folder, whose commits change some files."""

    def __init__(self, root):
        self.root = Path(root)
        self.git("init", "-q")

    def git(self, *arguments):
        return subprocess.run(
            ["git", "-c", "core.autocrlf=false", *arguments],
            cwd=self.root,
            env={**os.environ, **_GIT_ENV},
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def write(self, files):
        for name, content in files.items():
            path = self.root / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(content) if isinstance(content, dict) else content
            path.write_text(text, encoding="utf-8", newline="")

    def commit(self, tag, files):
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", tag)
        self.git("tag", tag)


def areas_file(*areas, scope="app"):
    return {"scope": scope, "areas": [{"name": n, "paths": list(p)} for n, *p in areas]}


class TestTwoCommits(TempDirCase):
    """Only reads one repository, which all the tests share."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.repo = Repo(folder.name)
        cls.repo.commit("v1", _BASE)
        cls.repo.commit("v2", _HEAD)
        cls.diff = diff_repo_refs(cls.repo.root, "v1", "v2")

    def test_everything_that_changed(self):
        self.assertEqual(
            self.diff,
            ArchDiff(
                base_ref="v1",
                head_ref="v2",
                areas_added=("new",),
                areas_removed=("old",),
                areas_changed=(AreaDelta("core", 4, 4, 3, 4),),
                modules_added=("app.new", "app.new.feature"),
                modules_removed=("app.old", "app.old.legacy"),
                area_edges_added=(("core", "api"), ("new", "core")),
                area_edges_removed=(("old", "core"),),
                cycles_added=(("app.api.web", "app.core.logic"),),
                cycles_removed=(("app.core.left", "app.core.right"),),
                unmapped_files=(),
            ),
        )
        self.assertTrue(self.diff.has_new_cycles)

    def test_the_reverse_and_the_same_commit(self):
        reverse = diff_repo_refs(self.repo.root, "v2", "v1")
        for added, removed in (
            ("areas_added", "areas_removed"),
            ("modules_added", "modules_removed"),
            ("area_edges_added", "area_edges_removed"),
            ("cycles_added", "cycles_removed"),
        ):
            self.assertEqual(getattr(reverse, added), getattr(self.diff, removed))
            self.assertEqual(getattr(reverse, removed), getattr(self.diff, added))
        same = diff_repo_refs(self.repo.root, "v2", "v2")
        self.assertFalse(same.has_new_cycles)
        self.assertFalse(any(v for k, v in same.to_dict().items() if not k.endswith("_ref")))
        self.assertIn("No areas or imports between them changed", render_diff_markdown(same))
        self.assertIn("did not change", render_diff_html(same, load_profile()))

    def test_full_repo_scope_has_the_tests(self):
        full = diff_repo_refs(self.repo.root, "v1", "v2", scope="full-repo")
        self.assertIn("tests.test_more", full.modules_added)
        self.assertEqual(full.areas_added, self.diff.areas_added)
        with self.assertRaisesRegex(ValueError, "scope.*'area:core'"):
            diff_repo_refs(self.repo.root, "v1", scope="area:core")

    def test_refs_are_checked_before_git_runs(self):
        with mock.patch.object(diff_module.subprocess, "run") as run:
            for ref in ("-h", "--output=pwned", "", "  ", None):
                with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "base ref"):
                    diff_repo_refs(self.repo.root, ref)
            for ref in ("--remote=x", ""):
                with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "head ref"):
                    diff_repo_refs(self.repo.root, "v1", ref)
        run.assert_not_called()
        self.assertFalse((self.repo.root / "pwned").exists())

    def test_what_git_cannot_read(self):
        with self.assertRaisesRegex(ValueError, "git cannot read 'nope'"):
            diff_repo_refs(self.repo.root, "nope")
        with self.assertRaises(NotADirectoryError):
            diff_repo_refs(self.repo.root / "nope", "v1")
        with (
            mock.patch.dict(os.environ, {"PATH": ""}),
            self.assertRaisesRegex(FileNotFoundError, "git"),
        ):
            diff_repo_refs(self.repo.root, "v1")

    def test_variables_of_a_hook_do_not_lead_elsewhere(self):
        elsewhere = str(self.repo.root / "elsewhere")
        with mock.patch.dict(os.environ, {"GIT_DIR": elsewhere, "GIT_INDEX_FILE": elsewhere}):
            self.assertEqual(diff_repo_refs(self.repo.root, "v1", "v2"), self.diff)

    def test_a_folder_of_the_repository(self):
        found = diff_repo_refs(self.repo.root / "app", "v1", "v2")
        self.assertEqual(found.modules_added, ("new", "new.feature"))

    def test_markdown(self):
        text = render_diff_markdown(self.diff)
        for line in (
            "# Architecture diff: v1 → v2",
            "| Areas | 1 | 1 | 1 |",
            "| Import cycles | 1 | 1 |  |",
            "| core | changed | 4 | 3 → 4 (+1) |",
            "| app.api.web, app.core.logic | introduced |",
            "| app.core.left, app.core.right | resolved |",
            "| app.new.feature | added |",
            "```mermaid",
            "flowchart LR",
            '    a_new["new (added)"]',
            '    a_old["old (removed)"]',
            '    a_core["core"]',
            "    a_new ==>|added| a_core",
            "    a_old -.->|removed| a_core",
            "    class a_new added",
            "    class a_old removed",
            "    linkStyle 0,1 stroke:#1e7d3c,stroke-width:2px",
        ):
            self.assertIn(line, text.splitlines())

    def test_html_follows_every_preset(self):
        for name, profile in BUILTIN_PRESETS.items():
            with self.subTest(profile=name):
                page = render_diff_html(self.diff, profile)
                self.assertEqual(lint_artifact(page, profile), [])
                self.assertNotRegex(page, r"https?://|<script|<link")
                self.assertIn(f"--accent: {profile.light.accent};", page)
                self.assertIn("app.new.feature", page)

    def test_cli_formats(self):
        arguments = (self.repo.root, "v1", "v2")
        self.assertEqual(run_cli("diff", *arguments), (0, render_diff_markdown(self.diff), ""))
        for option in (["--json"], ["--format", "json"]):
            status, output, _ = run_cli("diff", *arguments, *option)
            self.assertEqual((status, json.loads(output)), (0, self.diff.to_dict()))
        status, output, _ = run_cli(
            "diff", *arguments, "--format", "html", "--design", "cool-editorial"
        )
        profile = BUILTIN_PRESETS["cool-editorial"]
        self.assertEqual((status, output), (0, render_diff_html(self.diff, profile)))
        self.assertEqual(run_cli("diff", *arguments, "--json", "--format", "md")[0], 2)

    def test_cli_writes_a_file_that_passes_check_style(self):
        path = self.root / "new" / "diff.html"
        status, output, _ = run_cli(
            "diff", self.repo.root, "v1", "v2", "--format", "html", "--out", path
        )
        self.assertEqual(status, 0)
        self.assertIn("Wrote architecture diff", output)
        self.assertEqual(run_cli("check-style", path)[0], 0)

    def test_cli_fails_on_new_cycles_only_if_asked(self):
        path = self.root / "diff.md"
        status, _, errors = run_cli(
            "diff", self.repo.root, "v1", "v2", "--fail-on-new-cycles", "--out", path
        )
        self.assertEqual(status, 1)
        self.assertIn("1 new import cycle(s)", errors)
        self.assertTrue(path.is_file())  # the report says which
        self.assertEqual(run_cli("diff", self.repo.root, "v1", "v2")[0], 0)
        self.assertEqual(run_cli("diff", self.repo.root, "v2", "v2", "--fail-on-new-cycles")[0], 0)

    def test_cli_errors(self):
        for arguments, message in (
            ((self.repo.root, "--", "--output=x"), "must not start with '-'"),
            ((self.repo.root, "nope"), "cannot read 'nope'"),
            ((self.repo.root / "nope", "v1"), "not a directory"),
            ((self.repo.root, "v1", "--out", ""), "--out must not be empty"),
            ((self.repo.root, "v1", "--format", "html", "--design", "nope"), "nope"),
        ):
            with self.subTest(arguments=arguments):
                status, output, errors = run_cli("diff", *arguments)
                self.assertEqual((status, output), (1, ""))
                self.assertIn(message, errors)

    def test_redirected_output_is_utf_8(self):
        done = subprocess.run(
            [sys.executable, "-B", "-m", "repo_atlas", "diff", self.repo.root, "v1", "v2"],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "ascii"},
            capture_output=True,
            check=True,
        )
        self.assertEqual(done.stdout.decode("utf-8"), render_diff_markdown(self.diff))


class TestOtherRepositories(TempDirCase):
    def setUp(self):
        super().setUp()
        self.repo = Repo(self.root)

    def test_working_tree_is_compared_and_not_changed(self):
        self.repo.commit("v1", _BASE)
        self.repo.write({"app/api/staged.py": "A = 1\n"})
        self.repo.git("add", "app/api/staged.py")
        self.repo.write({"app/extra/tool.py": "B = 1\n", "app/old/legacy.py": None})

        def state():
            return {
                path.relative_to(self.repo.root): path.read_bytes()
                for path in self.repo.root.rglob("*")
                if path.is_file()
            }

        before = state()
        found = diff_repo_refs(self.repo.root, "v1")
        self.assertEqual(state(), before)  # with the index and all else in .git
        self.assertEqual(found.head_ref, "WORKTREE")
        self.assertEqual(found.areas_added, ("extra",))
        self.assertEqual(found.modules_added, ("app.api.staged", "app.extra.tool"))
        self.assertEqual(found.modules_removed, ("app.old.legacy",))

        diff_repo_refs(self.repo.root, "v1", "HEAD")
        self.assertEqual(state(), before)

    def test_git_runs_no_program_that_the_repository_names(self):
        self.repo.commit("v1", {"a.py": "X = 1\n", ".gitattributes": "*.py filter=a=b.c\n"})
        mark = self.root / "ran"
        for key in ("smudge", "process"):
            with self.subTest(key):
                self.repo.git("config", f"filter.a=b.c.{key}", f"echo > '{mark.as_posix()}'; cat")
                self.repo.git("config", "filter.a=b.c.required", "true")
                found = diff_repo_refs(self.repo.root, "v1")
                self.assertFalse(mark.exists())
                self.assertEqual((found.modules_added, found.areas_changed), ((), ()))
                self.repo.git("config", "--remove-section", "filter.a=b.c")

    def test_git_does_not_fetch_what_is_missing(self):
        self.repo.commit("v1", {"a.py": "X = 1\n"})
        blob = self.repo.git("rev-parse", "v1:a.py").strip()
        path = self.root / ".git" / "objects" / blob[:2] / blob[2:]
        path.chmod(0o666)
        path.unlink()
        mark = self.root / "ran"
        for key, value in (
            ("core.repositoryFormatVersion", "1"),
            ("extensions.partialClone", "origin"),
            ("remote.origin.promisor", "true"),
            ("remote.origin.url", f"ext::sh -c echo% >{mark.as_posix()}"),
            ("protocol.ext.allow", "always"),
        ):
            self.repo.git("config", key, value)
        with self.assertRaisesRegex(ValueError, "git cannot read 'v1'"):
            diff_repo_refs(self.repo.root, "v1")
        self.assertFalse(mark.exists())

    def test_files_in_no_declared_area(self):
        areas = areas_file(("Web", "api/"), ("Logic", "core/"), ("Legacy", "old/"))
        self.repo.commit("v1", {**_BASE, ".atlas-areas.json": areas})
        self.repo.commit("v2", _HEAD)
        # The areas file is out of date: nothing is in "old/", and "new/" is in no area.
        found = diff_repo_refs(self.repo.root, "v1", "v2")
        self.assertEqual(found.areas_added, ())
        self.assertEqual(found.areas_removed, ("Legacy",))
        self.assertEqual(found.area_edges_added, (("Logic", "Web"),))
        self.assertEqual(found.unmapped_files, ("app/new/__init__.py", "app/new/feature.py"))
        full = diff_repo_refs(self.repo.root, "v1", "v2", scope="full-repo")
        self.assertIn("tests/test_more.py", full.unmapped_files)
        self.assertIn("app/new/feature.py", render_diff_markdown(found))
        self.assertIn("app/new/feature.py", render_diff_html(found, load_profile()))

    def test_areas_file_without_any_file(self):
        self.repo.commit("v1", {**_BASE, ".atlas-areas.json": areas_file(("Gone", "gone/"))})
        found = diff_repo_refs(self.repo.root, "v1")
        self.assertEqual((found.areas_added, found.areas_removed), ((), ()))
        self.assertIn("app/core/logic.py", found.unmapped_files)
        self.assertNotIn("app/__init__.py", found.unmapped_files)

    def test_areas_that_the_blueprint_does_not_mention(self):
        blueprint = {"nodes": [{"id": "a", "area": "api"}, {"id": "b", "area": "core"}]}
        self.repo.commit("v1", {**_BASE, ".atlas-arch.json": blueprint})
        found = diff_repo_refs(self.repo.root, "v1")
        self.assertEqual(found.unmapped_files, ("app/old/__init__.py", "app/old/legacy.py"))

    def test_invalid_areas_file(self):
        self.repo.commit("v1", _BASE)
        for content, message in (
            ("{", "cannot read"),
            ({"areas": []}, "scope"),
            ({"scope": "app"}, "areas in"),
            ({"scope": "app", "areas": [3]}, "area 1"),
            ({"scope": "app", "areas": [{"name": "A", "paths": [3]}]}, "a path of"),
        ):
            with self.subTest(content=content):
                self.repo.write({".atlas-areas.json": content})
                with self.assertRaisesRegex(ValueError, f"areas of WORKTREE: .*{message}"):
                    diff_repo_refs(self.repo.root, "v1")

    def test_a_commit_without_python_files(self):
        self.repo.commit("v1", {"README.md": "Nothing yet\n"})
        self.repo.commit("v2", _BASE)
        found = diff_repo_refs(self.repo.root, "v1", "v2")
        self.assertEqual(found.areas_added, ("api", "core", "old"))
        self.assertEqual(found.cycles_added, (("app.core.left", "app.core.right"),))


class TestSnapshots(TempDirCase):
    def setUp(self):
        super().setUp()
        self.target = self.root / "target"
        self.target.mkdir()

    def extract(self, *members):
        """Extract an archive of ``(name, content)``, where a link has its target in a list."""
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            for name, content in members:
                member = tarfile.TarInfo(name)
                if isinstance(content, list):
                    member.type, member.linkname = tarfile.SYMTYPE, content[0]
                    tar.addfile(member)
                else:
                    member.size = len(content)
                    tar.addfile(member, io.BytesIO(content))
        data.seek(0)
        with tarfile.open(fileobj=data) as tar:
            diff_module._extract_sources(tar, self.target)
        return {
            path.relative_to(self.target).as_posix(): path.read_bytes()
            for path in self.target.rglob("*")
            if path.is_file()
        }

    def test_paths_that_lead_out(self):
        for name in ("../evil.py", "a/../../evil.py", "/evil.py", "../target-2/evil.txt"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "unsafe path"):
                self.extract((name, b""))
        self.assertEqual(list(self.target.parent.rglob("*.py")), [])

    def test_links_are_never_written(self):
        found = self.extract(
            ("a/real.py", b"X = 1"),
            ("b/link.py", ["../a/real.py"]),
            ("b/out.py", ["../../secret.py"]),
            ("b/absolute.py", ["/etc/passwd"]),
            ("b/loop.py", ["loop.py"]),
            (".atlas-areas.json", ["a/real.py"]),
            ("notes.txt", b"not needed"),
        )
        self.assertEqual(found, {"a/real.py": b"X = 1", "b/link.py": b"X = 1"})
        self.assertFalse((self.target / "b/link.py").is_symlink())


class TestRendering(unittest.TestCase):
    def diff(self, **changes):
        nothing = dict.fromkeys(
            (name for name in ArchDiff.__dataclass_fields__ if not name.endswith("_ref")), ()
        )
        return ArchDiff(**{"base_ref": "a", "head_ref": "b", **nothing, **changes})

    def test_repository_text_is_escaped(self):
        found = self.diff(
            base_ref=HOSTILE,
            head_ref=HOSTILE,
            areas_added=(HOSTILE,),
            areas_changed=(AreaDelta(HOSTILE, 1, 2, 3, 4),),
            modules_removed=(HOSTILE,),
            area_edges_added=((HOSTILE, "x"),),
            cycles_added=((HOSTILE, "x"),),
            unmapped_files=(HOSTILE,),
        )
        text = render_diff_markdown(found)
        self.assertNotIn("<script", text)
        self.assertEqual(len(re.findall("^```", text, re.MULTILINE)), 2)
        self.assertIn(r"\| \`a\`", text)
        page = render_diff_html(found, load_profile())
        self.assertNotIn("<script", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertEqual(lint_artifact(page, load_profile()), [])

    def test_long_tables_are_cut_in_markdown_only(self):
        found = self.diff(modules_added=tuple(f"m{index:03}" for index in range(60)))
        text = render_diff_markdown(found)
        self.assertIn("m049", text)
        self.assertNotIn("m050", text)
        self.assertIn("… and 10 more", text)
        self.assertIn("m059", render_diff_html(found, load_profile()))

    def test_facade(self):
        for name in (
            "ArchDiff",
            "AreaDelta",
            "diff_repo_refs",
            "render_diff_html",
            "render_diff_markdown",
        ):
            module = diff_report if name.startswith("render") else diff_module
            self.assertIs(getattr(calypso, name), getattr(module, name))


if __name__ == "__main__":
    unittest.main()
