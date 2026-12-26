"""The optional diagrams of a blueprint: swimlane, sequence, data model and database schema."""

import copy
import dataclasses

from atlas import datum
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    DB_CONSTRAINTS,
    DB_ON_DELETE,
    DIAGRAM_KEYS,
    ER_FIELD_ROLES,
    SEQUENCE_FRAGMENT_OPERATORS,
    SEQUENCE_MESSAGE_KINDS,
    SWIMLANE_EDGE_KINDS,
    SWIMLANE_ORIENTATIONS,
    DataModelEntity,
    DataModelField,
    DataModelRelation,
    DbColumn,
    DbForeignKey,
    DbTable,
    SequenceActor,
    SequenceFragment,
    SequenceFragmentRegion,
    SequenceMessage,
    SwimlaneEdge,
    SwimlaneLane,
    SwimlaneStep,
    arch_schema,
    data_model_from_blueprint,
    db_schema_from_blueprint,
    load_arch_spec,
    sequence_from_blueprint,
    swimlane_from_blueprint,
)
from atlas.blueprint.validation import _with_new_names
from tests.test_survey_datum import RepoCase

MESSAGE = {"source": "a", "target": "b", "label": "ask"}
DIAGRAMS: dict = {
    "swimlane": {
        "lanes": [{"id": "l", "label": "Shop"}],
        "steps": [
            {"id": "one", "lane": "l", "label": "Order", "area": "core", "focal": True},
            {"id": "two", "lane": "l", "label": "Pack"},
        ],
        "edges": [{"source": "one", "target": "two", "kind": "handoff"}],
    },
    "sequence": {
        "actors": [{"id": "a", "label": "CLI", "area": "core"}, {"id": "b", "label": "Disk"}],
        "messages": [MESSAGE],
        "fragments": [
            {
                "operator": "alt",
                "after_message": 1,
                "regions": [{"guard": "found", "messages": [MESSAGE]}],
            }
        ],
    },
    "data_model": {
        "entities": [
            {
                "id": "order",
                "name": "Order",
                "area": "db",
                "fields": [{"name": "id", "role": "pk", "type_hint": "uuid"}],
            }
        ],
        "relations": [{"source": "order", "target": "order", "label": "follows"}],
    },
    "db_schema": {
        "tables": [
            {
                "id": "orders",
                "name": "orders",
                "schema": "shop",
                "indexes": ["orders_pkey"],
                "hidden_columns": 2,
                "columns": [{"name": "id", "sql_type": "uuid", "constraints": ["PK", "NN"]}],
            }
        ],
        "foreign_keys": [
            {
                "source_table": "orders",
                "source_column": "id",
                "target_table": "orders",
                "target_column": "id",
                "on_delete": "SET NULL",
            }
        ],
    },
}
PARSERS = {
    "swimlane": swimlane_from_blueprint,
    "sequence": sequence_from_blueprint,
    "data_model": data_model_from_blueprint,
    "db_schema": db_schema_from_blueprint,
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
        for key, parse in PARSERS.items():
            diagram = parse(DIAGRAMS[key])
            self.assertEqual((diagram.source, diagram.note), ("blueprint", ""))
            with self.assertRaises(dataclasses.FrozenInstanceError):
                diagram.note = "x"
        swimlane = swimlane_from_blueprint(DIAGRAMS["swimlane"])
        self.assertEqual(swimlane.orientation, "horizontal")
        self.assertEqual(swimlane.edges, (SwimlaneEdge("one", "two", "", "handoff"),))
        sequence = sequence_from_blueprint(DIAGRAMS["sequence"])
        message = SequenceMessage("a", "b", "ask")
        region = SequenceFragmentRegion("found", (message,))
        self.assertEqual(sequence.messages, (message,))
        self.assertEqual(sequence.fragments, (SequenceFragment("alt", (region,), 1),))
        [relation] = data_model_from_blueprint(DIAGRAMS["data_model"]).relations
        self.assertEqual(relation, DataModelRelation("order", "order", "1", "N", "follows"))
        database = db_schema_from_blueprint(DIAGRAMS["db_schema"])
        self.assertEqual(database.tables[0].columns, (DbColumn("id", "uuid", ("PK", "NN")),))
        self.assertEqual(database.foreign_keys[0].on_delete, "SET NULL")

    def test_invalid(self):
        step = DIAGRAMS["swimlane"]["steps"][0]
        region = DIAGRAMS["sequence"]["fragments"][0]["regions"][0]
        entity = DIAGRAMS["data_model"]["entities"][0]
        table = DIAGRAMS["db_schema"]["tables"][0]
        for key, path, value, message in (
            ("swimlane", ["steps"], [], "must not be empty"),
            ("swimlane", ["steps"], [step, step], "repeats the id"),
            ("swimlane", ["steps", 0, "lane"], "no", "unknown lane"),
            ("swimlane", ["steps", 0, "focal"], 1, "true or false"),
            ("swimlane", ["steps", 0, "label"], "a\nb", "cannot be printed"),
            ("swimlane", ["edges", 0, "target"], ["two"], "unknown step"),
            ("swimlane", ["edges", 0, "target"], "one", "to itself"),
            ("swimlane", ["edges", 0, "kind"], "bad", "kind of"),
            ("swimlane", ["orientation"], "diagonal", "orientation of"),
            ("swimlane", ["source"], "automatic", "unknown keys"),
            ("sequence", ["actors"], [], "must not be empty"),
            ("sequence", ["messages", 0, "target"], "c", "unknown actor"),
            ("sequence", ["messages", 0, "kind"], "bad", "kind of"),
            ("sequence", ["fragments", 0, "operator"], "par", "operator of"),
            ("sequence", ["fragments", 0], {"regions": [region]}, "no operator"),
            ("sequence", ["fragments", 0, "regions"], [], "1 or 2 regions"),
            ("sequence", ["fragments", 0, "regions"], [region] * 3, "more than 2"),
            (
                "sequence",
                ["fragments", 0],
                {"operator": "loop", "regions": [region, region]},
                "exactly 1 region",
            ),
            ("sequence", ["fragments", 0, "regions", 0, "messages"], [], "must not be empty"),
            (
                "sequence",
                ["fragments", 0, "regions", 0, "messages"],
                [{**MESSAGE, "source": "c"}],
                "unknown actor",
            ),
            ("sequence", ["fragments", 0, "after_message"], 2, "from 0 to 1"),
            ("sequence", ["fragments", 0, "after_message"], -1, "from 0 to 1"),
            ("sequence", ["fragments", 0, "after_message"], True, "from 0 to 1"),
            ("data_model", ["entities"], [entity, entity], "repeats the id"),
            ("data_model", ["entities", 0, "fields"], entity["fields"] * 2, "repeats the name"),
            ("data_model", ["entities", 0, "fields", 0, "role"], "uk", "role of"),
            ("data_model", ["relations", 0, "target"], "no", "unknown entity"),
            ("data_model", ["relations", 0, "source_cardinality"], "", "non-empty"),
            ("db_schema", ["tables"], [table, table], "repeats the id"),
            ("db_schema", ["tables", 0, "columns"], [], "must not be empty"),
            ("db_schema", ["tables", 0, "columns"], table["columns"] * 2, "repeats the name"),
            ("db_schema", ["tables", 0, "columns", 0, "constraints"], ["X"], "unknown"),
            ("db_schema", ["tables", 0, "columns", 0, "constraints"], ["PK"] * 2, "repeats"),
            ("db_schema", ["tables", 0, "hidden_columns"], -1, "whole number"),
            ("db_schema", ["foreign_keys", 0, "source_table"], "no", "unknown table"),
            ("db_schema", ["foreign_keys", 0, "target_table"], "no", "unknown table"),
            ("db_schema", ["foreign_keys", 0, "source_column"], "no", "unknown column"),
            ("db_schema", ["foreign_keys", 0, "target_column"], "no", "unknown column"),
            ("db_schema", ["foreign_keys", 0, "on_delete"], "DROP", "on_delete of"),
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
                self.write(ARCH_FILENAME, {key: section})
                with self.subTest(key, loaded=section), self.assertRaises(ValueError):
                    load_arch_spec(self.repo)
            with self.subTest(key), self.assertRaisesRegex(ValueError, "unknown keys"):
                parse({key: DIAGRAMS[key]})  # the blueprint instead of its section

    def test_messages_may_all_be_in_fragments(self):
        spec = changed("sequence", ["messages"], [])
        spec["sequence"]["fragments"][0]["after_message"] = 0
        self.assertEqual(sequence_from_blueprint(spec["sequence"]).messages, ())
        del spec["sequence"]["fragments"]
        with self.assertRaisesRegex(ValueError, "no messages"):
            sequence_from_blueprint(spec["sequence"])


class TestSchemaAndExports(RepoCase):
    def test_schema_has_the_fields_and_kinds(self):
        schema = arch_schema()
        self.assertNotIn("required", schema)
        parts = {key: schema["properties"][key]["properties"] for key in DIAGRAM_KEYS}
        fragment = parts["sequence"]["fragments"]["items"]["properties"]
        for items, cls in (
            (parts["swimlane"]["lanes"], SwimlaneLane),
            (parts["swimlane"]["steps"], SwimlaneStep),
            (parts["swimlane"]["edges"], SwimlaneEdge),
            (parts["sequence"]["actors"], SequenceActor),
            (parts["sequence"]["messages"], SequenceMessage),
            (parts["sequence"]["fragments"], SequenceFragment),
            (fragment["regions"], SequenceFragmentRegion),
            (parts["data_model"]["entities"], DataModelEntity),
            (parts["data_model"]["entities"]["items"]["properties"]["fields"], DataModelField),
            (parts["data_model"]["relations"], DataModelRelation),
            (parts["db_schema"]["tables"], DbTable),
            (parts["db_schema"]["tables"]["items"]["properties"]["columns"], DbColumn),
            (parts["db_schema"]["foreign_keys"], DbForeignKey),
        ):
            with self.subTest(cls.__name__):
                self.assertEqual(
                    set(items["items"]["properties"]), {f.name for f in dataclasses.fields(cls)}
                )

        def enum(items, field):
            return items["items"]["properties"][field]["enum"]

        columns = parts["db_schema"]["tables"]["items"]["properties"]["columns"]
        for found, wanted in (
            (parts["swimlane"]["orientation"]["enum"], SWIMLANE_ORIENTATIONS),
            (enum(parts["swimlane"]["edges"], "kind"), SWIMLANE_EDGE_KINDS),
            (enum(parts["sequence"]["messages"], "kind"), SEQUENCE_MESSAGE_KINDS),
            (fragment["operator"]["enum"], SEQUENCE_FRAGMENT_OPERATORS),
            (
                enum(parts["data_model"]["entities"]["items"]["properties"]["fields"], "role"),
                ER_FIELD_ROLES,
            ),
            (columns["items"]["properties"]["constraints"]["items"]["enum"], DB_CONSTRAINTS),
            (enum(parts["db_schema"]["foreign_keys"], "on_delete"), DB_ON_DELETE),
        ):
            self.assertEqual(found, list(wanted))

    def test_datum_exports(self):
        self.assertIs(datum.sequence_from_blueprint, sequence_from_blueprint)
        self.assertIs(datum.DbTable, DbTable)

    def test_load(self):
        for spec in (self.spec, {**self.spec, **DIAGRAMS}, DIAGRAMS):
            self.write(ARCH_FILENAME, spec)
            self.assertEqual(load_arch_spec(self.repo), spec)


class TestValidation(RepoCase):
    def check(self, spec, **options):
        return datum.validate_arch_spec(self.repo, spec, **options)

    def added(self, diagrams):
        """The issues that the diagrams add to those of the blueprint without them."""
        before = self.check(self.spec)
        after = self.check({**self.spec, **diagrams})
        old = {*before.errors, *before.warnings, *before.advice}
        return [i for i in (*after.errors, *after.warnings, *after.advice) if i not in old]

    def test_valid(self):
        self.assertEqual(self.added(DIAGRAMS), [])

    def test_only_optional_diagrams(self):
        result = self.check(DIAGRAMS)
        self.assertEqual(result.errors, ())
        self.assertNotIn("missing-blueprint", [i.rule for i in result.warnings])
        [issue] = self.check({"sequence": {}}).errors
        self.assertEqual(issue.rule, "schema")

    def test_each_invalid_section_is_reported(self):
        issues = self.added({key: [] for key in DIAGRAM_KEYS})
        self.assertEqual(
            [(i.level, i.rule) for i in issues], [("error", "schema")] * len(DIAGRAM_KEYS)
        )

    def test_unknown_area(self):
        for key, path, what in (
            ("swimlane", ["steps", 0, "area"], "swimlane step 'one'"),
            ("sequence", ["actors", 0, "area"], "sequence actor 'a'"),
            ("data_model", ["entities", 0, "area"], "entity 'order'"),
        ):
            with self.subTest(key):
                [issue] = self.added(changed(key, path, "nowhere"))
                self.assertEqual((issue.level, issue.rule), ("error", "unknown-area"))
                self.assertIn(what, issue.message)

    def test_renamed_areas(self):
        spec = _with_new_names(DIAGRAMS, {"core": "Engine", "db": "Storage"})
        self.assertEqual(swimlane_from_blueprint(spec["swimlane"]).steps[0].area, "Engine")
        self.assertEqual(sequence_from_blueprint(spec["sequence"]).actors[0].area, "Engine")
        self.assertEqual(data_model_from_blueprint(spec["data_model"]).entities[0].area, "Storage")
        self.assertEqual(DIAGRAMS["swimlane"]["steps"][0]["area"], "core")

    def sequence(self, actors, messages, headlines, fragments):
        kinds = ["headline"] * headlines + ["sync"] * (messages - headlines - fragments)
        region = {"guard": "g", "messages": [{"source": "0", "target": "0", "label": "in"}]}
        return {
            "sequence": {
                "actors": [{"id": str(n), "label": "A"} for n in range(actors)],
                "messages": [
                    {"source": "0", "target": "0", "label": "m", "kind": kind} for kind in kinds
                ],
                "fragments": [{"operator": "opt", "regions": [region]}] * fragments,
            }
        }

    def test_sequence_budget(self):
        self.assertEqual(self.added(self.sequence(5, 12, 2, 2)), [])
        issues = self.added(self.sequence(6, 13, 3, 3))
        self.assertEqual(
            [(i.level, i.rule) for i in issues],
            [
                ("warning", f"too-many-{what}")
                for what in ("actors", "messages", "headlines", "fragments")
            ],
        )

    def database(self, tables, columns, keys):
        return {
            "db_schema": {
                "tables": [
                    {
                        "id": str(n),
                        "name": "t",
                        "hidden_columns": 20,
                        "columns": [{"name": str(c), "sql_type": "int"} for c in range(columns)],
                    }
                    for n in range(tables)
                ],
                "foreign_keys": [
                    {
                        "source_table": "0",
                        "source_column": "0",
                        "target_table": "0",
                        "target_column": "0",
                    }
                ]
                * keys,
            }
        }

    def test_database_budget(self):
        self.assertEqual(self.added(self.database(5, 8, 6)), [])
        issues = self.added(self.database(6, 9, 7))
        self.assertEqual(
            [i.rule for i in issues],
            ["too-many-tables", *["too-many-columns"] * 6, "too-many-foreign-keys"],
        )
        self.assertEqual({i.level for i in issues}, {"warning"})
