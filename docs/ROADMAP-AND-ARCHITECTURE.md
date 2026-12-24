<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Atlas — Roadmap & Delivery Status

Current implementation status and planned future extensions for **Atlas**.

---

## Delivered Milestones (`SPEC-ATLAS-01` through `SPEC-ATLAS-10`)

| Milestone | Status | Delivered Capabilities |
| --- | :---: | --- |
| **Core AST & Mermaid (`SPEC-ATLAS-01`)** | Done | Stdlib Python AST analyzer (`RepoGraph`), cycle detection, entrypoint/flow tracing, clean Mermaid (`report.md`), and offline HTML viewer. |
| **Design Language & Linter (`SPEC-ATLAS-02`–`05`)** | Done | Semantic `DesignProfile` schema (`yggdrasil`, `parchment`, `claude-editorial`, `cool-editorial`), partial `extends` inheritance, `.gitignore` filtering, `export-style`, `check-style`, and layered System Map. |
| **Question-Driven Atlas & Sessions (`SPEC-ATLAS-06`)** | Done | Module docstring extraction, closed 4-field `AtlasBrief` (`audience`, `target`, `scope`, `design`) with `json_schema()`, declarative `AtlasSession` (`start`/`refine`/`export`), pure in-memory `build_atlas()`, and local agent `SKILL.md`. |
| **Editorial Architecture & Flow (`SPEC-ATLAS-07`)** | Done | Unified quiet 52px top bar, 6 question-driven tabs (`Architecture`, `Flow` \| `Code Map`, `Areas`, `Health`, `Index`), dotted-grid responsive SVGs (`max-height: 74vh`), decision-diamond flowcharts, `.atlas-arch.json` blueprints, and executive audience filtering. |
| **Mythology, Layout Polish & Gates (`SPEC-ATLAS-08`)** | Done | `atlas` CLI alias, **Calypso** (`calypso.py`, `build_llm_context`), **Dione** (`dione.py`, `validate_arch_spec --strict` with AST grounding & density/column warnings), **Maia** (`maia.py`), smart Foundations cap for dense repos, and word-boundary truncation. |
| **Static Work Exports & Mermaid Import (`SPEC-ATLAS-09`)** | Done | Resolved-token standalone `architecture.svg` / `flowchart.svg` and 2× retina PNG/JPEG export (`design-doc` `1200px`, `slides` `1600×900` light mode) via local Edge/Chrome (`export-images`), plus `import-mermaid`. |
| **Standalone Dual-Backend Agent (`SPEC-ATLAS-10`)** | Done | **Hesperia** (`hesperia/`): secret-redacted `read_repo_file`, `AtlasToolset`, `run_atlas_agent` self-repair loop, local Claude/Codex subscription CLI backends (stripping metered API keys), atomic `LocalDirPublisher` / `InMemoryPublisher`, optional lazy-imported AWS Strands + `BedrockModel` IAM backend, and `agentcore_handler`. |

---

## Planned Future Extensions

1. **Additional Language Analyzers:** Add TypeScript/JavaScript, Java, and Go static scanners behind the existing language-agnostic `RepoGraph` contract without changing **Dione**, **Maia**, or **Hesperia**.
2. **Cloud & SDLC Publishers:** Add optional `S3Publisher`, Confluence/Notion page publisher, and GitHub/GitLab PR comment publisher (tested offline with Moto `@mock_aws`).
3. **MCP Server Bridge:** Expose `AtlasToolset` over a thin stdlib MCP server for direct registration behind Amazon Bedrock AgentCore Gateway and MCP-native IDEs.
4. **Live Browser E2E Suite:** Optional Playwright/headless-Edge interaction suite covering card navigation, keyboard shortcuts, and Index filtering across narrow viewports.
