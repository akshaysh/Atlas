<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../docs/logo/atlas-logo-dark.svg">
    <img src="../docs/logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Atlas Examples

Output of Atlas, each sample in its own folder.

| Sample | What it shows | Files |
| --- | --- | --- |
| [atlas](atlas/) | This repository, with its [blueprint](../.atlas-arch.json) | Architecture ([PNG](atlas/architecture.png), [SVG](atlas/architecture.svg)), flow ([PNG](atlas/flowchart.png), [SVG](atlas/flowchart.svg)), detail chart ([PNG](atlas/flowchart-2.png), [SVG](atlas/flowchart-2.svg)) |
| [atlas-no-blueprint](atlas-no-blueprint/) | The same code without a blueprint or named areas | Architecture ([PNG](atlas-no-blueprint/architecture.png), [SVG](atlas-no-blueprint/architecture.svg)) |

## Atlas, with its blueprint

You can make this sample yourself, without AI. From the top of this repository:

```bash
atlas . --target design-doc
```

![The architecture of Atlas](atlas/architecture.png)

![What happens when you run atlas agent](atlas/flowchart.png)

The step marked "See chart 2" has a detail chart:

![Chart 2, the detail chart of the flow](atlas/flowchart-2.png)

## Atlas, without a blueprint

What you get from imports alone:

![Eight boxes joined by import counts](atlas-no-blueprint/architecture.png)

## Adding a new sample

1. Generate artifacts into a temporary directory outside the repo (or into `atlas-out/`, the default, which Git ignores):

   ```bash
   atlas agent path/to/repo --backend claude-cli --target design-doc
   ```

2. Verify style compliance:

   ```bash
   atlas check-style ./atlas-out/report.html
   ```

3. Create a subfolder `examples/<sample-name>/` and copy only sanitized, shareable outputs (such as `architecture.png`, `architecture.svg`, `flowchart.png`, `flowchart.svg`, and optionally a sanitized `.atlas-design.json`).
   - Do not commit session files: they contain the absolute path of the repository on your machine.
4. Add a row for the new sample to the catalog table above.
