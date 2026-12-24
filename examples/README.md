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
| [atlas](atlas/) | This repository, with its [blueprint](../.atlas-arch.json) | Architecture ([PNG](atlas/architecture.png), [SVG](atlas/architecture.svg)), flow ([PNG](atlas/flowchart.png), [SVG](atlas/flowchart.svg)) |
| [atlas-no-blueprint](atlas-no-blueprint/) | The same code without a blueprint or named areas | Architecture ([PNG](atlas-no-blueprint/architecture.png), [SVG](atlas-no-blueprint/architecture.svg)) |

## Atlas, with its blueprint

You can make this sample yourself, without AI. From the top of this repository:

```bash
atlas . --out ./atlas-out --target design-doc
```

![The architecture of Atlas](atlas/architecture.png)

![What happens when you run atlas agent](atlas/flowchart.png)

## Atlas, without a blueprint

What you get from imports alone:

![Three boxes joined by import counts](atlas-no-blueprint/architecture.png)

## Adding a new sample

1. Generate artifacts into a temporary directory outside the repo (or into a gitignored `demo-*` folder):

   ```bash
   atlas agent path/to/repo --out ./demo-sample --backend claude-cli --target design-doc
   ```

2. Verify style compliance:

   ```bash
   atlas check-style ./demo-sample/report.html
   ```

3. Create a subfolder `examples/<sample-name>/` and copy only sanitized, shareable outputs (such as `architecture.png`, `architecture.svg`, `flowchart.png`, `flowchart.svg`, and optionally a sanitized `.atlas-design.json`).
   - Do not commit session files: they contain the absolute path of the repository on your machine.
4. Add a row for the new sample to the catalog table above.
