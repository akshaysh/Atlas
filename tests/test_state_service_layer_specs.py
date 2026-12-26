"""The optional state machine, service blueprint and layers of a blueprint."""

import copy
import dataclasses

from atlas import datum
from atlas.blueprint import spec as specs
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    DIAGRAM_KEYS,
    LayerBand,
    LayerStackDiagram,
    ServiceBlueprintCell,
    ServiceBlueprintDiagram,
    ServiceBlueprintStage,
    StateMachineDiagram,
    StateNode,
    StateTransition,
    arch_schema,
    layers_from_blueprint,
    load_arch_spec,
    service_blueprint_from_blueprint,
    state_machine_from_blueprint,
)
from atlas.blueprint.validation import _with_new_names
from tests.test_survey_datum import RepoCase


def cells(stage):
    return [
        {"stage": stage, "layer": layer, "name": "n"}
        for layer in ("customer", "frontstage", "backstage")
    ]


DIAGRAMS: dict = {
    "state_machine": {
        "states": [
            {"id": "new", "label": "New", "kind": "initial", "area": "core"},
            {"id": "done", "label": "Done", "subtitle": "paid", "kind": "terminal"},
        ],
        "transitions": [
            {"source": "new", "target": "new", "guard": "unpaid"},
            {
                "source": "new",
                "target": "done",
                "event": "pay",
                "guard": "valid",
                "action": "ship",
                "focal": True,
            },
        ],
        "initial": "new",
        "terminals": ["done"],
        "direction": "td",
        "global_note": "any state: cancel",
        "note": "n",
    },
    "service_blueprint": {
        "stages": [{"id": "buy", "label": "Buy"}],
        "cells": [
            {"stage": "buy", "layer": "evidence", "name": "Bill", "detail": "PDF", "focal": True},
            *cells("buy"),
        ],
        "note": "n",
    },
    "layers": {
        "layers": [
            {"id": "ui", "tag": "L2", "name": "UI", "sublabel": "web", "focal": True},
            {"id": "db", "tag": "L1", "name": "Data", "area": "db"},
        ],
        "direction": "up",
        "direction_label": "calls",
        "note": "n",
    },
}
PARSERS = {
    "state_machine": state_machine_from_blueprint,
    "service_blueprint": service_blueprint_from_blueprint,
    "layers": layers_from_blueprint,
}


def changed(key, path, value):
    """A copy of the diagrams with ``value`` at ``path`` below ``key``."""
    spec = copy.deepcopy(DIAGRAMS)
    item = spec[key]
    for part in path[:-1]:
        item = item[part]
    item[path[-1]] = value
    return spec


class TestParsers(RepoCase):
    def test_valid(self):
        self.assertEqual(
            state_machine_from_blueprint(DIAGRAMS["state_machine"]),
            StateMachineDiagram(
                (
                    StateNode("new", "New", "", "initial", "core"),
                    StateNode("done", "Done", "paid", "terminal"),
                ),
                (
                    StateTransition("new", "new", "", "unpaid"),
                    StateTransition("new", "done", "pay", "valid", "ship", True),
                ),
                "new",
                ("done",),
                "td",
                "any state: cancel",
                "n",
            ),
        )
        self.assertEqual(
            service_blueprint_from_blueprint(DIAGRAMS["service_blueprint"]),
            ServiceBlueprintDiagram(
                (ServiceBlueprintStage("buy", "Buy"),),
                (
                    ServiceBlueprintCell("buy", "evidence", "Bill", "PDF", True),
                    ServiceBlueprintCell("buy", "customer", "n"),
                    ServiceBlueprintCell("buy", "frontstage", "n"),
                    ServiceBlueprintCell("buy", "backstage", "n"),
                ),
                "n",
            ),
        )
        self.assertEqual(
            layers_from_blueprint(DIAGRAMS["layers"]),
            LayerStackDiagram(
                (
                    LayerBand("ui", "L2", "UI", "web", True),
                    LayerBand("db", "L1", "Data", area="db"),
                ),
                "up",
                "calls",
                "n",
            ),
        )

    def test_frozen_and_defaults(self):
        machine = state_machine_from_blueprint({"states": [{"id": "a", "label": "A"}]})
        self.assertEqual(machine, StateMachineDiagram((StateNode("a", "A"),), ()))
        for key, parse in PARSERS.items():
            diagram = parse(DIAGRAMS[key])
            self.assertEqual(diagram.source, "blueprint")
            with self.assertRaises(dataclasses.FrozenInstanceError):
                diagram.note = "x"

    def test_invalid(self):
        state = DIAGRAMS["state_machine"]["states"][0]
        stage = DIAGRAMS["service_blueprint"]["stages"][0]
        layer = DIAGRAMS["layers"]["layers"][0]
        other_focal = {**layer, "id": "x"}
        for key, path, value, message in (
            ("state_machine", ["states"], [], "must not be empty"),
            ("state_machine", ["states"], [state, state], "repeats the id"),
            ("state_machine", ["states", 0, "kind"], "bad", "kind of"),
            ("state_machine", ["states", 0, "label"], "a\nb", "cannot be printed"),
            ("state_machine", ["states", 0, "color"], "red", "unknown keys"),
            ("state_machine", ["transitions", 0, "source"], "no", "unknown state"),
            ("state_machine", ["transitions", 0, "target"], ["new"], "unknown state"),
            ("state_machine", ["transitions", 0, "focal"], 1, "true or false"),
            ("state_machine", ["initial"], "no", "initial of .* unknown state"),
            ("state_machine", ["initial"], None, "non-empty string"),
            ("state_machine", ["terminals"], ["no"], "terminals of .* unknown state"),
            ("state_machine", ["terminals"], "done", "must be a list"),
            ("state_machine", ["terminals"], ["done", "done"], "repeats a state"),
            ("state_machine", ["direction"], "up", "direction of"),
            ("state_machine", ["source"], "automatic", "unknown keys"),
            ("service_blueprint", ["stages"], [], "must not be empty"),
            ("service_blueprint", ["stages"], [stage, stage], "repeats the id"),
            ("service_blueprint", ["cells", 0, "stage"], "no", "unknown stage"),
            ("service_blueprint", ["cells", 0, "layer"], "middle", "unknown layer"),
            ("service_blueprint", ["cells", 0], {"stage": "buy", "name": "n"}, "unknown layer"),
            ("service_blueprint", ["cells", 0, "layer"], "customer", "repeats the layer"),
            ("service_blueprint", ["cells", 1, "focal"], True, "2 focal cells"),
            ("service_blueprint", ["cells"], [], "customer, frontstage, backstage"),
            ("service_blueprint", ["cells"], cells("buy")[1:], "required layers: customer$"),
            ("service_blueprint", ["cells"], cells("buy")[::2], "required layers: frontstage$"),
            ("service_blueprint", ["cells"], cells("buy")[:2], "required layers: backstage$"),
            ("service_blueprint", ["stages"], [stage, {"id": "b", "label": "B"}], "stage 'b'"),
            ("service_blueprint", ["layers"], [], "unknown keys"),
            ("layers", ["layers"], [layer], "at least 2 layers"),
            ("layers", ["layers"], [layer, layer], "repeats the id"),
            ("layers", ["layers"], [layer, other_focal], "2 focal layers"),
            ("layers", ["layers", 0, "tag"], "", "non-empty"),
            ("layers", ["direction"], "left", "direction of"),
            ("layers", ["bands"], [], "unknown keys"),
        ):
            with self.subTest(key, path=path, value=value):
                spec = changed(key, path, value)
                with self.assertRaisesRegex(ValueError, message):
                    PARSERS[key](spec[key])
                self.write(ARCH_FILENAME, spec)
                with self.assertRaisesRegex(ValueError, message):
                    load_arch_spec(self.repo)

    def test_section_is_an_object(self):
        for key, parse in PARSERS.items():
            for section in (None, [], {}):
                with self.subTest(key, section=section), self.assertRaises(ValueError):
                    parse(section)


class TestSchemaAndExports(RepoCase):
    def test_schema_has_the_fields_and_kinds(self):
        schema = arch_schema()
        self.assertTrue(set(DIAGRAMS) <= set(DIAGRAM_KEYS))
        parts = {key: schema["properties"][key]["properties"] for key in DIAGRAMS}
        for key, cls in (
            ("state_machine", StateMachineDiagram),
            ("service_blueprint", ServiceBlueprintDiagram),
            ("layers", LayerStackDiagram),
        ):
            self.assertFalse(schema["properties"][key]["additionalProperties"])
            self.assertEqual({*parts[key], "source"}, {f.name for f in dataclasses.fields(cls)})
        machine, service, stack = parts.values()
        for items, cls in (
            (machine["states"], StateNode),
            (machine["transitions"], StateTransition),
            (service["stages"], ServiceBlueprintStage),
            (service["cells"], ServiceBlueprintCell),
            (stack["layers"], LayerBand),
        ):
            with self.subTest(cls.__name__):
                fields = dataclasses.fields(cls)
                self.assertEqual(set(items["items"]["properties"]), {f.name for f in fields})
                self.assertEqual(
                    items["items"]["required"],
                    [f.name for f in fields if f.default is dataclasses.MISSING],
                )
        for found, wanted in (
            (machine["states"]["items"]["properties"]["kind"], specs.STATE_KINDS),
            (machine["direction"], specs.STATE_DIRECTIONS),
            (service["cells"]["items"]["properties"]["layer"], specs.SERVICE_BLUEPRINT_LAYERS),
            (stack["direction"], specs.LAYER_DIRECTIONS),
        ):
            self.assertEqual(found["enum"], list(wanted))
        self.assertEqual(stack["layers"]["minItems"], 2)

    def test_datum_exports(self):
        for name in (
            *("LayerBand", "LayerStackDiagram", "ServiceBlueprintCell", "ServiceBlueprintDiagram"),
            *("ServiceBlueprintStage", "StateMachineDiagram", "StateNode", "StateTransition"),
            *(parse.__name__ for parse in PARSERS.values()),
        ):
            self.assertIs(getattr(datum, name), getattr(specs, name))
            self.assertNotIn(name, datum.__all__)

    def test_load(self):
        for spec in (self.spec, {**self.spec, **DIAGRAMS}, DIAGRAMS):
            self.write(ARCH_FILENAME, spec)
            self.assertEqual(load_arch_spec(self.repo), spec)


class TestValidation(RepoCase):
    def check(self, spec, **options):
        return datum.validate_arch_spec(self.repo, spec, **options)

    def added(self, diagrams):
        """The level and rule of each issue that the diagrams add to the blueprint's own."""
        before = self.check(self.spec)
        after = self.check({**self.spec, **diagrams})
        old = {*before.errors, *before.warnings, *before.advice}
        return [
            (i.level, i.rule)
            for i in (*after.errors, *after.warnings, *after.advice)
            if i not in old
        ]

    def test_valid(self):
        self.assertEqual(self.added(DIAGRAMS), [])
        for key in DIAGRAMS:
            self.assertEqual(self.check({key: DIAGRAMS[key]}).errors, ())

    def test_each_invalid_section_is_reported(self):
        issues = self.added({key: [] for key in DIAGRAMS})
        self.assertEqual(issues, [("error", "schema")] * 3)

    def test_unknown_area(self):
        for key, items in (("state_machine", "states"), ("layers", "layers")):
            issues = self.added(changed(key, [items, 0, "area"], "nowhere"))
            self.assertEqual(issues, [("error", "unknown-area")])

    def test_renamed_areas(self):
        spec = _with_new_names(DIAGRAMS, {"core": "Engine", "db": "Storage"})
        machine = state_machine_from_blueprint(spec["state_machine"])
        self.assertEqual(machine.states[0].area, "Engine")
        self.assertEqual(layers_from_blueprint(spec["layers"]).layers[1].area, "Storage")

    def test_state_machine_budget(self):
        step = {"source": "new", "target": "done", "event": "e"}
        self.assertEqual(self.added(changed("state_machine", ["transitions"], [step] * 4)), [])
        self.assertEqual(
            self.added(changed("state_machine", ["transitions"], [step] * 5)),
            [("warning", "too-many-transitions")],
        )

    def test_unlabeled_transition(self):
        step = {"source": "new", "target": "done"}
        self.assertEqual(
            self.added(changed("state_machine", ["transitions"], [step])),
            [("warning", "unlabeled-transition")],
        )
        for key in ("event", "guard", "action"):
            spec = changed("state_machine", ["transitions"], [{**step, key: "x"}])
            self.assertEqual(self.added(spec), [])

    def test_service_blueprint_and_layers_budget(self):
        def service(count):
            names = [str(n) for n in range(count)]
            return {
                "service_blueprint": {
                    "stages": [{"id": name, "label": "S"} for name in names],
                    "cells": [cell for name in names for cell in cells(name)],
                }
            }

        def stack(count):
            return {
                "layers": {
                    "layers": [{"id": str(n), "tag": "L", "name": "N"} for n in range(count)]
                }
            }

        self.assertEqual(self.added({**service(6), **stack(7)}), [])
        self.assertEqual(self.added(service(7)), [("warning", "too-many-stages")])
        self.assertEqual(self.added(stack(8)), [("warning", "too-many-layers")])
