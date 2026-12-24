# The logo in code

Notes for developers of Atlas. Reports do not use this logo yet. [Which file to use elsewhere](README.md)

The same shapes ship with the package as `src/repo_atlas/assets/logo.json`, so generated pages need no file from `docs/`. Each part names a profile variable, as the icons do, so the logo follows the active profile. The layers use `--rule` there, a little quieter than the slate in the files here.

| Key | Use |
|---|---|
| `mark` | 32px and larger |
| `mark_small` | under 32px |
| `mark_one_ink` | one color |
| `wordmark` | the name; its `means` field says where the mark goes |

```python
from repo_atlas.output.assets import read_asset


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

To put it in the report, replace `{_MARK}` in the top bar in `html_report.py` with `{logo_html()}`. Keep the class name `logo`: the `mark` class has its own fill and stroke rules.

For the browser tab, a report must stay one self-contained file, so embed the icon rather than linking to it:

```python
import base64
from pathlib import Path

svg = Path("docs/logo/atlas-mark-small.svg").read_bytes()
favicon = ('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,'
           + base64.b64encode(svg).decode() + '">')
```

An installed package has no `docs/` folder. To ship the tab icon, build the SVG from `mark_small` with fixed colors, because a tab icon can't read the page's variables.
