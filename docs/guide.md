# Using theseus

Run `theseus setup` once and it sets up whatever you have (a git repo, GitHub, AI tools), asking
first; `theseus doctor` checks it all later. Or pick what you need:

1. [Compare two files](#1-compare-two-files-no-git-needed)
2. [Your git repository](#2-your-git-repository-gitlab-bitbucket-your-own-server-offline)
3. [GitHub pull requests](#3-github-pull-requests)
4. [AI agents](#4-ai-agents-claude-code-and-other-mcp-clients)
5. [Command reference](#command-reference)

## 1. Compare two files (no git needed)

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

## 2. Your git repository (GitLab, Bitbucket, your own server, offline)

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

## 3. GitHub pull requests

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

## 4. AI agents (Claude Code and other MCP clients)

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
