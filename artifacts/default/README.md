# Repo Atlas design language

How Repo Atlas diagrams should look, and what each mark is allowed to claim. This guide is for the code that draws
them and for any agent that drafts their content. The default look is Yggdrasil: gold structure and green focus on a
night-sky ground, with a light theme.

**Changing the code?** Start with `WIRING.md`. It says where each part goes and has tested patches.

**The one rule behind the others:** nothing is drawn unless the code, the spec or Git proves it.

## What is here

| File | What it is for |
| --- | --- |
| `language.json` | The rules as data: signals, callouts, findings, limits, line widths, type sizes, tokens. Read this in code. If it and this guide disagree, it wins. |
| `tokens.css` | Every colour, font, radius and line width as CSS variables, light and dark. |
| `profile.json` | The same look in today's profile format (format 1). `--design` accepts it now. |
| `profile.v2.json` | The full look in the proposed format 2. repo-atlas can't load it yet. |
| `icons/` | Fourteen fixed icons: one SVG each, a sprite, and `icons.json` with meanings, colours and pixel versions for GIFs. |
| `WIRING.md`, `wiring/` | How to connect this to repo-atlas: the steps, tested patches and a draft spec. |
| `reference/` | The JSON Schema for profile format 2. |
| `profiles/parchment.css` | A second look with the same variable names, to show what a swap needs. |
| `examples/areas.json` | How files are grouped into areas. The grouping playground writes this format. |
| `examples/story.json` | The words an agent drafts: names, roles, bands and route steps, with evidence. |
| `views/*.html` | Finished examples to match. Open `views/layered-map.html` first. |

The example pages are drawings with fixed positions. Copy their look and markup, not their coordinates.

## What works today and what has to be built

| Part | Status |
| --- | --- |
| Colours and fonts through `--design artifacts/default/profile.json` | Works. It restyles the current report and does not change its layouts. |
| `focus`, `change` and `warning` colours, and three line widths | Needs profile format 2, described below. There is a tested patch. Format 1 rejects unknown keys. |
| Icons | Drawn, with a tested patch that adds them to the report and the GIFs. Not applied yet. |
| Areas, bands, the five views and callouts | Not built |
| Reading `areas.json` and `story.json`, and proving them | Not built |
| Comparing a spec with a branch | Not built |
| The limits below as linter rules | Not built. `check-style` covers colours, shadows and network assets only. |

`check-style` reports palette violations on the pages in `views/` until format 2 adds the new colours. That is
expected. Do not work around it by writing colours as `rgb()`, which the linter does not check.

## How a view gets made

1. **Analyze.** `graph.json` gives files, imports, entrypoints and flows. Take no facts from anywhere else, except a
   spec or a Git diff for the changed views.
2. **Group.** Read `areas.json`. Every file belongs to exactly one area. With no file, use one area per top-level folder.
3. **Draft.** An agent writes `story.json` from the graph, docstrings and spec. People can edit it. Never overwrite
   an edited file; write the new draft next to it.
4. **Prove.** Check every claim (next section). Stop on a failure and name the claim.
5. **Measure.** Count areas, lines and steps against `limits`. Over a limit, split the view. Never shrink the text.
6. **Draw.** One self-contained HTML file: inline CSS and SVG, no network, light and dark, the same bytes on every run.
7. **Check.** Run the linter, then report the findings.

### What counts as proof

| Claim | Proof |
| --- | --- |
| An area | At least one file in `areas.json` that is also in the graph |
| A line between two areas | At least one import from a file in one to a file in the other |
| The number on a line | The count of those imports |
| A step in a route | Its `evidence`: a file that `driven_by` reaches through imports |
| A step run as a separate process | `started_by`: the `file:line` of a string that names the file or its module |
| Changed, new or planned | The Git diff, or the spec's scope paths |

Imports can't see a program that starts another by name. In Runewright, `adapters/codex_review.py` starts
`review/evidence_mcp.py` that way, so the map does not show that link. `started_by` proves a step, but it is not
counted as an import.

A proved name or role can still be a poor description. Proof covers that the thing exists, not that the words are good.

## The views

| View | Question it answers | Example |
| --- | --- | --- |
| World | What is this system? | `layered-map.html`. For size and reuse: `territory.html` |
| Region | What is inside this area? | `region.html` |
| Route | What happens when I do X? | `main-route.html` |
| Changed | What is different? | `changed-proposal.html`, `changed-branch.html`, `changed-plan-vs-built.html` |
| Index | Where exactly is it? | No example yet. A plain table of files and imports |

The layered map is the front page, and the main route is one click away from it. Each area card opens its region.

**Layered map.** Bands run from entry at the top to foundations at the bottom. Lines go down or sideways. A line that
would go up means two areas are tangled.

- A **foundation** is chosen in `areas.json`. Suggest it when at least two thirds of the other areas use an area.
  Draw it at the bottom with dots for reach, using `reach-on` and `reach-off`, such as five filled and two empty for 5 of 7, and draw no lines into it.
- Put **tangled areas** in one dashed frame. Their outgoing lines start at the frame, and the imports are added up.
- Leave out lines that skip a band or cross a card. **Count everything you leave out** in the footer.

**Region.** Users on the left, files in the middle, needs on the right. Leave out package `__init__.py` files and say so.

**Route.** Up to 8 steps, left to right. Fold the calls into steps. Show where a run can stop and go back.

**Territory.** Area is lines of code. Tint is the number of files that import it (`heat` in `language.json`).

## Signals

| Signal | Means | Drawn as | Per view |
| --- | --- | --- | --- |
| Structure | What the system is made of | Gold lines and frames | Any |
| Focus | Look here first | Filled or tinted card | 1 |
| Changed | Different in a spec or on a branch | `planned`, `changed`, `as-planned`, `new` and `removed` icons | Any |
| Warning | Worth a look | `warning` icon in a filled amber box | Any, within the callout limit |
| Problem | Wrong, or can't be trusted | `error` or `tangle` icon with a dashed frame | 1 |

Every signal has an icon, a word or a shape as well as a colour. Check each view in greyscale.

## Icons

The icons are in `icons/`, and `views/icons.html` shows them.

**The shape is fixed. The colour comes from the profile.** The files hold no colours. Each one draws in `currentColor`,
and its entry in `icons.json` names the variable to use, such as `--warning`. A new profile recolours every icon. It
cannot replace or reshape one.

- Put the SVG inline and set `color` on it or on the text around it. An `<img>` tag cannot pick up the colour.
- On a focus card, use the card's text colour.
- Always put a word next to it, and mark the icon `aria-hidden="true"`. If there is no room for a word, there is no
  room for the icon.
- Sizes are 14px in text, 16px on a card name and 24px on a banner. Never go below 14px.
- Don't type a character such as ⚠ or ✓ in place of an icon. It changes with the font.
- Use one icon for one meaning. Don't borrow `as-planned` for "done".

**GIFs** can't use SVG. Each entry in `icons.json` has a 14 by 14 `bitmap` in the same `#` and `.` form as the font in
`gif.py`. Draw it with the profile colour named in `color`.

**Terminals and Mermaid** use the word, such as `warning:`. The `ascii` value is there for tight tables.

**Planned and built must look different.** Planned is a hollow box, and built is filled. In Plan vs built, a match gets
`as-planned` and anything that doesn't match gets a warning. A match means the file changed. It does not mean the work is
correct, so say that on the page.

## Cards and lines

Each card has three parts, in this order:

1. **Name**, up to 3 words. What a newcomer would call it. Never repeat the root package.
2. **Role**, up to 50 characters. What it does, in plain words.
3. **Evidence**, in the mono font: path, number of files, lines of code.

A line points at the thing that is needed. Its width shows the number of imports: 1 to 2, 3 to 5, or 6 and more. Put the
number beside it. Keep lines horizontal or vertical, never across a card, and stop the tip 1px short of the card.

## Callouts and warnings

See `views/callouts.html`.

| Kind | Icon | Box | Use it for |
| --- | --- | --- | --- |
| Note | `note` | Thin outline, no fill | Context. Nothing to do |
| Warning | `warning` | Filled amber | Worth a look. The check passes |
| Error | `error` | Dashed | The check fails |
| Tangle | `tangle` | Dashed | Areas that depend on each other. The check passes |

A callout has a **title** (what was found, up to 5 words), a **sentence** (what it means, up to 90 characters),
**evidence** (the file or count, required for everything but notes) and an optional **next** step.

Use the first of these that is enough:

1. **Badge:** one line on the card.
2. **Side callout:** a box in the margin. Join it with a plain line ending in a dot. An arrowhead would look like a
   dependency.
3. **Numbered:** circles on the cards with a list beside the map, worst first. Use it for more than 3 callouts.
4. **Banner:** full width under the title, for something that affects the whole view.

A callout never covers a card or crosses a dependency line.

### Findings and the exit status

| Finding | Kind | Fails the check? |
| --- | --- | --- |
| `outside-plan`: a changed file isn't in the spec | Warning | No |
| `planned-not-built`: a planned file wasn't changed | Warning | No |
| `unread-files`: some files couldn't be parsed | Warning, as a banner | No |
| `tangle`: areas depend on each other | Tangle | No. It is a fact about the code |
| `over-limit`: too much on one view | Error | Yes |
| `unproven`: a claim has no proof | Error | Yes, and it is never drawn |

Exit 0 when nothing fails, even with warnings. Always print the warnings, so a passing run doesn't hide them.

## Limits

| 9 | 12 | 8 | 1 | 1 | 3 |
| --- | --- | --- | --- | --- | --- |
| areas | lines | route steps | focus | problem | callout boxes |

To count lines, skip lines into foundations and treat a tangled group as one area, then add the lines inside the group.
The playground shows this number. It is the most a map could need, before lines that skip a band are left out.

If a view has more than one problem, draw the worst and list the rest beside the map.

## Colours, type and new profiles

Use the variables, never a literal colour. `language.json` says what each one is for. Four are easy to mix up:

- `--structure` is for lines and frames. `--accent` is for small labels. They differ in the light theme, where the gold
  is too faint for text.
- `--focus` needs `--ink`, `--on-focus-muted` or `--on-focus-change` on it.
- `--warning` is close to gold in the dark theme. Always use it with `--warning-fill` and the icon.
- `--soft` is never for text.

Titles use the display font, and evidence uses mono. Everything else uses the body font. Reports load no web fonts, so
most computers will show Georgia, Segoe UI and Consolas. Check layouts with those.

A profile may change colours, fonts, corner radius and line widths. It may not change what a signal means, its icon, the
reading order or the limits. To make one:

1. Copy `tokens.css` and keep every variable name.
2. Change the values in all four blocks: `:root`, the dark media query, `[data-theme="dark"]` and `[data-theme="light"]`.
3. Check contrast in both themes: 4.5:1 for text, 3:1 for lines and frames.
4. Check that focus, warning and problem still look different from each other.

`profiles/parchment.css` shows why step 4 matters. Its terracotta focus and red problem are close, so only the fill and
the dashed frame separate them.

## Profile format 2

The first format has 13 colours and one accent. This flow needs to tell focus, change and warning apart, so format 2 adds
colours for them. `profile.v2.json` is a complete example.

**Old profiles keep working.** A missing colour is filled in after `extends` has been applied:

| Missing | Uses |
| --- | --- |
| `focus`, `focus_edge` | `accent_tint`, `accent` |
| `structure`, `on_focus_muted` | `muted` |
| `change`, `change_fill`, `warning`, `warning_fill` | Fixed values for light and dark |
| `on_focus_change` | `change` |
| `action`, `on_action` | `ink`, `paper` |
| `heat_1` to `heat_4`, `on_heat_4` | `surface`, `paper_alt`, `rule`, `muted`, `paper` |

So a brand can still set only `accent` and `accent_tint`. Fill in missing colours last: if the presets listed their own
`focus_edge`, a file that changes `accent` would keep the old focus colour.

`WIRING.md` has the code changes. Two more are worth making later:

- **Contrast:** warn when a pair in the `contrast` list of `language.json` is too faint. A warning, not an error, because
  the `claude-editorial` preset has one: its light accent is 3.5:1 on paper, below the 4.5:1 that small text needs.
- **`max_accents`:** accept it and ignore it. A view has one focus, and `limits` sets that.

**What stays out of a profile:** which diagram to draw, how much detail, steps per row and which flows to show. Those are
about content. They belong in `areas.json` and `story.json`, so changing the look can never change what is claimed.
That is also the fix for the crowded flow chart: `story.json` folds the calls into up to 8 steps.

## Grouping by scope

`areas.json` belongs to one `scope`. The whole repo, one package and one service can each have their own. The suggested
place is `.atlas-areas.json` in the analyzed repo, beside `.atlas-design.json`, so a change to it gets reviewed.

- `paths` are relative to the scope. A folder ends in `/`. The longest matching path wins.
- A file with no area is an error, and so is a file in two areas. Name the file in the message.
- `foundation: true` puts the area at the bottom.
- `limits` may lower a limit for that scope. Raising one above `language.json` is an error.

Open `views/grouping-playground.html` to try groupings. It holds Runewright's imports from 23 December 2026, not live data.

## Before you ship a view

- [ ] Every area, line and step has proof
- [ ] One focus, at most one problem, and within every limit
- [ ] The footer counts what was left out
- [ ] Names don't repeat the root package
- [ ] Warnings are printed as well as drawn
- [ ] Icons come from `icons/`, take a profile colour and sit next to a word
- [ ] It reads correctly in light, in dark and in greyscale
- [ ] It opens with the network off, and two runs give the same file
- [ ] Every line has an accessible name, such as "From Run loop to Work contract, 2 imports"
