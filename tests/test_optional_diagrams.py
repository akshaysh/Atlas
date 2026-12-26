"""The optional diagrams of a blueprint in the report, the figures, the agent and the README."""

import json
import re
from unittest import mock
from xml.etree import ElementTree

from atlas.blueprint.spec import DIAGRAM_KEYS, UNDRAWN_DIAGRAM_KEYS
from atlas.cartographer import AgentConfig, LocalDirPublisher, run_atlas_agent
from atlas.cartographer.backend import blueprint_prompt
from atlas.cartographer.runner import _FIGURES
from atlas.output import export
from atlas.output.design import BUILTIN_PRESETS, load_profile
from atlas.output.export import export_figures, export_static_artifacts, older_charts
from atlas.output.html_report import render_html
from atlas.output.layout_check import check_layout
from atlas.output.style_lint import lint_artifact
from atlas.project.brief import AtlasBrief
from atlas.project.content import load_content
from tests.helpers import ROOT
from tests.test_cartographer_runner import SPEC, ScriptedBackend
from tests.test_data_model_db_schema_views import MODEL, SCHEMA
from tests.test_export import BROWSER, PNG_NAMES, SVG_NAMES, FakeBrowser, RepoCase
from tests.test_state_service_layer_views import SERVICE, STACK, STATE
from tests.test_swimlane_sequence_views import EVIL, SEQUENCE, SWIMLANE

KEYS = (*DIAGRAM_KEYS, *UNDRAWN_DIAGRAM_KEYS)
# The area of one item is "core", which the repository has, and that of another is unknown.
OPTIONAL = {
    "swimlane": {
        **SWIMLANE,
        "steps": [
            {**SWIMLANE["steps"][0], "area": "nowhere"},
            {**SWIMLANE["steps"][1], "area": "core"},
            *SWIMLANE["steps"][2:],
        ],
    },
    "sequence": {**SEQUENCE, "note": "Refunds are left out."},
    "data_model": {
        **MODEL,
        "entities": [{**MODEL["entities"][0], "area": "core"}, *MODEL["entities"][1:]],
    },
    "db_schema": SCHEMA,
    "state_machine": {  # of which the first state has the area "core" already
        **STATE,
        "states": [
            STATE["states"][0],
            {**STATE["states"][1], "area": "nowhere"},
            *STATE["states"][2:],
        ],
    },
    "service_blueprint": SERVICE,
    "layers": {
        **STACK,
        "layers": [
            {**STACK["layers"][0], "area": "core"},
            STACK["layers"][1],
            {**STACK["layers"][2], "area": "nowhere"},
        ],
    },
}
TABS = {
    "swimlane": "Swimlane",
    "sequence": "Sequence",
    "data-model": "Data Model",
    "db-schema": "DB Schema",
    "state-machine": "State Machine",
    "service-blueprint": "Service Blueprint",
    "layers": "Layers",
}
NAMES = tuple(TABS)
LINKED = ("swimlane", "sequence", "data-model", "state-machine", "layers")
# What a figure says about its parts. Nothing else in it is for the script of the report.
MARKS = {
    "service-blueprint": {"data-stage", "data-layer", "data-name", "data-role", "data-focal"},
    "layers": {"data-direction"},
}


def panels_of(page):
    """The markup of each panel, by its key."""
    parts = re.split(r'<section role="tabpanel" id="panel-([a-z-]+)"', page)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


class OptionalCase(RepoCase):
    def content(self, spec, **brief):
        return load_content(self.repo, brief=AtlasBrief(**brief), arch_spec=spec)

    def report(self, spec, profile=None, **brief):
        content = self.content(spec, **brief)
        return render_html(
            content.graph,
            profile=profile,
            system_map=content.system_map,
            brief=content.brief,
            views=content.views,
            arch_spec=content.arch_spec,
        )


class ReportTests(OptionalCase):
    def test_tabs_after_the_flow(self):
        page = self.report({**SPEC, **OPTIONAL})
        tabs = re.findall(r'role="tab" id="tab-([a-z-]+)"[^>]*>([^<]*)<', page)
        self.assertEqual(tabs[:2], [("arch", "Architecture"), ("route", "Flow")])
        self.assertEqual(tabs[2:9], list(TABS.items()))
        self.assertEqual([key for key, _ in tabs[9:]], ["map", "areas", "health", "index"])
        panels = panels_of(page)
        for name in NAMES:
            with self.subTest(name):
                self.assertIn('<div class="stage"><svg class="dots"', panels[name])
                self.assertIn(f'id="dots-{name}"', panels[name])
                self.assertIn("left out.</p>", panels[name])  # the note of the diagram
                self.assertIn('<p class="origin">Author not stated', panels[name])
        ids = re.findall(r'<[^>]* id="([^"]*)"', page)
        self.assertEqual(len(ids), len(set(ids)))

    def test_checks(self):
        for profile in BUILTIN_PRESETS.values():
            page = self.report({**SPEC, **OPTIONAL}, profile)
            self.assertEqual(lint_artifact(page, profile), [])
        layout = check_layout(page)
        self.assertEqual(layout.issues, ())
        self.assertEqual(layout.diagrams_checked, 3 + len(NAMES))

    def test_only_what_is_there(self):
        before = self.report(SPEC)
        self.assertFalse(set(NAMES) & set(panels_of(before)))
        for key in KEYS:
            name = key.replace("_", "-")
            page = self.report({**SPEC, key: OPTIONAL[key]})
            with self.subTest(key):
                panels = panels_of(page)
                self.assertEqual(set(panels) & set(NAMES), {name})
                # All others stay as they are.
                self.assertEqual({**panels_of(before), name: panels[name]}, panels)
        self.assertFalse(set(NAMES) & set(panels_of(self.report(None))))

    def test_links(self):
        spec = {**SPEC, **OPTIONAL}
        panels = panels_of(self.report(spec))
        for name in LINKED:
            self.assertEqual(re.findall(r'data-area="([^"]*)"', panels[name]), ["core"])
        for name in set(NAMES) - set(LINKED):
            self.assertNotIn("data-area", panels[name])
        panels = panels_of(self.report(spec, audience="executive"))
        for name in NAMES:
            self.assertNotIn("data-area", panels[name])

    def test_shared_rules_do_not_follow_those_of_a_panel(self):
        # They are as specific, so that the last one in the page would win.
        styles = "".join(re.findall(r"<style>(.*?)</style>", self.report(OPTIONAL), re.DOTALL))
        self.assertIn(".canvas-card .e-pk {", styles)
        self.assertLess(
            styles.rindex(".canvas-card .d-mono {"), styles.index(".canvas-card .d-eyebrow {")
        )

    def test_invalid(self):
        for key in KEYS:
            content = self.content(None)
            with self.subTest(key), self.assertRaisesRegex(ValueError, key):
                render_html(content.graph, arch_spec={key: {}})

    def test_escapes(self):
        spec = {key: {**section, "note": EVIL} for key, section in OPTIONAL.items()}
        self.assertNotIn(EVIL, self.report(spec))


class FigureTests(OptionalCase):
    def export(self, spec, target="design-doc", **options):
        content = self.content(spec, target=target)
        return export_static_artifacts(
            content.graph,
            content.system_map,
            profile=load_profile(),
            brief=content.brief,
            arch_spec=content.arch_spec,
            **options,
        )

    def test_svg(self):
        for target, width in (("design-doc", "1200"), ("slides", "1600")):
            files = self.export({**SPEC, **OPTIONAL}, target)
            self.assertEqual(set(files), SVG_NAMES | {f"{name}.svg" for name in NAMES})
            for name in NAMES:
                with self.subTest(target=target, name=name):
                    svg = files[f"{name}.svg"].decode("utf-8")
                    self.assertEqual(ElementTree.fromstring(svg).get("width"), width)
                    self.assertEqual(lint_artifact(svg, load_profile()), [])
                    self.assertTrue(check_layout(svg).valid)
                    for text in ("Legend", "left out.", "Author not stated"):
                        self.assertIn(text, svg)
                    self.assertEqual(
                        set(re.findall(r"\bdata-[a-z]+(?==)", svg)), MARKS.get(name, set())
                    )

    def test_legend(self):
        files = self.export(OPTIONAL)
        for name, text in (
            ("swimlane", "Focal step"),
            ("sequence", "Focal actor"),
            ("data-model", "Relationship"),
            ("db-schema", "Primary key"),
            ("state-machine", "Focal transition"),
            ("service-blueprint", "Visibility line"),
            ("layers", "Focal layer"),
        ):
            self.assertIn(f">{text}</text>", files[f"{name}.svg"].decode("utf-8"))

    def test_only_what_is_there(self):
        before = self.export(SPEC)
        self.assertEqual(set(before), SVG_NAMES)
        self.assertEqual(set(self.export(None)), SVG_NAMES)
        for key in KEYS:
            files = self.export({**SPEC, key: OPTIONAL[key]})
            name = f"{key.replace('_', '-')}.svg"
            self.assertEqual(files, {**before, name: files[name]})

    def test_images(self):
        content = self.content({**SPEC, **OPTIONAL})
        with (
            FakeBrowser().installed(),
            mock.patch.object(export, "find_headless_browser", return_value=BROWSER),
        ):
            files, notice = export_figures(content, load_profile())
        self.assertIsNone(notice)
        added = {f"{name}.{extension}" for name in NAMES for extension in ("svg", "png")}
        self.assertEqual(set(files), SVG_NAMES | PNG_NAMES | added)

    def test_older_figures_are_named(self):
        self.out.mkdir()
        for name in (
            "sequence.svg",
            "db-schema.png",
            "layers.svg",
            "swimlane.svg",
            "sequence-notes.svg",
        ):
            (self.out / name).write_bytes(b"x")
        notice = older_charts(self.out, ["flowchart.svg", "swimlane.svg"])
        self.assertTrue(notice.endswith(": db-schema.png, layers.svg, sequence.svg"), notice)


class AgentTests(OptionalCase):
    def test_figures(self):
        for name in NAMES:
            self.assertIn(f"{name}.svg", _FIGURES)
            self.assertIn(f"{name}.png", _FIGURES)

    def test_publishes_them(self):
        sequence = {**SEQUENCE, "fragments": SEQUENCE["fragments"][:2]}  # as many as advised
        with mock.patch.object(export, "find_headless_browser", return_value=None):
            run_atlas_agent(
                self.repo,
                brief=AtlasBrief(target="design-doc"),
                config=AgentConfig(),
                backend=ScriptedBackend({**SPEC, "sequence": sequence}),
                publisher=LocalDirPublisher(self.out),
            )
        written = {path.name for path in self.out.iterdir()}
        self.assertEqual(written & set(_FIGURES), SVG_NAMES | {"sequence.svg"})
        self.assertIn('id="tab-sequence"', (self.out / "report.html").read_text(encoding="utf-8"))
        blueprint = json.loads((self.out / "atlas-arch.json").read_text(encoding="utf-8"))
        self.assertEqual(blueprint["sequence"], sequence)

    def test_prompt(self):
        prompt = blueprint_prompt({}, AtlasBrief(), 5, None, None, None)
        for key in KEYS:
            self.assertIn(f'- "{key}": ', prompt)
        self.assertIn('Include one if "user_feedback" asks for it', prompt)


class ReadmeTests(OptionalCase):
    def test_readme(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for key, (name, heading) in zip(KEYS, TABS.items(), strict=True):
            self.assertRegex(readme, rf"\| {heading} \| `{key}` \|.*`{name}\.svg` \|")
        [example] = re.findall(r"```json\n(.*?)```", readme, re.DOTALL)
        self.assertIn(
            "sequence.svg",
            export_figures(self.content(json.loads(example)), load_profile(), png=False)[0],
        )
