<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# How-to guides

One recipe for each task. To learn Atlas from the start, read [Using Atlas](using-atlas.md).

- [Make images for docs and slides](#make-images-for-docs-and-slides)
- [Make a version for leadership or for maintainers](#make-a-version-for-leadership-or-for-maintainers)
- [Use one company style](#use-one-company-style)
- [Improve a diagram with an agent](#improve-a-diagram-with-an-agent)
- [Rename areas and leave files out, without AI](#rename-areas-and-leave-files-out-without-ai)
- [Import a Mermaid flowchart](#import-a-mermaid-flowchart)
- [Check the blueprint in CI](#check-the-blueprint-in-ci)

The commands work the same in Bash and PowerShell. To break a long command over several lines, end a line with `\` in Bash or with a backtick in PowerShell.

---

## Make images for docs and slides

With the report:

```bash
atlas path/to/repo --out ./out --target design-doc
```

Images only:

```bash
atlas export-images path/to/repo --out ./out --target slides --format png
```

You get `architecture` and `flowchart`, each as `.svg` and `.png`, and `flowchart-2`, `flowchart-3` and so on if the blueprint has [detail charts](file-formats.md#detail-charts). `design-doc` makes them 1200 px wide and `slides` 1600 × 900; the PNGs have twice as many pixels, so they stay sharp. For dark images, add `--theme dark` to `export-images`.

PNG and JPEG need Microsoft Edge or Google Chrome. Without one, you get the SVG files and a notice.

A run never removes files. If an earlier one wrote more detail charts into the same directory, a notice names those that are not from this run.

---

## Make a version for leadership or for maintainers

| Reader | Option | Shows |
| --- | --- | --- |
| Leadership | `--audience executive` | Architecture, Flow and Health only |
| Architects *(default)* | `--audience architect` | All six tabs |
| Maintainers | `--audience maintainer --scope full-repo` | All tabs, with module names, imports, tests and docs |

```bash
atlas path/to/repo --out ./out-exec --audience executive
```

---

## Use one company style

1. Create a profile and edit its colors, fonts and `brand`:
   ```bash
   atlas init-profile ./company-design.json --name company --extends yggdrasil
   ```
   The colors `path_1` to `path_4` are for the [paths](file-formats.md#paths) of a blueprint. In the new file they are `null`, which means those of the profile that you extend. Replace the ones that you want to choose. Atlas warns if one is hard to see on the paper, or hard to tell from another or from `danger`, but uses it.
2. **Copy** the file into each repository, for example to `design/company.json`. A path outside of the repository, such as `../company-design.json`, works on your machine but fails in CI, where only the repository is checked out.
3. Add `.atlas-design.json` to each repository:
   ```json
   {
     "schema_version": 2,
     "name": "payments-service",
     "extends": "design/company.json",
     "brand": { "label": "Payments", "subtitle": "Checkout and settlement" }
   }
   ```
4. Make the report, then check it. `check-style` does not look for the repository's profile, so name it:
   ```bash
   atlas . --out ./out
   atlas check-style ./out/report.html --design .atlas-design.json
   ```

To give the style to other tools, `atlas export-style --out ./style-kit --design ./company-design.json` writes CSS variables, a style guide and the full profile.

---

## Improve a diagram with an agent

Read the [privacy note](quickstart.md#3-get-a-real-architecture-diagram) first.

1. Run the agent, and keep the session file in the `--out` directory, so that the next run improves the last blueprint:
   ```bash
   atlas agent path/to/repo --out ./out --session-file ./out/session.json --target design-doc
   ```
2. Say what to change:
   ```bash
   atlas agent path/to/repo --out ./out --session-file ./out/session.json --feedback "Put storage and safety in one zone"
   ```
3. Read what the blueprint leaves out. The command prints the number of omissions; the list `omitted` in `out/atlas-arch.json` has each one with its reason. If one matters to your readers, ask for it with `--feedback`.
4. Copy `out/atlas-arch.json` to `.atlas-arch.json` in the repository. (`--write-blueprint` does this as part of a run, and replaces an existing file.)

---

## Rename areas and leave files out, without AI

1. Start a session. The command fails if the session file already exists.
   ```bash
   atlas session start path/to/repo --out ./out
   ```
2. Look up the names of the areas:
   ```bash
   atlas context path/to/repo
   ```
3. Change what you need. Replace `Shared files` and `Checkout` with names from your own list:
   ```bash
   atlas session refine ./out/atlas-session.json --out ./out --feedback "Clearer names" --rename "Shared files=Core utilities" --focus "Checkout" --exclude scripts/
   ```
   `--feedback` is required, but here it is **only a note** that says why. The other options make the changes.
4. Save the audience, target, scope and design into the repository as `.atlas-brief.json`:
   ```bash
   atlas session export ./out/atlas-session.json --repo path/to/repo
   ```
   Renames, the focus and excluded files stay in the session. For lasting names use [`.atlas-areas.json`](file-formats.md#areas-atlas-areasjson), and for a lasting focus use [`.atlas-story.json`](file-formats.md#story-atlas-storyjson).

---

## Import a Mermaid flowchart

1. Convert it. This replaces an existing `.atlas-arch.json`:
   ```bash
   atlas import-mermaid ./diagram.mmd --out path/to/repo/.atlas-arch.json
   ```
   Atlas decides whether it is an architecture or a flow. To choose yourself, add `--mode arch` or `--mode flow`.
2. **Connect the boxes to your code.** Mermaid does not say which code a box stands for, so `validate-arch --strict` reports `unmapped-area` until you do. List the area names:
   ```bash
   atlas context path/to/repo
   ```
   Then add an `area` to each box in `.atlas-arch.json`, and mark people and outside systems as `external`:
   ```json
   { "id": "U", "title": "User", "kind": "external", "badge": "EXT" },
   { "id": "C", "title": "Checkout", "area": "Checkout" }
   ```
3. Check it, and fix what is reported:
   ```bash
   atlas validate-arch path/to/repo --strict
   ```
4. Make the report:
   ```bash
   atlas path/to/repo --out ./out
   ```

A flow alone does not pass `--strict`, because no box stands for your large areas. Add architecture `nodes` as well.

---

## Check the blueprint in CI

Commit `.atlas-arch.json`, then save this as `.github/workflows/atlas.yml`. It uses no AI and needs no secrets.

```yaml
name: Atlas

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  atlas:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      # Replace main with a commit hash, so that an update of Atlas cannot surprise you.
      - name: Install Atlas
        run: pip install "git+https://github.com/akshaysh/Atlas.git@main"

      - name: Check the blueprint against the code
        run: atlas validate-arch . --strict

      - name: Make the report
        run: atlas . --out atlas-out --target design-doc

      - uses: actions/upload-artifact@v4
        with:
          name: atlas
          path: atlas-out
```

To check the style as well, add this step. Leave out `--design` if you have no `.atlas-design.json`.

```yaml
      - name: Check the style
        run: atlas check-style atlas-out/report.html --design .atlas-design.json
```

When the check fails, see [what each message means](file-formats.md#what-the-check-reports).
