# Atlas logo

A network of modules in the shape of an A, laid over three layers. The green dot is where you start reading.

## Which file to use

| Where | File |
|---|---|
| README, docs, slides on a light page | `atlas-logo-light.svg` |
| README, docs, slides on a dark page | `atlas-logo-dark.svg` |
| Word, Google Docs, anything that rejects SVG | the `.png` with the same name |
| No room for the name, 32px or larger | `atlas-mark-light.svg`, `atlas-mark-dark.svg` |
| Under 32px: browser tab, report top bar | `atlas-mark-small.svg` |
| One color only | `atlas-logo-one-ink.svg`, `atlas-mark-one-ink.svg` |

"Light" and "dark" name the page behind the logo. All backgrounds are transparent. The name is set in Jost Medium and drawn as outlines, so no font is needed.

`atlas-mark-small.svg` leaves out the layers, which blur at small sizes. It follows the reader's light or dark setting by itself.

The one-ink files use `currentColor`. Pasted inline they take the text color. Loaded with `<img>` they are always black.

## In Markdown

For the top of the main `README.md`, in place of the `# Atlas` heading:

```html
<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/atlas-logo-dark.svg">
    <img src="docs/logo/atlas-logo-light.svg" alt="Atlas" width="296">
  </picture>
</h1>
```

From a file inside `docs/`, use `logo/...` in place of `docs/logo/...`. PyPI doesn't resolve relative paths, so use full `https://raw.githubusercontent.com/...` addresses if the package is published there.

## Rules

- Leave clear space of a quarter of the mark's height on every side.
- Don't stretch it, outline it, or add a shadow.
- Don't use the full mark under 32px. Use the small one.
- Don't color the parts by hand. Pick a file, or let the profile do it.
- In a report about someone else's code, keep it to the top bar. The project's own name is the title.

To put the logo into generated reports, see the [notes for developers](DEVELOPING.md).
