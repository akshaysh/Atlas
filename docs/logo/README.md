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

## In code

The same shapes ship with the package as `src/repo_atlas/assets/logo.json`, so generated pages need no file from `docs/`. Each part names a profile variable, as the icons do, so the logo follows the active profile. The layers use `--rule` there, a little quieter than the slate in the files here.

| Key | Use |
|---|---|
| `mark` | 32px and larger |
| `mark_small` | under 32px |
| `mark_one_ink` | one color |
| `wordmark` | the name; its `means` field says where the mark goes |

```python
from repo_atlas.assets import read_asset


def logo_html(name: str = "mark_small", size: int = 20) -> str:
    """The Atlas mark as inline SVG, colored by the active profile."""
    mark = read_asset("logo.json")[name]
    parts = "".join(
        f'<path style="fill: {_fill(part["color"])}" fill-rule="evenodd" d="{part["d"]}"/>'
        for part in mark["parts"])
    return (f'<svg class="logo" width="{size}" height="{size}" '
            f'viewBox="{mark["view_box"]}" aria-hidden="true">{parts}</svg>')


def _fill(color: str) -> str:
    return f"var({color})" if color.startswith("--") else color
```

To put it in the report, replace `{_MARK}` in the top bar in `render.py` with `{logo_html()}`. Keep the class name `logo`: the `mark` class has its own fill and stroke rules.

For the browser tab, a report must stay one self-contained file, so embed the icon rather than linking to it:

```python
import base64
from pathlib import Path

svg = Path("docs/logo/atlas-mark-small.svg").read_bytes()
favicon = ('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,'
           + base64.b64encode(svg).decode() + '">')
```

An installed package has no `docs/` folder. To ship the tab icon, build the SVG from `mark_small` with fixed colors, because a tab icon can't read the page's variables.

## Rules

- Leave clear space of a quarter of the mark's height on every side.
- Don't stretch it, outline it, or add a shadow.
- Don't use the full mark under 32px. Use the small one.
- Don't color the parts by hand. Pick a file, or let the profile do it.
- In a report about someone else's code, keep it to the top bar. The project's own name is the title.
