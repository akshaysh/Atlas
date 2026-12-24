<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Using Atlas

This guide goes from a first report to diagrams that stay correct. If you have not installed Atlas yet, start with the [Quickstart](quickstart.md).

- [How it works in one minute](#how-it-works-in-one-minute)
- [Which command do I need?](#which-command-do-i-need)
- [Step 1: Look at the code](#step-1-look-at-the-code)
- [Step 2: Give the areas good names](#step-2-give-the-areas-good-names)
- [Step 3: Add a blueprint](#step-3-add-a-blueprint)
- [Step 4: Share the result](#step-4-share-the-result)
- [Step 5: Keep it up to date](#step-5-keep-it-up-to-date)
- [Common questions](#common-questions)

## How it works in one minute

| Word | Meaning |
| --- | --- |
| **Area** | A named group of files, such as "Payments". Atlas makes areas from your folders, or you name them. |
| **Blueprint** | `.atlas-arch.json`: the boxes, arrows and steps of the diagrams. You or an AI agent writes it. |
| **Report** | `report.html`: what Atlas makes from your code and the blueprint. Never edit it by hand. |
| **Design profile** | The colors and fonts. Everyone who uses the same profile gets the same style. |
| **Session** | A file that remembers your choices and feedback between runs. |

Your code and the small JSON files are the source. The report is a result that you can make again at any time.

## Which command do I need?

| I want to | Command |
| --- | --- |
| Make or refresh a report | `atlas <repo> --out <dir>` |
| Have AI write or improve the blueprint | `atlas agent <repo> --out <dir>` |
| See the facts and area names for a blueprint | `atlas context <repo>` |
| Check a blueprint against the code | `atlas validate-arch <repo> --strict` |
| Make only the images | `atlas export-images <repo> --out <dir>` |
| Turn a Mermaid flowchart into a blueprint | `atlas import-mermaid <file>` |
| Rename areas or leave files out, without AI | `atlas session start`, then `refine` |
| Set up a company style | `atlas init-profile <file>` |
| Check a report against a style | `atlas check-style <file>` |
| Find overlaps, tangled arrows and text that is cut off or too small | `atlas check-layout <file>` |
| See what a change does to the architecture | `atlas diff <repo> <base_ref>` |

Only `atlas agent` uses AI. Every other command runs on your machine and gives the same result for the same code and commit.

## Step 1: Look at the code

```bash
atlas path/to/repo --out ./atlas-out
```

Open `atlas-out/report.html`. Each tab answers one question:

| Tab | Question | Look for |
| --- | --- | --- |
| **Architecture** | What are the main parts? | The green box is the core. Dashed boxes are outside the repository. |
| **Flow** | What happens when it runs? | Diamonds are decisions. Red ovals are where it stops early. If the blueprint names paths, each has its own color and line. A box with "See chart N" is a link to more detail below. |
| **Code Map** | How does the code depend on itself? | Areas at the bottom are used by most others. "Tangled" areas import each other. |
| **Areas** | What is in this part, and who uses it? | Choose an area, or click a box in another tab. |
| **Health** | What needs attention? | Import cycles, unreadable files, large files, and files nothing seems to import. |
| **Index** | Where is this file? | Search by path, area or description. |

"Apparently unused" is a hint, not proof. Atlas reads imports, so it cannot see a module that is loaded by name while the program runs.

## Step 2: Give the areas good names

Atlas names areas after folders. If you see names such as "Shared files", list the areas yourself in `.atlas-areas.json` at the top of your repository:

```json
{
  "scope": "shop",
  "areas": [
    { "name": "Website", "paths": ["app.py"] },
    { "name": "Checkout", "paths": ["checkout/"] },
    { "name": "Database", "paths": ["db/", "settings.py"], "foundation": true }
  ]
}
```

Do this **before** writing a blueprint, because the blueprint refers to areas by name. [All rules for this file](file-formats.md#areas-atlas-areasjson)

## Step 3: Add a blueprint

Choose one way:

**Let an agent write it.** Read the [privacy note](quickstart.md#3-get-a-real-architecture-diagram) first.

```bash
atlas agent path/to/repo --out ./atlas-out --session-file ./atlas-out/session.json
```

Run it again with `--feedback "..."` until you are happy. Good feedback names a part and what is wrong: "The email service is outside our system" works better than "make it nicer". Then copy `atlas-out/atlas-arch.json` to `.atlas-arch.json` in the repository.

The agent has to say how an approval can be skipped, what happens when a step fails, and [what it left out](file-formats.md#what-is-left-out). Otherwise its blueprint goes back for repair, and the run fails if no round gets it right. Read the list `omitted`: the check sees that a reason is given, not that it is true.

It also has to be readable. If the text of a figure is too small or its arrows cross too often, the agent is asked to move a path into a detail chart, and not to drop it. If that does not work in the rounds that it has, you get the best blueprint, with a notice that names the figure. [What to do then](troubleshooting.md#check-layout-reports-small-text-or-many-crossings)

**Write it yourself.** Start from the [example](file-formats.md#blueprint-atlas-archjson). `atlas context path/to/repo` lists the area names to use.

**Start from a Mermaid flowchart.** See [Import a Mermaid flowchart](how-to-guides.md#import-a-mermaid-flowchart).

If the flow has more than about 16 boxes, name its [paths](file-formats.md#paths) and move busy steps into [detail charts](file-formats.md#detail-charts). In the report, point at a box to see only its arrows.

Then check it:

```bash
atlas validate-arch path/to/repo --strict
```

To check that the figures can be read as well, make them and run `atlas check-layout <file> --strict` on each.

Fix what they report before you share the diagram. [What the messages mean](file-formats.md#what-the-check-reports)

An agent's blueprint can pass every check and still tell the wrong story. The check compares areas and imports with the code; it cannot know what you meant. Have someone who knows the system read the diagram.

## Step 4: Share the result

| For | Do this |
| --- | --- |
| A colleague | Send `report.html`. It is one file and needs no internet. |
| A design doc or wiki | Add `--target design-doc`, then insert `architecture.png`, `flowchart.png` and, if the blueprint has detail charts, `flowchart-2.png` and so on |
| Slides | Add `--target slides` for 16:9 images |
| Leadership | Add `--audience executive` to show only Architecture, Flow and Health |
| A coding agent | Give it `report.md` |

Each image also says what it leaves out, which approvals can be bypassed, who wrote the blueprint, and for which commit it was made. So it can stand alone in a document. [What the notes mean](file-formats.md#what-stands-with-a-diagram)

The report shows file names, area names and first lines of docstrings. Look through it before you send it outside your company.

## Step 5: Keep it up to date

Commit the small JSON files, and leave the results out of Git:

| Commit | Do not commit |
| --- | --- |
| `.atlas-arch.json` | The `--out` directory |
| `.atlas-areas.json` | Session files, which contain the full path of the repository on your machine |
| `.atlas-design.json`, if you have your own style | |

Then let CI run `atlas validate-arch . --strict` for every pull request. It fails when the blueprint names an area that is gone, leaves out a large new one, or draws an arrow that no import backs up. [Copy the workflow](how-to-guides.md#check-the-blueprint-in-ci)

When it fails after a change to the code:

1. Read which box or arrow it names.
2. Correct `.atlas-arch.json`, or run `atlas agent` with feedback.
3. Commit the blueprint in the same pull request as the code.

## Common questions

**Does Atlas run my code?** No. It only reads the files.

**Does it send my code anywhere?** Only `atlas agent` does, to the model provider that you choose.

**The Architecture tab shows only a few boxes.** There is no blueprint yet. See [Step 3](#step-3-add-a-blueprint).

**I ran the agent, but plain `atlas` still shows the simple diagram.** The agent writes its blueprint to the `--out` directory. Copy it to `.atlas-arch.json` in the repository.

**`session refine --feedback` changed nothing.** Without an agent, feedback is only a note in the session. Use options such as `--rename` or `--focus`, or give the feedback to `atlas agent`.

**Can I use it for JavaScript, Go or Java?** Not yet. See the [roadmap](roadmap.md).

More problems and fixes are in [Troubleshooting](troubleshooting.md).
