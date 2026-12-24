---
name: repo-atlas
description: Generate and iteratively refine a question-driven repository architecture atlas (Architecture, Flow, Code Map, Areas, Health, Index) using a closed 4-question deterministic intake and declarative AtlasSession refinements.
---

# Repo Atlas — Local Agent Skill

Use this skill when the user wants to understand, map, document, or iteratively refine an architecture atlas for a Python repository using `repo-atlas`.

## Core Rules

1. **Closed deterministic intake only — never an open-ended interview.** Ask at most the 4 closed multiple-choice questions below (skipping any the user already specified, or using defaults if the user says "use defaults").
2. **Never edit generated `report.html` or `report.md` directly.** All user feedback must be applied declaratively via `repo-atlas session refine` (so the atlas stays grounded in live static AST analysis and survives code changes).
3. **Verify style compliance.** Always run `repo-atlas check-style <out>/report.html` after generating or refining and report any violations.
4. **Zero-network, deterministic engine.** `repo-atlas` runs offline with Python stdlib only; never invent imports, files, or fake step names that are not backed by the repository.

---

## Step 1 — Closed 4-Question Intake (Map 1:1 to CLI Flags)

If the user has not already chosen these, ask them concisely with defaults pre-selected:

1. **Audience (`--audience`):**
   - `architect` *(default)* — Full 6-tab atlas (`Architecture`, `Flow` | `Code Map`, `Areas`, `Health`, `Index`)
   - `executive` — High-level overview (`Architecture`, `Flow`, `Health`; hides `Code Map`, `Areas`, and `Index`)
   - `maintainer` — Full detail (module names, full import lists, health hotspots, searchable `Index`)
2. **Target (`--target`):**
   - `web` *(default)* — Interactive offline single-file `report.html`
   - `design-doc` — Intended for design docs / RFCs (Notion, Confluence, Google Docs)
   - `slides` — Intended for slide decks (16:9 presentation framing)
   - `agent` — Machine-friendly `report.md` (clean Mermaid) + `graph.json`
3. **Scope (`--scope`):**
   - `package` *(default)* — Main package only (excludes `tests/` and `docs/` from primary views)
   - `full-repo` — Includes `tests/` and `docs/` in Health, entrypoints, and Index
   - `area:<name>` — Focus on one specific area
4. **Design Profile (`--design`):**
   - Auto *(default: repo's `.atlas-design.json`, else `yggdrasil`)*
   - Or a named preset (`yggdrasil`, `parchment`, `claude-editorial`, `cool-editorial`) or path to a company profile JSON.

---

## Step 2 — Generate Initial Atlas (`session start`)

Run `repo-atlas` via Python (ensure `src` is on `PYTHONPATH` if running from a source checkout):

```powershell
python -B -m repo_atlas session start "<target_repo>" `
  --out "<out_dir>" `
  --session-file "<out_dir>/atlas-session.json" `
  --audience <audience> `
  --target <target> `
  --scope <scope> `
  [--design <preset_or_path>]
```

Then verify style compliance:

```powershell
python -B -m repo_atlas check-style "<out_dir>/report.html" [--design <preset_or_path>]
```

Present clickable links to `<out_dir>/report.html` and `<out_dir>/report.md`, and summarize the single-line facts (areas, files, lines, tangles).

---

## Step 3 — Iterate on User Feedback (`session refine`)

When the user gives feedback (e.g., *"make this executive"*, *"hide `docs/`"*, *"rename `Other` to `Core models`"*, *"focus on `Run loop`"*), translate it into declarative flags on the existing session — never patch the HTML:

```powershell
python -B -m repo_atlas session refine "<out_dir>/atlas-session.json" `
  --feedback "<short summary of user feedback>" `
  --out "<out_dir>" `
  [--audience <audience>] `
  [--target <target>] `
  [--scope <scope>] `
  [--design <preset_or_path>] `
  [--exclude <path>] `
  [--rename "<OldArea>=<NewArea>"] `
  [--focus "<AreaName>"]
```

Re-run `check-style` after each refinement and report the new revision (`rev-2`, `rev-3`, …).

---

## Step 4 — Promote Approved Refinements (`session export`)

Once the user is satisfied and wants future runs (or CI/SDLC pipelines) to remember the brief/story automatically, export the finalized config into the target repo:

```powershell
python -B -m repo_atlas session export "<out_dir>/atlas-session.json" --repo "<target_repo>"
```

This writes `.atlas-brief.json` (and `.atlas-story.json` if story overrides were set) cleanly into the repository.
