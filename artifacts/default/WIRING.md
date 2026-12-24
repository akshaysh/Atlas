# Wiring the design language into repo-atlas

For the agent or person who changes the code. `README.md` says what the language means. This file says where each part goes,
which function to change and which tests will object. The three steps here have been built and tested against commit
`c4f62d2`, on Python 3.12, and are in `wiring/` as patches.

## Where things are

| Path | Role |
| --- | --- |
| `src/repo_atlas/assets/icons.json` | The icons the tool reads when it runs |
| `src/repo_atlas/assets/yggdrasil.json` | The Yggdrasil profile the tool reads when it runs |
| `artifacts/default/icons/icons.json`, `artifacts/default/profile.v2.json` | The originals of those two files |
| `artifacts/default/wiring/*.patch` | The code changes, one patch per step |
| `artifacts/default/wiring/SPEC-ATLAS-05.draft.json` | The same work as a Runewright spec, not imported or approved |

An installed repo-atlas has no `artifacts/` folder, so **code must only read `src/repo_atlas/assets/`**. Change an original
first, then copy it over. `tests/test_assets.py` fails when the two differ.

## Before you start

Commit `artifacts/` and `src/repo_atlas/assets/`. Runewright builds in a clone of the last commit and can't see
uncommitted files.

## The steps

Do them in order. After each one, the whole suite must pass: `python -m unittest discover -s tests`.

Either apply the patch or write the change yourself from the notes. `--3way` makes it work with Windows line endings:

```
git apply --3way --index artifacts/default/wiring/1-format-2.patch
```

### 1. Profile format 2 and the assets module

| File | Change |
| --- | --- |
| `pyproject.toml` | Ship `assets/*.json` as package data. Without it, an installed copy fails at import |
| `assets.py` (new) | `icon(name)`, `icon_html(name, size)` and `read_asset(file)` |
| `design.py` | 16 optional colours, `ColorTokens.filled(theme)`, `layout.line_widths`, and the `yggdrasil` preset |
| `style_lint.py` | Check against the filled-in palette, and check `rgb()` as well as hex |

- **Fill in missing colours when they are used, not when they are loaded.** Presets keep them as `None`. If a preset stored
  its own `focus_edge`, a profile that changes only `accent` would keep the old focus colour.
- So any code that reads a new colour calls `profile.light.filled("light")` or `profile.dark.filled("dark")` first.
- A file that says `schema_version: 1` and uses a new key is an error that names the key.
- A loaded profile always becomes version 2, because a parent may be newer than its child and an export must load again.
- `test_rejects_invalid_values` used version 2 as its bad value. It now uses 3.

### 2. Icons in the report and the GIFs

| What was found | Icon | Where |
| --- | --- | --- |
| `graph.cycles` | `tangle` | The metric, the Details heading and each cycle node in Module Dependencies |
| `graph.parse_errors` | `warning` | A banner above the tabs, the metric, the Details heading and the top right of each GIF |

Nothing found means no icon and no banner.

- `render.py` has two ways to draw an icon. `icon_html()` is for text. `_mark()` is for inside a diagram.
- `_Grid.marked_box()` makes a box wide enough for its icon. Use it wherever `_node()` gets a `mark`.
- `gif.py` draws the 14 by 14 `bitmap` through `_Canvas.icon()`. A new colour needs a palette entry. The palette has 16
  places, 10 are used, and the last one means "unchanged".
- Colours come only from CSS variables. `test_tokens_are_the_only_colors` rejects anything else.

Three tests assumed that every `<svg>` is a diagram and every number is on the grid. They now look only inside
`<div class="diagram">` and skip the shapes in `<g class="icon">`. What they check about diagrams has not changed.

### 3. `export-style` and `check-style` use the repo's profile

Both get `--repo DIR`, which defaults to the current folder, and read `.atlas-design.json` there when `--design` is missing.
This changes results for anyone who runs `check-style` in a repo that has its own profile. That is the point of the change.

### 4. Make Yggdrasil the default

Not in a patch, because it changes how every report without a profile looks. Split today's one constant in two:

- `DEFAULT_PRESET = "yggdrasil"` for a run without any profile.
- `BASE_PRESET = "claude-editorial"` for a profile file that names no parent, and for `init-profile`. Without this, existing
  profile files would change colour.

Six tests name the old default and need the new one: five in `test_design.py` and `test_violations` in `test_style_lint.py`.

## Using an icon in new code

In HTML text, the icon takes the colour of the text around it:

```python
from repo_atlas.assets import icon_html

f'<p class="warning">{icon_html("warning")}Changed outside the plan</p>'
```

The class sets the colour from the profile: `.warning { color: var(--warning); }`. To find the right variable, read
`icon(name).token`.

In a GIF:

```python
canvas.icon(x, y, "warning", _WARNING)
```

Rules to keep:

- A word next to every icon. `icon_html()` hides the icon from screen readers, so the word is all they get.
- No colour in an icon file, and no hex colour beside an icon.
- No typed symbols such as ⚠ or ✓ in place of an icon.
- No new icon without a new meaning. Add it to `icons.json` with a title, meaning, token, SVG and bitmap.

## What is not covered yet

Areas, stories, the new views, callouts beside a card, comparing a spec with a branch, and the limits. `README.md`
describes them. They need `areas.json` and `story.json` first, so they belong in a later spec. The `planned`, `changed`,
`as-planned`, `new`, `removed`, `focus`, `paused`, `blocked` and `reach` icons are ready for that work and unused until then.

Keep Python files out of `artifacts/`. `test_repo_atlas_itself` analyses this repo from its root, so a script there shows up
as one of its programs and fails the test.
