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
  },
  "omitted": [
    { "what": "The database is full or away", "reason": "The customer sees an error page", "kind": "failure", "flow_node": "save", "where": "src/shop/db/orders.py" },
    { "what": "Coupons and shipping rates", "reason": "Details of the checkout", "node": "checkout" }
  ],
  "guarantees": [
    { "text": "No order is saved before it is paid", "bypass": "TEST_MODE, off by default", "where": "src/shop/settings.py:12" }
  ],
  "written_by": "person"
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
| `bypass` | with the badge `GATE` or `REVIEW` | How this approval can be skipped, such as the setting and its default. If it cannot be: `none`, or `none: ` and the reason. |

**`edges`** are the arrows. Each has a `source`, a `target`, and optionally a `label` and a `kind`:

| `kind` | Use it for |
| --- | --- |
| `primary` *(default)* | The main path |
| `secondary` | Return values and side paths |
| `async` | A handover without an import, such as a subprocess, request, file or queue |
| `change` | Something is written or changed |
| `danger` | A rejection or a risk |

An arrow can also have a `path`, the `id` of one of the [paths](#paths).

**`zones`** are frames with an `id` and a `label`.

### Flow

**`flow`** is the flowchart. It has `nodes`, `edges`, and optionally a `note` that is shown below it, in the report and on the figure.

- Node keys: `id`, `label`, `subtitle`, `area` and `kind`, which is `start`, `step` *(default)*, `decision`, `end` or `stop`. These are optional too:
  - `actor`: `system` *(default)*, or `person` for a step that a person has to do.
  - `bypass`: how this check can be skipped, or `none`, as for a box. A `step` or `decision` of a `person` needs it.
  - `can_fail`: `true` or `false`. Leave it out if it is not known.
  - `opens`: only for a `step`, the `id` of the [detail chart](#detail-charts) that shows what happens in it.
- Edge keys: `source`, `target`, `label`, `path` (the `id` of one of the [paths](#paths)) and `kind`, which is `happy` (the main path), `branch` *(default)*, `loop` or `stop`.
- It needs a `start` and an `end`. Each `decision` needs at least two arrows out of it, all with a label.
- It can have `details`, which are charts for its busy steps.

### Paths

**`paths`** is a list at the top level with the few paths that a reader follows, at most 4. Choose them to suit the system, such as the main path, repair, the decisions of a person, or an automatic way around a person. The first one is the main path. The architecture and all flow charts share the list.

| Key | Needed | Meaning |
| --- | :---: | --- |
| `id` | yes | The name that the arrows use in `path` |
| `name` | yes | The name in the legend, at most 28 characters |

With this list, every arrow needs a `path`. Only the kinds `stop` (flow) and `danger` (architecture) need none: they have a color of their own, which no path can have.

You choose the paths and their names, and Atlas how they look. A path looks the same in every diagram, and differs in more than its color. All arrows have the same thin line.

| Path | Line |
| --- | --- |
| 1, the main path | solid |
| 2 | dashed |
| 3 | dotted |
| 4 | dash-dot |
| none: `stop` and `danger` | solid, in the color for danger: "Failure or stop" in a flow, "Risk or failure" on the architecture |

- Arrows are 1.5 px wide, the borders of all boxes 1.25 px, and the dots 7 px across. No blueprint or profile has to set this.
- A dot marks where an arrow leaves its box. An `async` arrow has an open arrowhead.
- A `step` of the flow whose arrows all have the same path, other than the first, has a strip in its color.
- The legend has the paths that occur on the figure, instead of the kinds of arrows.
- The colors are those of the [design profile](#design-profile-atlas-designjson).

### Detail charts

A flow that shows every failure and decision in one chart is hard to read. **`details`** in the `flow` has at most 4 more charts, each for what happens in a busy step.

| Key | Needed | Meaning |
| --- | :---: | --- |
| `id` | yes | The name that a step uses in `opens` |
| `title` | yes | At most 40 characters |
| `nodes`, `edges` | yes | As in the flow itself. An arrow connects two nodes of the same chart. |
| `note` | | As in the flow itself |
| `path` | | The `id` of the path that the chart is about |

- The `id` of a node is unique across the flow and all its details, so `flow_node` of an omission can name a node of any chart.
- Each detail chart needs a `start`, and an `end` or a `stop`.
- A step of the main chart opens it, or a step of a detail chart that is itself opened. No chart may open itself, also not through others.
- The rules for the flow apply to each detail chart too, and their messages name the chart.
- Move a failure, an approval, a bypass or a write into a detail chart, but never drop it to make a chart smaller.

The main chart is chart 1, and the details have the numbers from 2 in the order of the list. A step that opens one has a second outline, in the color of the path of that chart, and "See chart N" as its last line. In `report.html` all charts are in the Flow tab, with the ids `chart-1`, `chart-2` and so on for links, and the step is a link to its chart, also if it has an `area`. As figures they are `flowchart-2.svg`, `flowchart-3.svg` and so on, next to `flowchart.svg`. `graph.json` has all charts in `flow_charts` if there are details, and `report.md` lists the details and has each as a Mermaid diagram.

This part of a blueprint has two paths, and a step with a chart of its own:

```json
{
  "paths": [
    { "id": "main", "name": "Main path" },
    { "id": "repair", "name": "Repair" }
  ],
  "flow": {
    "nodes": [
      { "id": "start", "label": "Customer orders", "kind": "start" },
      { "id": "pay", "label": "Take the payment", "opens": "payment" },
      { "id": "done", "label": "Show the receipt", "kind": "end" }
    ],
    "edges": [
      { "source": "start", "target": "pay", "kind": "happy", "path": "main" },
      { "source": "pay", "target": "done", "kind": "happy", "path": "main" }
    ],
    "details": [
      {
        "id": "payment",
        "title": "How a payment is taken",
        "path": "repair",
        "nodes": [
          { "id": "pay-start", "label": "Card is entered", "kind": "start" },
          { "id": "pay-valid", "label": "Card accepted?", "kind": "decision" },
          { "id": "pay-again", "label": "Another try left?", "kind": "decision" },
          { "id": "pay-declined", "label": "Stop: declined", "kind": "stop" },
          { "id": "pay-done", "label": "Paid", "kind": "end" }
        ],
        "edges": [
          { "source": "pay-start", "target": "pay-valid", "kind": "happy", "path": "main" },
          { "source": "pay-valid", "target": "pay-done", "label": "yes", "kind": "happy", "path": "main" },
          { "source": "pay-valid", "target": "pay-again", "label": "no", "path": "repair" },
          { "source": "pay-again", "target": "pay-valid", "label": "yes", "kind": "loop", "path": "repair" },
          { "source": "pay-again", "target": "pay-declined", "label": "no", "kind": "stop" }
        ]
      }
    ]
  }
}
```

### What is left out

A diagram cannot show everything. These lists at the top level say what it does not show. They are checked, and [shown with each diagram](#what-stands-with-a-diagram).

**`omitted`** has at most 40 items. An empty list states that nothing is left out, which is not the same as no list.

| Key | Needed | Meaning |
| --- | :---: | --- |
| `what` | yes | What is left out |
| `reason` | yes | Why |
| `kind` | | `bypass`, `failure`, `step`, `component` *(default)* or `rule` |
| `node` | | The `id` of the box that it concerns |
| `flow_node` | | The `id` of the node of the flow, or of one of its detail charts, that it concerns |
| `where` | | The file that shows it |
| `important` | | `true` for at most 6 items that no reader may miss. They come first, as a figure does not show all. |

**`guarantees`** has at most 12 rules that always hold, or hold by default. Each has a `text`, and optionally a `bypass` (what turns it off, such as a setting; leave it out if nothing does) and a `where`.

**`where`** is a path relative to the repository with `/` between its parts, spelled as on the disk. A line number may follow, as in `src/app/config.py:41`.

**`written_by`** is `agent` or `person`. Leave it out if it is not known.

With an `omitted` list, each `step` of the flow has to say how it fails, in one of four ways: a second arrow out of it with one of the kinds `branch`, `loop` or `stop`; a detail chart that it `opens` and that has an arrow of one of these kinds; an omission of the kind `failure` that names it as `flow_node`; or `"can_fail": false`, if the code shows that it cannot.

A text in these fields has at most 200 characters.

### What stands with a diagram

`architecture.svg`, `flowchart.svg` and the figure of each detail chart, and so the images of them, have these notes with the drawing. `report.html` has them below each diagram, and `report.md` in the section "What the diagrams leave out". A part without content is not there.

| Part | On | Content |
| --- | --- | --- |
| Legend | both | The kinds of boxes that occur, and the kinds of arrows, or the [paths](#paths) if the blueprint has some |
| Can be bypassed | both | Each node with a `bypass` other than `none`. Its title has a `*` in the drawing. |
| Cannot be bypassed | both, in the reports only | Each node with a `bypass` like `none: this is no approval`, with that reason |
| Left out | both | `omitted`, with the `important` ones first, then the kinds `bypass` and `failure`. An item with a `node` is on the architecture, one with a `flow_node` on the flowchart, and one with neither on both. Without an `omitted` list, it says "Not declared by the blueprint". |
| Guarantees | architecture | `guarantees`, each with what turns it off after "Unless:" |
| Import loop | architecture | The areas that import each other in a circle, if one of them is drawn |
| Note | flowchart | The `note` of the flow |
| Origin | both | Who wrote the blueprint, what was checked, and the commit |

In this table, "flowchart" also means each detail chart. It has its own `note`, and only what concerns its own nodes; what names no node is on the main chart.

The legend is always complete. Of each other part, a figure shows at most 6 items, then "and N more in the report". For `--target design-doc` the figure grows in height, and the drawing keeps its scale. For `--target slides` the size is fixed, so the notes get about a quarter of it and may show fewer items: guarantees, import loops and the note are shortened first, then what is left out. A bypass is only left off when nothing else of these is there, so a slide can have more than 6 of them. The reports always have all items.

The line on the origin starts with "AI-written", "Written by a person" or "Author not stated", as `written_by` says. Then comes one of these:

- "structure and imports checked, completeness not checked": the blueprint had no error when it was drawn. The check cannot know what is missing.
- "not valid: see atlas validate-arch": it had an error.

A diagram without a blueprint says "Drawn from the imports, without a blueprint", or "Drawn from the story, without a blueprint" for the steps of [`.atlas-story.json`](#story-atlas-storyjson).

At the end is the commit of the repository, with "and local changes" if a tracked file differs from it or a Python file is not tracked. It is "commit unknown" without a Git repository or without Git. To read it, Atlas runs Git without the filters, hooks and other programs that the repository configures, and without the network.

### Text lengths

Longer text is allowed, but may be cut in the drawing, and `--strict` warns about it.

| Text | Characters |
| --- | ---: |
| Box: title / subtitle / badge / step | 20 / 28 / 12 / 6 |
| Arrow label | 18 |
| Zone label | 22 |
| Flow: node label / subtitle / arrow label | 28 / 36 / 16 |

### What the check reports

`atlas validate-arch <repo>` exits with `1` for an error. With `--strict` it does so for a warning too. Advice never makes a blueprint invalid.

| Rule | Level | What to do |
| --- | --- | --- |
| `missing-blueprint` | error | Create `.atlas-arch.json`, or name another file with `--arch` |
| `invalid-blueprint`, `schema` | error | Fix the JSON, key or value that the message names |
| `unknown-area` | error | Use a name from `atlas context <repo>` |
| `orphan-node` | error | Connect the box, or remove it |
| `multiple-focal` | error | Keep one `focal` box |
| `flow-without-start`, `flow-without-end` | error | Add the missing node |
| `detail-ends` | error | Give the detail chart a `start`, and an `end` or a `stop` |
| `unknown-detail` | error | Name a detail chart in `opens` that does not lead back to the chart with the step |
| `unopened-detail` | error | Name the detail chart in `opens` of a step that a reader reaches from the main chart, by following the arrows from a `start` |
| `unknown-path` | error | Use the `id` of one of the `paths` |
| `edge-without-path` | error | The blueprint has `paths`, so give the arrow the one that it belongs to |
| `incomplete-decision`, `unlabeled-decision` | error | Give each decision two or more labeled arrows |
| `unmapped-area` | warning | An area with over 10% of the code has no box. Add one. |
| `unbacked-edge` | warning | No import connects these two. Correct the arrow, or use `async` if they meet only while running. |
| `missing-return-path` | warning | Show what an outside caller gets back |
| `gate-without-verdict` | warning | Give a `GATE` or `REVIEW` box an arrow such as `PASS` or one that leads back |
| `mixed-outcome` | warning | An arrow has a label like "PASS or REJECTED", for a success and a failure. Draw one arrow for each; two arrows may join the same two boxes. |
| `gate-without-branch` | warning | Show in the flow what happens when a gate says no |
| `too-many-nodes`, `crowded-column` | warning | Stay within 12 boxes and 4 boxes in a column |
| `crowded-flow` | warning | A flow chart has more than 16 nodes. Move a busy path into a [detail chart](#detail-charts), without dropping a failure, an approval, a bypass or a write. |
| `unused-path` | warning | Give the path to the arrows that belong to it, or remove it |
| `long-label`, `long-subtitle` | warning | Shorten the text |
| `undeclared-omissions` | warning | Add an [`omitted` list](#what-is-left-out). It is an error with `require_omissions=True` of `validate_arch_spec`. |
| `unexplained-failure` * | error | Say how this step of the flow fails, or that it cannot |
| `undeclared-bypass` * | error | Give the `GATE` or `REVIEW` box, or the step of a person, a `bypass` |
| `unclear-bypass` | warning | The `bypass` starts by denying one, as in "No automatic way, but …", and still marks the box with a `*`. Start with what gets around it, or write `none: ` and the reason. |
| `unknown-omission-node` | error | Use the `id` of a box in `node`, and of a node of the flow or of a detail chart in `flow_node` |
| `unknown-location` | error | Name a file of the repository in `where`, and a line that it has. Links, absolute paths and `..` are refused. |
| `catch-all-area` * | warning | The box has the automatic area `Other`. Use a more exact area, or explain it with an omission that names it in `node`. |
| `oversized-box` | warning | One box stands for over 30% of the code. Split it, or explain it with an omission that names it in `node`. |
| `too-many-edges` | advice | There are more than 1.5 arrows for each box. Never remove one that shows an approval, a bypass, a failure or a write. |

\* Only for a blueprint with an `omitted` list.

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
- **`path_1`** to **`path_4`** in `light` and `dark`: the colors of the [paths](#paths) of a blueprint. Set all, some or none.
  - `path_1`, the main path, follows `ink` until a profile sets it. If you set `paper` and `ink` is too faint on it, `path_1` gets a default color too.
  - One that you leave out, or set to `null`, comes from the profile that you extend, and at last from `yggdrasil`.
  - If you give a theme another `paper`, and an inherited path color has a contrast under 3:1 to it, all paths that you do not set get default colors that suit it, as a rule those of the other theme.
  - A color that you set is always used. Atlas warns, and goes on, if a path color has a contrast under 3:1 to the paper, or if two of them, or one and `danger`, look too much alike, also to a reader who is color blind.

```json
{
  "schema_version": 2,
  "name": "shop-paths",
  "light": { "path_2": "#8a5a00" },
  "dark": { "path_2": "#e0b050", "path_4": null }
}
```

`atlas init-profile <path>` writes a starter file, which offers the four path colors as `null`. `atlas export-style --out <dir> --design <file>` writes a style guide with every color.
