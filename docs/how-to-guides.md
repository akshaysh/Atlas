<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# How-To Guides

Goal-oriented procedures for common Atlas workflows.

---

## Standardize diagrams with a design profile

Use a shared company profile so every repository and AI-generated diagram uses the same visual family.

1. Create a starter profile file:
   ```bash
   atlas init-profile ./company-design.json --name company-standard --extends yggdrasil
   ```
2. Edit `./company-design.json` to customize your light/dark accent colors, typography, and `brand.label` / `brand.subtitle`.
3. In any project repository, create `.atlas-design.json` that inherits the company profile:
   ```json
   {
     "schema_version": 2,
     "name": "payments-service",
     "extends": "../company-design.json",
     "brand": {
       "label": "Payments Service",
       "subtitle": "Checkout ledger and settlement API"
     }
   }
   ```
4. Export a model-agnostic style kit (`tokens.css`, `STYLE-GUIDE.md`, `profile.json`) so other tools or agents follow the same tokens:
   ```bash
   atlas export-style --out ./style-kit --design ./company-design.json
   ```
5. Audit any HTML, SVG, or CSS artifact against the profile:
   ```bash
   atlas check-style ./artifact.html --design ./company-design.json
   ```

---

## Export 2× PNG and SVG figures for design docs or slides

Atlas sizes figures specifically for document columns (`1200px` wide) or presentation decks (`1600×900`, `16:9`) in light mode by default.

1. Generate standalone figures alongside the HTML report:
   ```bash
   atlas path/to/repo --out ./doc-out --target design-doc
   ```
   Or export figures only:
   ```bash
   atlas export-images path/to/repo --out ./slides-out --target slides --format png
   ```
2. Insert `architecture.png` and `flowchart.png` into Confluence, Notion, Google Docs, or PowerPoint, or embed `architecture.svg` and `flowchart.svg` directly in Markdown/HTML.
3. *(Optional)* Export dark-theme figures with `--theme dark`.

> **Note:** PNG rasterization uses locally installed Microsoft Edge or Google Chrome (no extra Python packages). If no browser is installed, Atlas writes the standalone `.svg` files and prints a non-fatal notice.

---

## Tailor output for executive vs. developer audiences

Use `--audience` (or `.atlas-brief.json`) to control tab visibility and detail density:

- **Executive / leadership** (`Architecture`, `Flow`, and `Health` only—no developer code noise):
  ```bash
  atlas path/to/repo --out ./exec-out --audience executive --target design-doc
  ```
- **Architect** *(default)* — all 6 tabs (`Architecture`, `Flow`, `Code Map`, `Areas`, `Health`, `Index`):
  ```bash
  atlas path/to/repo --out ./arch-out --audience architect
  ```
- **Maintainer** — all 6 tabs with full module names and import lists:
  ```bash
  atlas path/to/repo --out ./maint-out --audience maintainer --scope full-repo
  ```

---

## Iterate on diagrams with sessions

Use a session file to refine framing, audience, exclusions, area names, or architecture feedback without ever hand-editing `report.html`.

### With the standalone agent (`atlas agent`)
1. Run an initial session:
   ```bash
   atlas agent path/to/repo --out ./out --session-file ./out/session.json --target design-doc
   ```
2. Iterate with natural-language feedback:
   ```bash
   atlas agent path/to/repo --out ./out --session-file ./out/session.json \
     --feedback "Group storage and safety into one zone and emphasize the approval gate"
   ```
3. When satisfied, pass `--write-blueprint` to save `.atlas-arch.json` into the repository, or export brief settings with `atlas session export`.

### Without an LLM (`atlas session`)
1. Start a deterministic session:
   ```bash
   atlas session start path/to/repo --out ./out --session-file ./out/session.json
   ```
2. Apply declarative refinements:
   ```bash
   atlas session refine ./out/session.json \
     --feedback "Focus on core orchestration" \
     --audience executive \
     --rename "Other=Core utilities" \
     --out ./out
   ```
3. Promote the finalized settings into the repository (`.atlas-brief.json`):
   ```bash
   atlas session export ./out/session.json --repo path/to/repo
   ```

---

## Import an existing Mermaid flowchart into Atlas

Convert a standard Mermaid `flowchart LR` or `flowchart TD` diagram into a validated `.atlas-arch.json` so it renders in your design profile:

1. Convert the Mermaid file:
   ```bash
   atlas import-mermaid ./existing-diagram.mmd --out path/to/repo/.atlas-arch.json --mode auto
   ```
   Use `--mode arch` to force an architecture blueprint or `--mode flow` to force a flowchart.
2. Validate the imported blueprint against the repository's AST:
   ```bash
   atlas validate-arch path/to/repo --strict
   ```
3. Render the updated atlas:
   ```bash
   atlas path/to/repo --out ./out --target design-doc
   ```

---

## Add a zero-LLM architecture drift gate to CI

Once `.atlas-arch.json` (and optionally `.atlas-brief.json` and `.atlas-design.json`) is committed to a repository, CI can verify that refactoring has not broken architecture links or brand compliance without calling any LLM:

```bash
# 1. Fail CI if the blueprint no longer matches the code, such as after an area was renamed
atlas validate-arch . --strict

# 2. Rebuild deterministic HTML, Mermaid, and SVG figures
atlas . --out ./dist/atlas --target design-doc

# 3. Fail CI if the rendered HTML violates the design profile.
# Leave out --design if the repository has no .atlas-design.json.
atlas check-style ./dist/atlas/report.html --design .atlas-design.json
```
