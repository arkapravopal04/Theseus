# theseus

[![PyPI](https://img.shields.io/pypi/v/theseus-cad)](https://pypi.org/project/theseus-cad/)
[![Python](https://img.shields.io/pypi/pyversions/theseus-cad)](https://pypi.org/project/theseus-cad/)
[![Tests](https://github.com/arkapravopal04/Theseus/actions/workflows/test.yml/badge.svg)](https://github.com/arkapravopal04/Theseus/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/arkapravopal04/Theseus/blob/main/LICENSE)

See exactly what changed in a CAD file — which hole grew, which wall moved, and by how much,
down to a thousandth of a millimetre — without opening CAD software. `theseus` compares two versions of a STEP, IGES,
BREP, STL, 3MF, OBJ, PLY, OFF or GLB file geometrically, and reports every difference with
its location and size, down to the precision the files themselves can represent. Drop two files
into a browser window, run it from `git diff` on any git host, or let it comment on every pull
request that touches a CAD file. Everything runs on your own machine or CI runner; your geometry
is never sent to an outside service.

| Before | After | What changed |
|:-:|:-:|:-:|
| ![Before](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-before.png) | ![After](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-after.png) | ![Difference](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-diff.png) |

```
$ theseus compare bracket@v1.step bracket@v2.step
bracket@v2.step: 1 change — hole moved 0.5 mm in +X: (50, 25) → (50.5, 25)

$ theseus compare cage@v1.step cage@v2.step
cage@v2.step: 1 change — slot got 3 mm narrower (46 → 43 mm) — volume +4.0%
```

Results read the way you'd say them: "through hole at (50, 25) got wider: Ø8 → Ø10 mm",
"part got 30 mm longer in X (200 → 230 mm)", "fillet radius 3 → 5 mm on the edge at (100, 50)".
Add `--technical` for the face-level wording instead (`plane y = 23.000 → 21.500 — -1.500 mm`).

That hole moved 0.5 mm without changing the part's volume or bounding box — a numbers-only
diff would call it unchanged. A **1 µm** change is still unmissable, with a zoomed detail:

![A 1 µm face offset, shown as a deviation map with a zoomed detail](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-micro.png)

Every PR comment starts with a summary of what changed, then one expandable section per file:

| File | Result | What changed |
|---|---|---|
| `bracket.step` | **changed** | 1 change — hole moved 0.5 mm in +X: (50, 25) → (50.5, 25) |
| `cage.step` | **changed** | 1 change — slot got 3 mm narrower (46 → 43 mm) — volume +4.0% |
| `mount.step` | moved | part moved 5 mm in +X; shape unchanged |
| `arm-left.step` | **mirrored** | mirror image through z = 0 (opposite hand); shape otherwise identical |
| `plate.step` | tiny change | part got 0.001 mm longer in X (200 → 200.001 mm) (under 0.01 mm) |
| `housing.step` | identical | identical (re-export) |

When a file has several changes, the summary names the most important ones first (a hole before
the part's overall size) and counts the rest: `2 changes — through hole at (50, 25) got wider:
Ø8 → Ø10 mm; part got 30 mm longer in X (100 → 130 mm) — volume +30%`.

On your own machine (`theseus compare`, `theseus diff`, `theseus app`) each file also gets an
interactive 3D viewer — rotate, switch between before / after / overlay / difference, slice with
a section plane, measure, and click a finding to fly to it; `theseus compare --views` and
`theseus diff --views` add a sheet of standard views. In a PR comment the viewer is in the
workflow run's download.

## Get started

theseus works the way you already work. Install it once, then run:

```bash
theseus setup
```

It finds what you have (a git repo, GitHub, and AI tools like Claude, Cursor, VS Code and Codex), asks once for each,
and sets it up; `theseus doctor` checks it all later. Or pick one by hand:

| You have… | Run | You get |
|---|---|---|
| two files | `theseus app` (or `theseus compare old.step new.step`) | a report in your browser |
| a git repo, on any host | `theseus setup git` | `git diff` shows CAD changes as readable text |
| a GitHub repo | `theseus setup github` | a report comment on every pull request |
| an AI agent that edits CAD | `theseus mcp` ([set up once](https://github.com/arkapravopal04/Theseus#4-ai-agents-claude-code-and-other-mcp-clients)) | the agent can check what it changed |

### Install (once)

**Windows, no terminal:** download
**[Theseus-Setup.exe](https://github.com/arkapravopal04/Theseus/releases/latest/download/Theseus-Setup.exe)**
and double-click it. It's a normal installer: no admin rights, no Python to set up first. It
downloads theseus and everything it needs (about 1.4 GB, a few minutes), puts **Theseus** in the
Start menu, and can connect your AI apps (Claude, Cursor, VS Code, …) if you leave that box ticked.
Opening Theseus shows a page in your browser where you drop the old and the new file.

**Windows will warn you, and that's expected.** Theseus is new and the installer isn't code-signed
yet, so Windows doesn't recognise it. Two screens may appear:

1. **Your browser blocks the download** ("isn't commonly downloaded"). In Edge: click **…** next to
   the download → **Keep** → **Show more** → **Keep anyway**. In Chrome: click **Keep**.
2. **"Windows protected your PC"** when you open it. Click **More info**, then **Run anyway**.

Rather not click past warnings? The one-command install below never shows them.
([Code signing policy](https://github.com/arkapravopal04/Theseus/blob/main/CODE_SIGNING_POLICY.md))

To remove Theseus, use *Settings → Apps* like any other program; your AI apps' settings are put
back the way they were.

**One command** (Windows PowerShell, or a macOS/Linux terminal). These install
[uv](https://docs.astral.sh/uv/) if you don't have it, then theseus with its own Python:

```powershell
irm https://github.com/arkapravopal04/Theseus/releases/latest/download/install.ps1 | iex
```

```bash
curl -LsSf https://github.com/arkapravopal04/Theseus/releases/latest/download/install.sh | sh
```

**With pipx.** theseus runs on Windows, macOS and Linux with Python 3.11 or newer. If you don't have Python,
get it from [python.org](https://www.python.org/downloads/) (on Windows, tick "Add python.exe
to PATH"), then (on macOS and Linux, type `python3` instead of `python`):

```bash
python -m pip install --user pipx
python -m pipx ensurepath
```

Open a new terminal (so the PATH change takes effect), then:

```bash
pipx install theseus-cad
```

[`pipx`](https://pipx.pypa.io) puts the `theseus` command on your PATH in its own environment, so
it can't clash with anything else. `uv tool install theseus-cad` does the same, and plain
`pip install theseus-cad` works too. For the latest unreleased code, install straight from GitHub:
`pipx install git+https://github.com/arkapravopal04/theseus.git`.
The download is large (~1.4 GB, mostly the OpenCascade geometry kernel and the VTK renderer).

### Update

Run `theseus --version` to see what you have, then the line that matches how you installed it:

| You installed with | Update with |
|---|---|
| `Theseus-Setup.exe` | download and run the newest `Theseus-Setup.exe`: it updates in place |
| the one-command install, or `uv tool` | `uv tool upgrade theseus-cad` |
| `pipx`, from GitHub | `pipx install --force git+https://github.com/arkapravopal04/theseus.git` |
| `pip`, from GitHub | `python -m pip install --upgrade git+https://github.com/arkapravopal04/theseus.git` |
| `pipx` or `pip`, from PyPI | `pipx upgrade theseus-cad` or `python -m pip install --upgrade theseus-cad` |
| a clone of this repo | `git pull`, then `python -m pip install -e .` |
| the GitHub Action, `@v1` | nothing: `@v1` follows the latest 1.x release |

**If `theseus --version` says 0.1.0** (the package was called `theseus` back then), remove it first
with `python -m pip uninstall theseus`, then install as above. Otherwise the old package stays
installed alongside the new one, and its leftover files with it.

### 1. Compare two files (no git needed)

```bash
theseus app
```

A page opens in your browser: drop the old and the new version of a part and you get the
report — summary, every difference with its location and size, before/after/difference
images, and an interactive 3D view. It all runs on your computer; the files are deleted as soon
as they've been compared and nothing is uploaded anywhere.

![The drag-and-drop page](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-app.png)

From a terminal, `theseus compare old.step new.step` does the same and opens the report
directly. Add `--out FOLDER` to keep the report (it's a folder with `report.html` and its
images, so you can zip it and send it to someone who doesn't have theseus).

![The report page](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/example-report.png)

### 2. Your git repository (GitLab, Bitbucket, your own server, offline)

Inside the repository:

```bash
theseus setup git
```

From then on, plain `git diff`, `git log -p` and git GUIs show CAD files as text — every face
with its dimensions — instead of thousands of lines of STEP entity numbers or "binary files
differ". A 2 µm bigger hole is one changed line:

```diff
 holes: 1
-  through hole Ø8 at (50, 25)
+  through hole Ø8.002 at (50, 25)
 faces:
-  cylinder along Z Ø8 at (50, 25)
+  cylinder along Z Ø8.002 at (50, 25)
   plane x = 0
```

Using Git LFS for CAD files? It works with LFS: the files stay in LFS, and `setup git` puts its
lines after the LFS ones in `.gitattributes` so git diff still shows them as text. If you
`git lfs track` more CAD types later, run `theseus setup git` again; `theseus setup git --check`
tells you whether the repo is wired up and working. A big file can take a few seconds the first
time: git shows "theseus: reading part.step..." while it waits, and remembers the result after
that (if git has a user.name/user.email). After upgrading theseus, run `theseus setup git` once
more so git stops reusing results from the old version.

Commit the `.gitattributes` file it writes so the rest of the team gets it too (each person runs
`theseus setup git` once). For the full visual report on everything you've changed:

```bash
theseus diff
```

That compares this branch, uncommitted edits and newly exported files that aren't added yet
against where the branch started, and opens one report. `theseus diff v1.0 v2.0` compares any
two revisions.

### 3. GitHub pull requests

Inside the repository:

```bash
theseus setup github
```

That writes `.github/workflows/theseus.yml`; commit and push it. Every pull request that changes
a CAD file then gets one report comment, updated in place on each push. Without theseus
installed, you can paste the same file yourself:

```yaml
# Posts a theseus report on every pull request that changes a CAD file: what changed, where,
# and by how much, with before/after/difference images. Written by `theseus setup github`.
name: theseus
on:
  pull_request:
    # Path filters are case-sensitive; [sS]-style classes match PART.STEP and part.step alike.
    paths:
      - '**.[sS][tT][eE][pP]'
      - '**.[sS][tT][pP]'
      - '**.[pP]21'
      - '**.[iI][gG][eE][sS]'
      - '**.[iI][gG][sS]'
      - '**.[bB][rR][eE][pP]'
      - '**.[bB][rR][pP]'
      - '**.[sS][tT][lL]'
      - '**.3[mM][fF]'
      - '**.[gG][lL][bB]'
      - '**.[pP][lL][yY]'
      - '**.[oO][bB][jJ]'
      - '**.[oO][fF][fF]'
permissions:
  contents: write        # images are stored on a separate `theseus-assets` branch
  pull-requests: write   # to post the report comment
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }   # full history: the diff needs the base commit
      - uses: arkapravopal04/theseus@v1
```

`fetch-depth: 0` is required: without full history the base commit isn't in the checkout and
the old version of each file can't be read. (`setup github` adds `lfs: true` when the repo keeps
CAD files in **Git LFS**, so theseus gets the real files.) The full report is also written to
the workflow run's summary page. The first run installs theseus (a few minutes); later runs
reuse a cached copy. The generated workflow runs on pull requests only; add a `push:` trigger
yourself if you also want it on pushes (the report then goes to the run summary only).

`contents: write` lets theseus put the report images on an orphan `theseus-assets` branch (one
folder per PR, replaced on each push; your branches are never touched) so they show inline in
the comment. Without it — or on PRs from forks, whose token is read-only — the images, standard
views and 3D viewer are attached to the workflow run as the `theseus-images` artifact instead,
and the comment links there. Use `images: artifact` to always do that, or `images: off`.

Optional inputs (`with:`):

| Input | Default | |
|---|---|---|
| `images` | `inline` | `inline`: images in the comment (needs `contents: write`); `artifact`: only in the run's artifact; `off`: text only |
| `sensitivity` | `engineering` | How big a difference must be to count as a change (smaller ones are listed as tiny): `engineering` (0.01 mm or 0.1%), `fine` (0.001 mm or 0.01%), `exact` (anything measurable) |
| `units` | `mm` | Length unit of files that don't record one (STL, OBJ, PLY, OFF, BREP, a 3MF without a unit): `mm`, `cm`, `m`, `in`, `ft`, `um`. STEP and IGES always keep their own unit; a 3MF or GLB keeps its stated unit unless the other version shows it's wrong by exactly that factor |
| `timeout-seconds` | `600` | Time allowed for one file: loading, comparing and drawing. Past it you keep whatever finished: the text report if comparing did, otherwise a "skipped" line |
| `max-file-mb` | `50` | Skip files larger than this |
| `python-version` | `3.11` | 3.11 or newer |

### 4. AI agents (Claude Code and other MCP clients)

An agent that edits CAD can ask theseus what it actually changed — and catch the edits it didn't
mean to make. theseus runs as an [MCP](https://modelcontextprotocol.io) server on your own machine;
the agent hands it file paths, and no geometry leaves your computer.

**1. Connect it to your AI tools** (theseus installed as above; the MCP server comes with it):

```bash
theseus setup ai
```

This finds Claude Desktop, Claude Code, Cursor, VS Code (and Insiders), Windsurf, Cline, Roo Code,
Gemini CLI, Codex, Kiro, LM Studio, Amazon Q, Copilot CLI and Antigravity, adds theseus to each one's
config (other servers stay as they are, and a `.bak-theseus` backup is kept), and runs a self-test.
Restart the tool afterwards. `theseus setup ai --remove` takes it back out (and puts back an entry
from another theseus install that it replaced). Zed and Continue keep MCP servers in files with
comments or YAML, which theseus doesn't edit: add the entry below by hand.

Or click once (theseus installed as above; the app shows the entry and asks before adding it):

[![Add theseus to Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=theseus&config=eyJjb21tYW5kIjoidGhlc2V1cyIsImFyZ3MiOlsibWNwIl19)
[![Add theseus to VS Code](https://img.shields.io/badge/VS_Code-Add_theseus-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522theseus%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522theseus%2522%252C%2522args%2522%253A%255B%2522mcp%2522%255D%257D)

**2. Or by hand**, then restart the agent so it picks the server up (`theseus mcp --check` prints
these lines with the full path filled in):

- **Claude Code (terminal):**

  ```bash
  claude mcp add --scope user theseus -- theseus mcp
  ```

  `--scope user` makes it available in every project; leave it out to add it to the current
  project only.

- **Claude desktop app** (including its Code tab): open *Settings → Developer → Edit Config* and add
  theseus to `claude_desktop_config.json`, using the full path that `where theseus` (Windows) or
  `which theseus` (macOS, Linux) prints — the app doesn't see your terminal's PATH:

  ```json
  { "mcpServers": { "theseus": { "command": "C:\\Users\\you\\.local\\bin\\theseus.exe", "args": ["mcp"] } } }
  ```

  Quit the app completely (from the tray or menu bar, not just the window) and reopen it.

- **Any other MCP client** (Cursor, VS Code, Windsurf, …): add the same entry to its MCP config,
  with `"command": "theseus"` or the full path if the client can't find it. For a project-level
  Claude Code setup, the same block goes in `.mcp.json` at the root of the repository.

To check it's working, ask the agent to *"inspect_cad"* a STEP file; it should answer with the
part's size, volume and features.

**3. What the agent gets.** Three tools, each returning markdown to read plus the same result as
JSON to check:

| Tool | Does | Options |
|---|---|---|
| `inspect_cad(path)` | size, bounding box, volume, faces, holes and fillets of one part | `units` |
| `diff_cad(old, new)` | the verdict, the largest deviation, and every difference with what, where and how much — fast, no images | `sensitivity` (`engineering`, `fine`, `exact`), `units` |
| `render_cad_diff(old, new)` | before, after and difference images, for when it needs to look | `include_views` (front/top/right/iso sheet), `out_dir` (default: a temp folder), `units` |

`inspect_cad` and `diff_cad` are read-only. A file that can't be read comes back as an error with a
reason (not found, not a STEP file, unsupported format, …) rather than a crash.

The geometry kernel loads once and stays loaded in a background process, so only the first call
waits for it (a few seconds). A call that takes longer than 120 s is stopped and the next one
starts fresh; change that with `theseus mcp --timeout 300`.

The workflow that works best: tell the agent to run `diff_cad` after every edit and to compare the
result with what it meant to change. In testing, that's how an agent caught its own accidental
0.1 µm face split.

## Command reference

| Command | |
|---|---|
| `theseus app` | drag-and-drop page in your browser (`--port N`, `--no-open`) |
| `theseus compare OLD NEW` | compare two files, open the report (`--out DIR`, `--no-open`, `--no-images`) |
| `theseus diff [BASE] [HEAD]` | every CAD file changed in this git repo; defaults: where this branch forked from main/master → the files on disk now |
| `theseus setup` | find git, GitHub and AI tools and set each one up after asking (`--yes` to skip the questions) |
| `theseus setup git` | make `git diff` show CAD files as text (re-run safely any time) |
| `theseus setup ai` | add theseus to your AI tools (Claude, Cursor, VS Code, Codex, Gemini, …); `--remove` undoes it |
| `theseus doctor` | check git, GitHub and AI tool setup, with the fix for each problem (= `theseus setup --check`) |
| `theseus setup github` | write the pull-request workflow (`--force` replaces an existing one) |
| `theseus mcp` | run an MCP server over stdio for AI agents (`--timeout S`, `--no-prewarm`) |
| `theseus textconv FILE` | print a CAD file as text — what `git diff` uses |
| `theseus [OLD] NEW --out report.md` | the original interface: a markdown report (`--images DIR`, `--png`, `--glb`) |
| `theseus --version` | |

`compare`, `diff`, `app` and the markdown report also take `--units in` (the unit of files that
don't store one, like STL or a 3MF without a unit; STEP and IGES always keep their own, and a
3MF or GLB keeps its stated unit unless the other file shows it's wrong by exactly that factor)
and `--sensitivity fine|exact` (what counts as a change rather than a tiny change). The markdown report's `--glb` exports a `.glb` mesh — commit it to GitHub for a
free rotate/zoom viewer. Commands exit with status 2 if a file can't be read or written.

## Beta

theseus 1.4 is a beta. What's solid: reading every listed format, the precise geometric diff
and its detection limits, the images, moved-part detection, the 3D viewer, and the local
commands, all covered by an automated test suite. What still needs real-world mileage:

- STEP and IGES exports from every CAD system — the test parts are generated, so files from
  SolidWorks, Fusion, Onshape, Creo, NX or Inventor may turn up cases we haven't seen;
- the GitHub comment on repositories other than this one, especially whether inline images show
  on private repositories (if they don't, use `images: artifact`);
- Windows and macOS: supported and tested in CI, but most hands-on use so far has been on Linux;
- very large assemblies (hundreds of MB);
- the MCP server with agents other than Claude Code and the Claude desktop app.

If a result is wrong or confusing, or a file won't load, please
[open an issue](https://github.com/arkapravopal04/theseus/issues/new/choose) with the report text
and `theseus --version`. **Don't attach confidential CAD files** — issues are public; a simple
part that shows the same problem is ideal.

## Precision

Every comparison states its **detection limit**: the smallest difference the two files can
actually represent. Above it, every difference is reported, with where it is. Below it,
differences are numerical noise, and a file reads as *identical (to within …)*. A sensitivity
threshold (10 µm / 0.1% by default) only decides whether a real difference is headlined as
*changed* or listed as a *micro-change* — it never hides one.

| Comparing | How | Detection limit |
|---|---|---|
| STEP/IGES/BREP ↔ STEP/IGES/BREP | every face matched by surface type and exact parameters (plane offset, cylinder axis and diameter, sphere, cone, torus); free-form faces by projection; every vertex by position | 0.1 nm (kernel precision), or coarser if the file declares or was written with less precision — the report says which |
| STL ↔ STL, same triangulation | per-vertex deltas | float32 storage: ~5 nm at 20 mm |
| mesh ↔ mesh, different triangulation | distance from each side's vertices to the other's surface, both ways | float precision on flat areas; on curves, each triangle's own chord error |
| STEP ↔ STL (or any B-rep ↔ mesh) | as above, measured exactly against the B-rep's true surfaces | as above |

Measured by the test suite (`tests/test_precision.py`), all detected and located (shown here in the
`--technical` wording):

| Change | Found as |
|---|---|
| one face of a 200 mm plate offset by 0.1 µm | `plane x = 200.00000 → 200.00010 — +0.1 µm` |
| a Ø8 hole enlarged by 2 µm | `through hole along Z Ø8.0000 → 8.0020 … — Ø +2.0 µm` |
| a hole moved 0.5 mm sideways (volume unchanged) | `… (50.000, 25.000) → (50.500, 25.000) — axis moved 0.500 mm` |
| the whole part rotated 0.01° | `plane y = 0.000 — tilted 0.01° (far edge moves 35.0 µm)` |
| one STL vertex moved 1 µm | `surfaces differ by up to 1.0 µm near (…)` |
| re-exported STEP, same geometry | `identical (to within 0.1 nm, exact B-rep)` |
| STEP vs its own coarse STL export | identical — the STL's chord error is recognised as tessellation, not a change |

## Formats and units

| Format | Extensions | Geometry | Units |
|---|---|---|---|
| STEP | `.step` `.stp` `.p21` | exact (B-rep) | from the file, converted to mm |
| IGES | `.iges` `.igs` | exact (B-rep) | from the file, converted to mm |
| OpenCascade BREP | `.brep` `.brp` | exact (B-rep) | none recorded — assumed mm, or `--units` |
| STL | `.stl` (ASCII or binary) | triangle mesh | none recorded — assumed mm, or `--units` |
| 3MF | `.3mf` | triangle mesh | from the file, converted to mm (none stated: assumed mm, or `--units`) |
| glTF binary | `.glb` | triangle mesh | metres (per the glTF spec), converted to mm |
| OBJ, PLY, OFF | `.obj` `.ply` `.off` | triangle mesh | none recorded — assumed mm, or `--units` |

Formats are recognised by content, not just extension: `PART.STEP`, a STEP file saved as
`part.step.bak`, and binary STLs whose header starts with "solid" all load correctly, and a
compiled `.obj` object file in the same repo is ignored rather than reported as a broken model.
Every report says where its units came from ("file units: inch, converted to mm" or "unitless
format, assumed mm"). When the two versions are exactly 25.4x or 1000x apart on every axis, theseus
says they look like different units, compares them rescaled, and leads with that instead of
listing every size as changed. `--units` then fixes a file with no unit (or a 3MF/GLB whose stated
unit the other file shows is wrong); for a STEP or IGES file, re-export it in the right unit.

## How it works

1. `git diff --name-status -M` finds changed CAD files between the PR's merge base and head,
   following renames (a renamed part is diffed against its own history).
2. Each version is read as a raw blob (`git cat-file`), with Git LFS pointers resolved.
3. Both versions of a file are loaded and compared in a child process with a timeout — a
   malformed file that crashes or hangs the geometry kernel becomes one "Skipped" line, not a
   failed run. Exact formats are loaded with OpenCascade (`OCP`); meshes with `trimesh`.
4. The geometry is compared face by face (or surface to surface for meshes — see
   [Precision](https://github.com/arkapravopal04/Theseus#precision)), alongside volume, area, bounding box and centre of mass. A part
   whose volume, area and moments of inertia are unchanged is tested for a rigid move, then a
   mirror image: the old version, moved or reflected, must match the new one exactly before it's
   reported that way. If neither fits and the part still looks moved as well as edited, the
   versions are lined up first and the report says how. Holes and fillets are then
   recognised, so a resized hole reads as one line rather than several faces.
5. Images are rendered headless (VTK, on a private virtual display when there's no screen;
   a matplotlib fallback otherwise): added material in green, removed in red, or — for changes
   too small to see as material — a deviation map with a scale bar and a zoomed detail.
6. Everything is formatted as one markdown comment, edited in place on each push.

## Limitations

- **No native CAD formats.** No DWG, SLDPRT, IPT, F3D, CATPart or other proprietary format —
  there's no free reader for them. Export STEP alongside your native files.
- **Meshes are only as precise as their triangles.** A coarse STL cuts corners on curved surfaces;
  changes smaller than that chord error can't be seen in it (the report's detection limit says
  how small that is for each file). Flat areas keep full float precision.
- **Features are recognised from geometry, and only some of them.** There's no feature tree in an
  exchange file. Holes (through, blind, counterbored, countersunk, stepped) and fillets get named on
  exact B-reps; everything else, slots and pockets included, is reported face by face. Threads
  can't be seen: a tapped hole is a plain bore in a STEP file. Meshes have no features. A feature
  is only reported as changed if it's measurably off the other version.
- **Annotation geometry isn't compared.** When a file has solids, those are the part: sheets, wires
  and points (often PMI or construction geometry) only show as a count of open bodies. A real
  surface body in a file that also has solids is treated the same way.
- **Lining up is automatic and can decline.** A part moved or mirrored as well as edited is lined
  up first, and the report says how. It only happens on exact B-reps of up to 3,000 vertices, when
  at least 25% of vertices and 50% of analytic surface area then agree exactly and the part as it
  sits fits clearly worse. A heavily edited or re-modelled part may not qualify, and is then
  compared where it sits.
- **Open geometry has no volume.** A mesh with holes or a surface-only STEP/IGES has no inside, so
  its volume and centre of mass are reported as n/a (with a warning) rather than a made-up number;
  the bounding box, area and previews still work. Inside-out mesh bodies are flipped and noted.
- **"Volume", not "mass".** CAD exchange files carry no density, so nothing here is a mass or
  weight calculation.
- **Fork PRs** get a read-only token, so the comment can't be posted; the report is still in the
  run summary, and the images in the run's artifact.
- **Inline images on private repositories** are linked from the `theseus-assets` branch; whether
  GitHub displays them in comments for private repos hasn't been verified yet. If they don't
  show, use `images: artifact`.

## Privacy

theseus collects nothing: no accounts, no analytics, no usage tracking, and your CAD files are
never uploaded. Comparisons run on your own computer, and `theseus app` deletes dropped files
when it's done. Reports and 3D views are self-contained files that work offline. The only times
anything goes over the internet:

- **Installing and updating** downloads theseus, Python and its libraries (from PyPI and GitHub),
  like any other install.
- **AI tools**: when Claude, Cursor or another AI tool uses theseus, theseus itself still runs on
  your computer, but what it answers becomes part of your conversation with that tool, so the
  tool's own privacy terms cover it.
- **GitHub pull-request reports** (`theseus setup github`, only if you add it) run in GitHub
  Actions on your own repository, and put the report images on a `theseus-assets` branch there.

## License

MIT for this project's code. The geometry kernel underneath (OpenCascade Technology, via the
[OCP](https://github.com/CadQuery/OCP) bindings) is **LGPL-2.1**. The Windows installer includes
[uv](https://github.com/astral-sh/uv) (MIT); its notice is installed next to theseus as
`THIRD-PARTY-NOTICES.txt`. The 3D view has [three.js](https://threejs.org) (MIT) built in; its
license is in `theseus/vendor/three/LICENSE` and its notice stays at the top of the script inside
each page.

## Code signing policy

See [CODE_SIGNING_POLICY.md](https://github.com/arkapravopal04/Theseus/blob/main/CODE_SIGNING_POLICY.md): what is signed, who approves each release,
and the privacy statement.
