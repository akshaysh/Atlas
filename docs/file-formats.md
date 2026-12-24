<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# File formats

Atlas reads these JSON files from the top of the repository that you analyze. All are optional. An unknown key is an error, so a typing mistake is never ignored.

| File | What it sets |
| --- | --- |
| [`.atlas-arch.json`](#blueprint-atlas-archjson) | The Architecture and Flow diagrams |
| [`.atlas-areas.json`](#areas-atlas-areasjson) | Which files belong together, and what to call them |
| [`.atlas-story.json`](#story-atlas-storyjson) | The words on the Code Map |
| [`.atlas-brief.json`](#brief-atlas-briefjson) | Default options |
| [`.atlas-design.json`](#design-profile-atlas-designjson) | Colors, fonts and the title |

`.atlas-agent.json` is different: it is read from the **current directory** and [sets up the agent](HOSTING-AGENTCORE.md#configuration-precedence).

The first three examples on this page belong together. They describe a small shop with the package `shop`. For a full-size example, see Atlas's own [blueprint](../.atlas-arch.json) and [areas](../.atlas-areas.json).

---

## Blueprint: `.atlas-arch.json`

```json
{
  "zones": [
    { "id": "shop", "label": "SHOP" }
  ],
  "nodes": [
    { "id": "customer", "title": "Customer", "badge": "EXT", "kind": "external", "column": 0 },
    { "id": "web", "title": "Website", "subtitle": "Takes each request", "badge": "ENTRY", "kind": "entry", "zone": "shop", "area": "Website", "column": 1 },
    { "id": "checkout", "title": "Checkout", "subtitle": "Turns a basket into an order", "badge": "CORE", "kind": "focal", "zone": "shop", "area": "Checkout", "column": 2 },
    { "id": "db", "title": "Database", "badge": "STORE", "kind": "store", "area": "Database", "column": 3 }
  ],
  "edges": [
    { "source": "customer", "target": "web", "label": "basket" },
    { "source": "web", "target": "checkout", "label": "order" },
    { "source": "checkout", "target": "db", "label": "save", "kind": "change" },
    { "source": "web", "target": "customer", "label": "receipt", "kind": "secondary" }
  ],
  "flow": {
    "nodes": [
      { "id": "start", "label": "Customer orders", "kind": "start" },
      { "id": "pay", "label": "Payment accepted?", "kind": "decision", "area": "Checkout" },
      { "id": "save", "label": "Save the order", "area": "Database" },
      { "id": "declined", "label": "Stop: declined", "kind": "stop" },
      { "id": "done", "label": "Show the receipt", "kind": "end", "area": "Website" }
    ],
    "edges": [
      { "source": "start", "target": "pay", "kind": "happy" },
      { "source": "pay", "target": "save", "label": "yes", "kind": "happy" },
      { "source": "pay", "target": "declined", "label": "no", "kind": "stop" },
      { "source": "save", "target": "done", "kind": "happy" }
    ]
  }
}
```

### Architecture

**`nodes`** are the boxes:

| Key | Needed | Meaning |
| --- | :---: | --- |
| `id` | yes | A short name for the edges to use |
| `title` | yes | The text of the box |
| `subtitle` | | A second, smaller line |
| `kind` | | `focal` (the core; at most one), `entry`, `service` *(default)*, `store`, or `external` for people and systems outside the repository |
| `area` | for every kind but `external` | The exact name of an area. Clicking the box opens it. |
| `badge` | | A label such as `EXT`, `ENTRY`, `CORE`, `GATE`, `REVIEW`, `STORE` or `SVC` *(default)* |
| `column` | | Position from left to right, `0` to `7`. Use `0` to `4` for a readable diagram. |
| `zone` | | The `id` of a zone, which draws a frame around its boxes |
| `step` | | A small number in the corner, such as `01` |

**`edges`** are the arrows. Each has a `source`, a `target`, and optionally a `label` and a `kind`:

| `kind` | Use it for |
| --- | --- |
| `primary` *(default)* | The main path |
| `secondary` | Return values and side paths |
| `async` | A handover without an import, such as a subprocess, request, file or queue |
| `change` | Something is written or changed |
| `danger` | A rejection or a risk |

**`zones`** are frames with an `id` and a `label`.

### Flow

**`flow`** is the flowchart. It has `nodes`, `edges`, and optionally a `note` that is shown below it.

- Node keys: `id`, `label`, `subtitle`, `area` and `kind`, which is `start`, `step` *(default)*, `decision`, `end` or `stop`.
- Edge keys: `source`, `target`, `label` and `kind`, which is `happy` (the main path), `branch` *(default)*, `loop` or `stop`.
- It needs a `start` and an `end`. Each `decision` needs at least two arrows out of it, all with a label.

### Text lengths

Longer text is allowed, but may be cut in the drawing, and `--strict` warns about it.

| Text | Characters |
| --- | ---: |
| Box: title / subtitle / badge / step | 20 / 28 / 12 / 6 |
| Arrow label | 18 |
| Zone label | 22 |
| Flow: node label / subtitle / arrow label | 28 / 36 / 16 |

### What the check reports

`atlas validate-arch <repo>` exits with `1` for an error. With `--strict` it does so for a warning too.

| Rule | Level | What to do |
| --- | --- | --- |
| `missing-blueprint` | error | Create `.atlas-arch.json`, or name another file with `--arch` |
| `invalid-blueprint`, `schema` | error | Fix the JSON, key or value that the message names |
| `unknown-area` | error | Use a name from `atlas context <repo>` |
| `orphan-node` | error | Connect the box, or remove it |
| `multiple-focal` | error | Keep one `focal` box |
| `flow-without-start`, `flow-without-end` | error | Add the missing node |
| `incomplete-decision`, `unlabeled-decision` | error | Give each decision two or more labeled arrows |
| `unmapped-area` | warning | An area with over 10% of the code has no box. Add one. |
| `unbacked-edge` | warning | No import connects these two. Correct the arrow, or use `async` if they meet only while running. |
| `missing-return-path` | warning | Show what an outside caller gets back |
| `gate-without-verdict` | warning | Give a `GATE` or `REVIEW` box an arrow such as `PASS` or one that leads back |
| `gate-without-branch` | warning | Show in the flow what happens when a gate says no |
| `too-many-nodes`, `too-many-edges`, `crowded-column` | warning | Stay within 12 boxes, 18 arrows and 4 boxes in a column |
| `long-label`, `long-subtitle` | warning | Shorten the text |

`atlas context <repo> --json` prints the full JSON Schema as `arch_schema`.

---

## Areas: `.atlas-areas.json`

```json
{
  "scope": "shop",
  "areas": [
    { "name": "Website", "paths": ["app.py"] },
    { "name": "Checkout", "paths": ["checkout/"] },
    { "name": "Database", "paths": ["db/", "settings.py"], "foundation": true }
  ]
}
```

- **`scope`**: a top-level package, a folder, or `.` for the whole repository.
- **`paths`**: files and folders inside the scope. A folder ends with `/`. If two paths match a file, the longer one wins.
- **`foundation`**: `true` for code that most other areas use. It moves to the bottom of the Code Map.
- At most 9 areas, with names of at most 3 words.
- **Every file in the scope must be in an area**, except the top `__init__.py`. If you add a file at the top level, add it here too, or Atlas stops with an error that names it. A folder such as `checkout/` covers new files by itself.

---

## Story: `.atlas-story.json`

```json
{
  "subject": "Book shop",
  "sentence": "Sells books online and sends each customer a parcel.",
  "focus": "Checkout",
  "bands": [
    { "id": "front", "name": "Front", "note": "What customers see" },
    { "id": "back", "name": "Back", "note": "What they do not" }
  ],
  "areas": [
    { "name": "Website", "role": "Takes each request", "band": "front" },
    { "name": "Checkout", "role": "Turns a basket into an order", "band": "back" }
  ],
  "show": ["checkout/order.py"],
  "routes": [
    {
      "title": "Main route",
      "steps": [
        { "label": "Customer orders" },
        { "label": "Take the payment", "stop": "Declined" },
        { "label": "Save the order" }
      ]
    }
  ]
}
```

- **`subject`** and **`sentence`**: the title, and what the project is for (at most 60 and 200 characters).
- **`focus`**: the area where a reader should start.
- **`bands`**: the rows of the Code Map, from top to bottom.
- **`areas`**: what each area does (`role`, at most 50 characters) and its row (`band`).
- **`show`**: files that are always listed when the Code Map lists files.

- **`routes`**: steps for the Flow tab, for when there is no blueprint with a `flow`. Atlas uses the route called `Main route`, or else the first. A step has a `label`, and optionally a `detail`, a `stop` (how it can end here) and a `loop` (the label of the step that it goes back to).

---

## Brief: `.atlas-brief.json`

Default options, so that you do not have to repeat them. An option on the command line wins.

```json
{
  "audience": "architect",
  "target": "design-doc",
  "scope": "package",
  "design": null
}
```

The values are those of [`--audience`, `--target`, `--scope` and `--design`](cli-and-api-reference.md#atlas-target_repo---out-dir). With `null`, `design` is the repository's own profile, or else `yggdrasil`.

---

## Design profile: `.atlas-design.json`

Give only what differs from the profile that you extend:

```json
{
  "schema_version": 2,
  "name": "shop",
  "extends": "yggdrasil",
  "brand": { "label": "Book shop", "subtitle": "Orders and parcels" },
  "light": { "accent": "#8a5a00" },
  "dark": { "accent": "#e0b050" }
}
```

- **`extends`**: a preset (`yggdrasil`, `parchment`, `claude-editorial` or `cool-editorial`) or the path of another profile, relative to this file.
- **`light`** and **`dark`**: the colors `paper`, `surface`, `ink`, `muted`, `accent`, `focus`, `structure` and `danger`, among others.

`atlas init-profile <path>` writes a starter file. `atlas export-style --out <dir> --design <file>` writes a style guide with every color.
