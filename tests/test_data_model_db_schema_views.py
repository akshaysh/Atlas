"""The panels of the data model and of the database schema of a blueprint."""

import random
import unittest
from itertools import combinations, pairwise, product
from xml.etree import ElementTree

from atlas import folio
from atlas.output.data_model_view import build_data_model_diagram, render_data_model_panel
from atlas.output.db_schema_view import build_db_schema_diagram, render_db_schema_panel
from atlas.output.design import BUILTIN_PRESETS
from atlas.output.drawing import read_diagrams
from atlas.output.export import resolve_svg_standalone
from atlas.output.layout_check import check_layout
from atlas.output.style_lint import lint_artifact
from tests.test_swimlane_sequence_views import EVIL, corners, drawing, of_class
from tests.test_swimlane_sequence_views import PanelCase as BasePanelCase


def entity(name, *fields, **more):
    keys = ("name", "role", "type_hint")
    fields = [dict(zip(keys, item, strict=False)) for item in fields]
    return {"id": name.lower(), "name": name, "fields": fields, **more}


def relation(source, target, ends=("1", "N"), label=""):
    keys = ("source", "target", "source_cardinality", "target_cardinality", "label")
    return dict(zip(keys, (source, target, *ends, label), strict=True))


def table(name, *columns, **more):
    """Each column is its name, its type and its constraints in one text."""
    columns = [
        {"name": column, "sql_type": kind, "constraints": constraints}
        for column, kind, *constraints in map(str.split, columns)
    ]
    return {"id": name, "name": name, "columns": columns, **more}


def foreign_key(source, target, on_delete=""):
    keys = ("source_table", "source_column", "target_table", "target_column", "on_delete")
    return dict(zip(keys, (*source.split("."), *target.split("."), on_delete), strict=True))


ID = ("id", "pk", "uuid")
KEY = "id uuid PK NN"
MODEL = {
    "entities": [
        entity("Customer", ID, ("email", "attribute", "text")),
        entity("Order", ID, ("customer_id", "fk", "uuid"), ("status",), focal=True, area="shop"),
        entity("Item", ID, ("order_id", "fk", "uuid"), ("quantity",)),
        entity("Payment", ID, ("order_id", "fk")),
        entity("Category", ID, ("parent_id", "fk")),
    ],
    "relations": [
        relation("customer", "order", label="places"),
        relation("order", "item", ("1", "1..*"), "contains"),
        relation("order", "payment", ("1", "0..1")),
        relation("category", "category", ("0..1", "N"), "parent of"),
        relation("customer", "payment"),
    ],
    "note": "The audit log is left out.",
}
SCHEMA = {
    "tables": [
        table("users", KEY, "email varchar(255) UQ NN", schema="public"),
        {
            **table("orders", KEY, "user_id uuid FK NN", "status text", hidden_columns=4),
            "indexes": ["orders_user_idx (user_id)"],
        },
        table("items", KEY, "order_id uuid FK", "quantity integer"),
        table("invoices", KEY, "order_id uuid FK", schema="billing"),
        table("payments", KEY, "invoice_id uuid FK", schema="billing"),
    ],
    "foreign_keys": [
        foreign_key("orders.user_id", "users.id", "RESTRICT"),
        foreign_key("items.order_id", "orders.id", "CASCADE"),
        foreign_key("invoices.order_id", "orders.id"),
        foreign_key("payments.invoice_id", "invoices.id", "SET NULL"),
    ],
    "note": "Migrations are left out.",
}


def model(**changes):
    spec = {"data_model": {**MODEL, **changes}}
    return render_data_model_panel(build_data_model_diagram(spec))


def schema(**changes):
    spec = {"db_schema": {**SCHEMA, **changes}}
    return render_db_schema_panel(build_db_schema_diagram(spec))


def frame_of(rect):
    """The left, the top, the right and the bottom of a rectangle."""
    x, y, width, height = (float(rect.get(key)) for key in ("x", "y", "width", "height"))
    return x, y, x + width, y + height


def title(group):
    return next(child.text for child in group if child.tag == "title")


def texts_of(items):
    return [item.text for item in items]


def boxes_of(root):
    """The outline of each card, by its title."""
    return {
        title(group): frame_of(of_class(group, "d-box")[0])
        for group in root.iter("g")
        if group.get("class") in ("d-plain", "d-focal") and of_class(group, "d-box")
    }


def meeting_lines(panel):
    """The pairs of lines that lie on each other for a part of their way."""
    [diagram] = read_diagrams(panel, "<memory>")
    parts = [
        (number, *sorted(ends))
        for number, line in enumerate(diagram.lines)
        for ends in pairwise(line.points)
    ]
    return [
        (first, second)
        for (first, a, b), (second, c, d) in combinations(parts, 2)
        for axis, along in ((0, 1), (1, 0))
        if first != second
        and a[axis] == b[axis] == c[axis] == d[axis]
        and min(b[along], d[along]) > max(a[along], c[along])
    ]


def centers_of(root):
    """The center of the row of each column, by table and column."""
    return {
        f"{title(group).rpartition('.')[2]}.{text.text}": float(text.get("y")) - 4
        for group in of_class(root, "d-plain")
        for text in of_class(group, "t-column")
    }


def ends_of(root):
    """The first and the last y of each line, with the tip of its arrowhead."""
    return [
        (corners(line)[0][1], corners(head)[0][1])
        for line, head in zip(of_class(root, "d-line"), of_class(root, "d-head"), strict=True)
    ]


class PanelCase(BasePanelCase):
    def check_panel(self, panel, *, strict=True):
        parsed = super().check_panel(panel, strict=strict)
        for line in of_class(drawing(panel), "d-line"):
            for (x, y), (to_x, to_y) in pairwise(corners(line)):
                self.assertTrue(x == to_x or y == to_y)
        return parsed

    def check_rules(self, panel):
        """That nothing is wrong but what comes with a large diagram."""
        rules = {issue.rule for issue in check_layout(panel).issues}
        self.assertLessEqual(rules, {"small-text", "many-crossings"})


class BuildTests(unittest.TestCase):
    def test_optional(self):
        for key, build in (
            ("data_model", build_data_model_diagram),
            ("db_schema", build_db_schema_diagram),
        ):
            self.assertIsNone(build(None))
            self.assertIsNone(build({"nodes": []}))
            with self.assertRaises(ValueError):
                build({key: None})

    def test_in_folio(self):
        for function in (
            build_data_model_diagram,
            render_data_model_panel,
            build_db_schema_diagram,
            render_db_schema_panel,
        ):
            self.assertIs(getattr(folio, function.__name__), function)

    def test_standalone(self):
        panels, profiles = (model(), schema()), BUILTIN_PRESETS.values()
        for panel, profile, theme in product(panels, profiles, ("light", "dark")):
            with self.subTest(profile.name, theme=theme):
                svg = resolve_svg_standalone(panel, profile, theme=theme)
                ElementTree.fromstring(svg)
                self.assertNotIn("var(", svg)
                self.assertEqual(lint_artifact(svg, profile), [])
                self.assertTrue(check_layout(svg).valid)

    def test_in_report(self):
        for diagram, render, links in (
            (build_data_model_diagram({"data_model": MODEL}), render_data_model_panel, 5),
            (build_db_schema_diagram({"db_schema": SCHEMA}), render_db_schema_panel, 4),
        ):
            self.assertNotIn("data-node", render(diagram))
            root = drawing(render(diagram, in_report=True))
            nodes = {item.get("data-node") for item in root.iter() if item.get("data-node")}
            self.assertEqual(len(nodes), 5)
            lines = [item for item in root.iter() if item.get("data-from")]
            self.assertEqual(sum(bool(of_class(item, "d-line")) for item in lines), links)
            for item in lines:
                self.assertLessEqual({item.get("data-from"), item.get("data-to")}, nodes)


class DataModelTests(PanelCase):
    def test_panel(self):
        panel = model()
        parsed = self.check_panel(panel)
        for text in ("# id", "→ customer_id", "status", "uuid", "The audit log is left out."):
            self.assertIn(text, parsed.text)
        self.assertEqual([a["data-area"] for a in parsed.having("data-area")], ["shop"])
        root = drawing(panel)
        self.assertEqual([title(group) for group in of_class(root, "d-focal")], ["Order"])
        self.assertEqual(texts_of(of_class(root, "d-eyebrow")), ["ENTITY"] * 5)
        self.assertEqual(len(of_class(root, "d-pill")), 3)
        self.assertEqual(of_class(root, "d-head"), [])

    def test_height_follows_the_fields(self):
        fields = [(f"f{n}",) for n in range(9)]
        root = drawing(model(entities=[entity("A"), entity("B", *fields)], relations=[]))
        (_, top, _, bottom), (_, to_top, _, to_bottom) = boxes_of(root).values()
        self.assertEqual(bottom - top, 48)
        self.assertGreater(to_bottom - to_top, 48 + 9 * 20)

    def test_cardinality_is_at_both_ends(self):
        root = drawing(model())
        relations = of_class(root, "e-relation")
        boxes = boxes_of(root)
        for item, group in zip(MODEL["relations"], relations, strict=True):
            texts = of_class(group, "e-cardinality")
            [line] = of_class(group, "d-line")
            points = corners(line)[:: len(corners(line)) - 1]
            for key, text, (x, y) in zip(("source", "target"), texts, points, strict=True):
                self.assertEqual(text.text, item[f"{key}_cardinality"])
                left, top, right, bottom = boxes[item[key].title()]
                self.assertIn(x, (left, right))
                self.assertTrue(top < y < bottom)
                self.assertLess(abs(float(text.get("x")) - x), 32)
                self.assertEqual(float(text.get("y")), y - 5)

    def test_neighbors_have_a_straight_line(self):
        entities = [entity("A", ID), entity("B", ID, ("x",), ("y",))]
        root = drawing(model(entities=entities, relations=[relation("a", "b", label="has")]))
        [line] = of_class(root, "d-line")
        self.assertEqual(len({y for _, y in corners(line)}), 1)
        xs = [x for x, _ in corners(line)]
        [pill] = of_class(root, "d-pill")
        left, _, right, _ = frame_of(pill)
        self.assertAlmostEqual((left + right) / 2, (xs[0] + xs[-1]) / 2, delta=1)

    def test_escapes(self):
        panel = model(
            entities=[
                {**entity(EVIL, (EVIL, role, EVIL), area=EVIL), "id": role} for role in ("pk", "fk")
            ],
            relations=[relation("pk", "fk", ("<b>", "&"), EVIL)],
            note=EVIL,
        )
        parsed = self.check_panel(panel, strict=False)
        self.assertIn(EVIL, parsed.text)
        self.assertIn("<b>", parsed.text)
        self.assertEqual({a["data-area"] for a in parsed.having("data-area")}, {EVIL})

    def test_any_model(self):
        """No line passes through an entity and no label covers another."""
        numbers = random.Random(7)
        count, pick = numbers.randint, numbers.choice
        for case in range(60):
            names = [f"e{n}" for n in range(count(1, 12))]
            entities = [entity(name, *((f"f{n}",) for n in range(count(0, 9)))) for name in names]
            cardinalities = ("1", "N", "0..1", "1..*", "exactly four")
            relations = [
                relation(
                    pick(names),
                    pick(names),
                    numbers.choices(cardinalities, k=2),
                    "x" * count(0, 24),
                )
                for _ in range(count(0, 2 * len(names)))
            ]
            with self.subTest(case=case):
                self.check_rules(model(entities=entities, relations=relations))


class DbSchemaTests(PanelCase):
    def test_panel(self):
        panel = schema()
        parsed = self.check_panel(panel)
        for text in (
            "public.users",
            "billing.invoices",
            "varchar(255)",
            "+ 4 more columns",
            "INDEXES",
            "orders_user_idx (user_id)",
            "ON DELETE RESTRICT",
            "ON DELETE SET NULL",
            "Migrations are left out.",
        ):
            self.assertIn(text, parsed.text)
        root = drawing(panel)
        tags = of_class(root, "t-tag-badge")
        self.assertEqual([tag.get("rx") for tag in tags], ["2"] * 5)
        chips = of_class(root, "t-chip-badge")
        self.assertEqual({chip.get("rx") for chip in chips}, {"2"})
        self.assertEqual(len(chips), 5 * 2 + 2 + 2 + 3)
        self.assertEqual(len(of_class(root, "t-rule")), 1)
        self.assertEqual(len(of_class(root, "d-pill")), 3)

    def test_optional_parts(self):
        root = drawing(schema(tables=[table("t", KEY)], foreign_keys=[]))
        for name in ("t-more", "t-rule", "t-index", "t-schema", "d-pill", "d-focal", "t-cascade"):
            self.assertEqual(of_class(root, name), [], name)

    def test_rows(self):
        columns = [f"c{n} int" for n in range(6)]
        root = drawing(schema(tables=[table("t", *columns, hidden_columns=1)], foreign_keys=[]))
        ys = [float(text.get("y")) for text in of_class(root, "t-column")]
        self.assertEqual({b - a for a, b in pairwise(ys)}, {24})
        rows = [frame_of(row) for row in of_class(root, "t-row-bg")]
        self.assertEqual({bottom - top for _, top, _, bottom in rows}, {24})
        self.assertEqual([row[1] for row in rows], [y - 16 for y in ys[1::2]])
        [more] = of_class(root, "t-more")
        self.assertEqual(more.text, "+ 1 more column")
        self.assertEqual(float(more.get("y")), ys[-1] + 24)
        [(left, _, right, bottom)] = boxes_of(root).values()
        self.assertEqual(bottom, ys[-1] + 24 + 8)
        for name, kind in zip(of_class(root, "t-column"), of_class(root, "t-type"), strict=True):
            self.assertEqual(float(name.get("x")), left + 12)
            self.assertEqual((float(kind.get("x")), kind.get("text-anchor")), (right - 12, "end"))

    def test_lines_meet_the_rows(self):
        keys = [SCHEMA["foreign_keys"][0], SCHEMA["foreign_keys"][3]]
        root = drawing(schema(foreign_keys=keys))
        centers = centers_of(root)
        columns = ("orders.user_id", "users.id"), ("payments.invoice_id", "invoices.id")
        self.assertEqual(ends_of(root), [(centers[a], centers[b]) for a, b in columns])

    def test_lines_at_one_row_are_apart(self):
        # The only two tables are beside each other, so all lines share their sides.
        tables = [table("a", KEY, "x int", "y int"), table("b", KEY)]
        keys = [foreign_key("a.x", "b.id"), foreign_key("a.y", "b.id")]
        root = drawing(schema(tables=tables, foreign_keys=keys))
        centers = centers_of(root)
        self.assertEqual([y for y, _ in ends_of(root)], [centers["a.x"], centers["a.y"]])
        offsets = [y - centers["b.id"] for _, y in ends_of(root)]
        self.assertEqual(sorted(offsets), [-8, 8])
        # Also the two ends of a line from a row to itself.
        root = drawing(schema(tables=[table("b", KEY)], foreign_keys=[foreign_key("b.id", "b.id")]))
        [ends] = ends_of(root)
        self.assertEqual(sorted(y - centers_of(root)["b.id"] for y in ends), [-8, 8])

    def test_lines_do_not_lie_on_each_other(self):
        # Straight across, each line would have to turn on both sides of the other.
        columns = [KEY, "x int"]
        panel = schema(
            tables=[table("a", *columns), table("b", *columns)],
            foreign_keys=[foreign_key("a.x", "b.id"), foreign_key("b.x", "a.id")],
        )
        self.check_panel(panel)
        self.assertEqual(meeting_lines(panel), [])
        self.assertEqual(meeting_lines(schema()), [])

    def test_only_a_cascade_has_the_accent(self):
        root = drawing(schema())
        [line, pill] = of_class(root, "t-cascade")
        self.assertEqual(title(line), "items.order_id references orders.id, ON DELETE CASCADE")
        self.assertEqual(pill[1].text, "ON DELETE CASCADE")
        # The header alone, of the table whose rows are deleted.
        [header] = of_class(root, "d-focal")
        self.assertEqual(texts_of(header.iter("text")), ["TABLE", "items"])
        self.assertEqual(of_class(header, "d-box"), [])
        keys = [{**key, "on_delete": "RESTRICT"} for key in SCHEMA["foreign_keys"]]
        panel = schema(foreign_keys=keys)
        self.assertNotIn('d-focal"', panel)
        self.assertNotIn('"t-cascade"', panel)

    def test_schemas(self):
        root = drawing(schema())
        [group] = of_class(root, "t-schema")
        [rect] = of_class(group, "t-schema-group")
        self.assertEqual(rect.get("rx"), "8")
        self.assertEqual(texts_of(group.iter("text")), ["BILLING"])
        left, top, right, bottom = frame_of(rect)
        inside = {
            name
            for name, box in boxes_of(root).items()
            if left < box[0] and top < box[1] and box[2] < right and box[3] < bottom
        }
        self.assertEqual(inside, {"billing.invoices", "billing.payments"})
        self.assertRegex(schema(), r"\.t-schema-group \{[^}]*stroke-dasharray")

    def test_escapes(self):
        tables = [
            {**table(EVIL, f"{EVIL} {EVIL}", schema=EVIL, indexes=[EVIL]), "id": name}
            for name in "ab"
        ]
        key = {**foreign_key("a.x", "b.x"), "source_column": EVIL, "target_column": EVIL}
        panel = schema(tables=tables, foreign_keys=[key], note=EVIL)
        parsed = self.check_panel(panel, strict=False)
        self.assertIn(EVIL, parsed.text)

    def test_any_schema(self):
        """No line passes through a table or lies on another, and schemas stay apart."""
        numbers = random.Random(7)
        count, pick = numbers.randint, numbers.choice
        actions = ("", "CASCADE", "RESTRICT", "SET NULL", "NO ACTION")
        for case in range(60):
            names = [f"t{n}" for n in range(count(1, 12))]
            tables = [
                table(
                    name,
                    *(f"c{n} int NN" for n in range(4)),
                    schema=pick(("", "public", "sales", "audit")),
                    indexes=["i"] * count(0, 3),
                    hidden_columns=count(0, 2),
                )
                for name in names
            ]
            keys = [
                foreign_key(f"{pick(names)}.c{count(1, 3)}", f"{pick(names)}.c0", pick(actions))
                for _ in range(count(0, len(names)))
            ]
            with self.subTest(case=case):
                panel = schema(tables=tables, foreign_keys=keys)
                self.check_rules(panel)
                self.assertEqual(meeting_lines(panel), [])
                root = drawing(panel)
                for group in of_class(root, "t-schema"):
                    [name] = texts_of(group.iter("text"))
                    left, top, right, bottom = frame_of(group[1])
                    for box, (x, y, to_x, to_y) in boxes_of(root).items():
                        within = x < right and left < to_x and y < bottom and top < to_y
                        self.assertEqual(within, box.startswith(f"{name.lower()}."))


if __name__ == "__main__":
    unittest.main()
