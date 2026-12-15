# Changelog

Releases are tagged `vX.Y.Z`; the floating `v1` tag (what `uses: arkapravopal04/theseus@v1`
resolves to) is moved to each new 1.x release by `.github/workflows/release.yml`.

## 1.5.1 — 2026-12-15

A new front page; no change to what theseus does.

- The GitHub page and the PyPI page start with theseus's real 3D view of an edited gear and of an
  assembly, then how to install. The full instructions moved to `docs/` (install, user guide,
  details).
- The Windows installer's download warning ("Windows protected your PC") is explained step by
  step, with the one-command install as a way around it, and a code signing policy is published.

## 1.5.0 — 2026-12-12

The launch release: assemblies, a normal Windows installer, a new look, and more AI tools.

### Assemblies, part by part
- Assemblies are compared part by part, the way an engineer reads them: parts are matched by their
  place in the assembly tree, then by name, then by shape (a renamed part), and each one is
  unchanged, moved, edited, added, removed or replaced. Only edited parts get the detailed face
  comparison, so a big assembly takes minutes, not hours. Every finding names its part
  ("Plate:1: hole at (50, 25) got wider: Ø8 → Ø10 mm"), and the headline counts them
  ("53 → 54 parts: 1 edited, 1 added; 52 unchanged").
- Both files load at the same time, and part measurements use every core.

### Install without a terminal (Windows)
- `Theseus-Setup.exe` on each release: a normal installer, no admin rights and no Python needed.
  It installs theseus with its own Python, adds **Theseus** to the Start menu (it opens the drop
  page, with no console window), and can connect your AI apps. Uninstalling puts the AI apps'
  settings back.
- One-line installs for people at home in a terminal: `install.ps1` (Windows) and `install.sh`
  (macOS, Linux) on each release.
- The app started from the Start menu stops by itself after 30 minutes without use, and opening it
  again reuses one that's still running.

### A new look
- Reports, the drop page and the 3D view share one design: a drafting-paper background with a
  cutting-mat grid, navy ink and one orange accent, and the logo with "Theseus" under it.
- Dark mode: it follows your computer's setting, and a button at the top right switches it.
- The 3D view works offline: three.js is now built into theseus and into every 3D page, instead of
  loading from the internet.
- The report no longer repeats a one-file overview table, and file names keep their case.

### More AI tools
- `theseus setup ai` also finds Cline and Roo Code (in VS Code, Cursor and Windsurf), VS Code
  Insiders, Gemini CLI, Codex (TOML config, the rest of the file left as it was), Kiro, LM Studio,
  Amazon Q, Copilot CLI and Antigravity.
- `theseus setup ai --remove` takes theseus back out, and puts back an entry from another theseus
  install that it had replaced.
- One-click "Add to Cursor" and "Add to VS Code" buttons in the README.

### More trustworthy
- A symmetric part that was flipped over no longer reads only as "moved": the files can't tell a
  flip from a move then, and the report now says so.

### Other
- A Privacy section in the README (theseus collects nothing), and license notices for the bundled
  uv and three.js.
- CI installs the built package with the `[mcp]` extra and talks to its MCP server the way an AI
  app does.

## 1.4.1 — 2026-12-10

Docs and package page only; no change to what theseus does.
- The PyPI page now shows the example pictures (absolute image links) and working section links.
- Badges (version, Python, tests, license), and more links on the package page: documentation,
  source, release notes.

## 1.4.0 — 2026-12-10

The frictionless release: fewer words to decode, fewer ways to be misled, faster, and easier to set up.

### Plain wording by default
- Reports, the terminal summary, pull-request comments, the app and MCP now say what changed in
  ordinary sentences: "slot got 3 mm narrower (46 → 43 mm)", "hole moved 20 mm in +X". Numbers are
  rounded to what matters (a change is never printed as "0 mm"); side effects of a change (corners and
  edges that moved with it) are set apart from the changes instead of counted as changes. A file with
  several changes names the most important ones first in its one-line summary (a hole before the
  part's overall size) and counts the rest ("+2 more"). `--technical` (or the "Technical wording" box in the app, or
  `technical` in MCP) brings back the old wording with faces, planes and offsets.
- Help text and option descriptions use plain words too.

### More trustworthy
- A part that only moved, rotated or was mirrored says so ("part rotated 30° about Z; its shape is
  unchanged") instead of listing every face. A move plus an edit reports both.
- Different units (a file in inches against one in millimetres) and assemblies compared with a
  single part now come with a warning at the top of the report. When the files match once rescaled,
  the summary says so ("these look like different units ... but the shape is the same") instead of
  listing a 1000%+ volume change. A GLB whose part reads as metres-sized says that first too.
- Files with several bodies (assemblies, multi-body parts) are compared body by body.
- IGES surface models are sewn into solids, so they get volumes and the same feature wording as STEP.
- Tiny changes are detected and named as tiny, and a re-export of the same part reads as identical.

### Faster
- Images are 49-66% faster to draw. The text answer is printed first and the pictures follow.
- The standard-views sheet is opt-in (`--views`).
- MCP results are cached, so asking again is instant.

### Clearer errors
- Every surface (compare, diff, the app, CI, `git diff`, MCP) says the same thing about a file it can't
  read, with the next step: "export it as STEP or STL" for SolidWorks, Inventor, Fusion, CATIA, NX and
  DWG files, "unzip it" for archives.
- A failed detailed comparison says what still works ("showing size and volume only") and what to do.
- Mistyped commands get a "did you mean"; a bad option, a missing file argument and an unknown
  revision in `theseus diff` get one plain line instead of a usage dump or git's own error.
- On an old Windows console (code page 437 or 1252), symbols print as ASCII ("->", "dia ") instead of
  garbage; pipes and files still get UTF-8.

### For AI agents
- Smaller MCP payloads, an `expect` argument on `diff_cad` ("hole wider by 2 mm") that reports whether
  the edit did what was intended and nothing else, a per-call `timeout_s`, and `theseus mcp --check`
  to print the config to paste and run a self-test.

### Setup in one command
- `theseus setup` with no target finds git, GitHub and AI tools (Claude Desktop, including the
  Microsoft Store build, Claude Code, Cursor, VS Code, Windsurf) and sets each up after one question;
  `--yes` takes the defaults. Without a terminal it only prints what it would do.
- `theseus setup ai` adds theseus to each AI tool's config: other servers are kept, a `.bak-theseus`
  backup is made, a file that isn't plain JSON is left alone, and a self-test runs afterwards.
- `theseus doctor` (= `theseus setup --check`): one line per thing, with the command that fixes each
  problem.
- README: an "Add theseus to VS Code" install link.

### Git setup
- `theseus setup git` writes an absolute path to theseus (falling back to the raw file if it moves),
  works with Git LFS (it keeps the theseus lines after the LFS ones in `.gitattributes`, so CAD files
  stored in LFS still diff as text), and `--check` verifies the result. Its output is a short summary
  instead of the raw git config line.
- The git command carries the theseus version, so after an upgrade and one `theseus setup git`, git
  stops reusing results from the old version. A slow file prints "theseus: reading part.step..." while
  git waits.

### Install and MCP changes
- `mcp` is now a normal dependency (the `[mcp]` extra is empty and kept only so old install commands
  still work): `theseus mcp` works after any install, at the cost of a slightly larger install.
- `charset-normalizer` is now a dependency (trimesh needs it to report a damaged mesh file plainly),
  and the package metadata uses an SPDX license expression (newer setuptools requires it).
- MCP payloads: `schema_version` and timing moved under `debug`, and error payloads no longer carry
  `schema_version`. Clients reading `schema_version` at the top level need to look under `debug`.

### 3D viewer
- CAD-style navigation: rotate around the point under the mouse, Z stays up, zoom toward the mouse,
  right-, middle- or Shift-drag to pan, double-click or F to fit, pinch on touch screens.
- Standard views (Iso, Front, Top, Right, Fit) and Solid / See-through / Wireframe. Removed material
  is see-through in the difference view.
- The viewer's text, legend and coordinates are rounded, follow `--technical`, and the numbered
  markers in `diff.png` match the change list exactly.

## 1.3.0 — 2026-12-07

### For AI agents: `theseus mcp`
- `theseus mcp` runs theseus as an MCP server over stdio, so an agent that edits CAD (Claude Code,
  the Claude desktop app, or any other MCP client) can check what it actually changed. Install it
  with the new extra: `pipx install "theseus-cad[mcp]"`. See the README for setup.
- Three tools, each returning markdown to read plus the same result as structured JSON:
  - `inspect_cad(path)`: size, bounding box, volume, faces, holes and fillets of one part.
  - `diff_cad(old, new)`: the verdict, the largest deviation, and every difference with what,
    where and how much. Takes `sensitivity` and `units`. No images, so it's fast.
  - `render_cad_diff(old, new)`: before, after and difference images. The views sheet is only
    drawn when asked for (`include_views`).
- The geometry kernel loads once, in a background process that stays warm, so only the first call
  waits for it. A call that crashes the kernel or runs past its time limit (120 s, `--timeout`)
  returns an error, and the next call starts on a fresh process.
- Bad input comes back as a clear error with a code (`file_not_found`, `unsupported_format`,
  `parse_error`, …) rather than a crash.

### Fixed
- Deviation maps missed a change inside a long face: a hole widened by 0.05 mm in a 200 mm block
  read as unchanged along the middle of its wall. Long faces are now probed at their centre and
  split until the change shows.
- Small deviations next to a large one are visible in the deviation map: the colour scale now
  follows a square root, with a 1% grey band so unchanged areas stay grey.
- A `.step` file that isn't one (no `ISO-10303-21` header) now says so, and shows what the file
  starts with, instead of a generic read error.
- `theseus --version` and `theseus --help` start faster: the geometry kernel is only loaded by the
  commands that need it.

## 1.2.1

No code changes from 1.2.0. This release publishes the package to PyPI for the first time
(`pipx install theseus-cad`); the 1.2.0 upload failed because PyPI had no publisher set up yet.

## 1.2.0 — 2026-10-31

### Smarter diffs
- Mirror images get their own verdict ("mirrored about XY; opposite hand"), proved the same way as
  a move. A part with a symmetry plane is its own mirror image, so it still reads as moved.
- A part moved or mirrored as well as edited is lined up first, so the report lists the edit rather
  than every face. The report states the transform and how much of the part then agrees, and
  declines to line up when the fit isn't clearly good.
- Holes and fillets are named: "through hole along Z Ø8.000 → 10.000", "blind hole … depth 12.000 →
  15.000", counterbores, countersinks, "removed fillet R3.000". A hole split into two half cylinders
  by an exporter is one hole. Unrecognised faces are reported as before.

### Fixed (found on real exports)
- A plane at exactly 45° could read as a large offset change on an unchanged face.
- A face split differently by another exporter no longer reads as added or removed. A part differing
  only that way reads "same geometry, its faces divided differently".
- Annotation and construction geometry in a STEP file (sheets, wires, PMI points) no longer counts
  towards the bounding box or the comparison, and isn't drawn. A change in the count of open bodies
  still shows.
- A trimmed spline face's bounding box is now the face's, not the whole surface it was cut from.
- Spline faces no longer report large deviations caused by a projection settling on the wrong spot.
- A boolean that crashes or hangs in the geometry kernel now costs only the material picture: it runs
  in its own process with a time limit, and the difference image falls back to a deviation map.
- `theseus OLD NEW --images` draws the lined-up version, and titles the 3D viewer with the file's name.
- STEP files holding only triangles (AP242 tessellated) are compared as meshes, rather than reporting
  a volume of 0 and a bounding box of -inf, or crashing.
- Comparing plainly different spline faces is several times faster, and a part that turns out to have
  moved is no longer measured finely before being lined up.
- A file hitting its time limit could hang: the limit now also ends the processes it started. The
  default limit is now 600 s, for all of one file: loading, comparing and drawing.
- An added or removed face reports how far the geometry really moved, not the face's size. Features
  are only reported as changed if measurably off the other version.

## 1.1.0 — never tagged

### Use it however you work
- `theseus app`: drop two versions of a part into a browser window and get the report — no
  command line, no git. Runs on this computer only (127.0.0.1, a random per-session token in
  every URL); dropped files are deleted as soon as they've been compared.
- `theseus compare OLD NEW`: the same report (summary, findings, images, 3D viewer) as a web page,
  opened in your browser.
- `theseus setup git`: plain `git diff`, `git log -p` and git GUIs show CAD files as readable
  text — every face with its dimensions to the nanometre, so a 2 µm larger hole is one changed
  line. Works with any git host (GitLab, Bitbucket, your own server) and offline; Git LFS files
  are resolved.
- `theseus diff [BASE] [HEAD]`: the full visual report for every CAD file changed in a local
  repo — by default this branch plus uncommitted and not-yet-added files.
- `theseus setup github`: writes the pull-request workflow (with `lfs: true` when the repo uses
  Git LFS).
- `theseus --version`; `theseus OLD NEW --out report.md` keeps working as before.
- The Action caches its installed dependencies (~1.4 GB), so runs after the first start in
  seconds instead of minutes. It now checks for Python 3.11+ up front with a clear error.
- Install with `pipx install theseus-cad` (PyPI name; the command is still `theseus`). Python
  3.11+ is required (the geometry kernel has no wheels for older versions). CI now tests on
  Windows, macOS and Linux.
- Each file's findings now lead with what changed on its faces ("Ø8 hole → Ø8.5, moved 0.5 mm"),
  followed by summaries such as vertex counts, even when a corner vertex moved further.
- Windows: a native crash while loading or rendering is recognised (access violation, stack
  overflow) and reported like a crash on Linux/macOS; reports print correctly to Windows
  terminals and pipes; the renderer check also rejects machines whose OpenGL is too old for VTK.
- Beta feedback: issue templates for wrong results and files that won't load (they ask you not
  to attach confidential CAD files).

### See the change
- Before / after / difference images for every changed file, inline in the PR comment. Added
  material is green and removed material red (exact OpenCascade booleans for B-reps, manifold3d
  for closed meshes); changes too small to see as material — down to a micron — are shown as a
  signed deviation map with a scale bar, numbered markers and a zoomed detail inset.
- A sheet of standard views (front, top, right, isometric) per file, and an interactive 3D viewer
  page: before / after / overlay / difference, section plane, measuring, click-to-fly findings.
- Rigid-motion detection: a part that was only translated or rotated reads as
  "moved (+5.000 mm X; shape unchanged)" — proven by an exact comparison after moving it back,
  never guessed. Metrics now include the inertia tensor.
- New comment layout: a summary table (file, result, largest difference, what changed), then one
  expandable section per file; findings are numbered ①②③ to match the image markers.
- Images are hosted on an orphan `theseus-assets` branch through the Git Data API (one folder per
  PR, replaced on each push; concurrent runs retry instead of clobbering). Without
  `contents: write` or on fork PRs they fall back to the `theseus-images` workflow artifact.
  Action input `images: inline|artifact|off`; CLI `--images DIR`.
- Headless CAD-style rendering with VTK (model edges, not triangle edges; one orthographic camera
  shared by all of a file's images), starting a private Xvfb when there's no display, with a
  depth-sorted matplotlib fallback.
- Pictures never cost the text report: each file's analysis is saved before its images are drawn,
  so a renderer crash or timeout leaves the file in the report with "images unavailable — text
  report only". VTK is tried once in a throwaway process before being used, so a stale `$DISPLAY`
  falls back to the matplotlib renderer instead of crashing the CLI.
- Fixed: `rtree` (needed by the precise diff) was missing from the declared dependencies, so a
  fresh install failed on mesh comparisons.

### Precise geometric diff
- Two versions are now compared geometrically, not just by volume/bounding box/centre of mass:
  exact B-reps face by face (surface type and parameters — plane offset, cylinder axis and
  diameter, sphere, cone, torus; free-form faces by projection) and vertex by vertex; meshes
  per vertex (same triangulation) or by two-way surface deviation, measured exactly against
  B-rep surfaces where one side is a STEP/IGES/BREP. Every difference says where it is.
- Every comparison states its detection limit — kernel precision, the file's declared precision
  (STEP uncertainty), the digits its coordinates were written with, float precision, or a mesh's
  per-triangle chord error — and files read as *changed*, *micro-change* or *identical (to within …)*.
- `--sensitivity engineering|fine|exact` (action input `sensitivity`) sets how big a difference
  must be to be headlined as a change; smaller real differences are still listed.
- Fixed: a change had to exceed both 0.01 mm *and* 0.1% to count, so on a 200 mm part a 0.19 mm
  face offset was reported as "no significant change". Thresholds now gate on the detection
  limit, then 0.01 mm *or* 0.1%; centre-of-mass shifts are judged in absolute terms (their
  coordinates depend on the origin).
- Bounding boxes are now the geometry's exact extent (OCCT pads the default by shape tolerances,
  which made tolerance-only re-exports look resized); volumes use adaptive integration with a
  reported error bound.


### Fixed
- PNG previews were squashed into a cube for any non-cubic part (`ndarray.ptp()` was removed in
  NumPy 2 and the error was silently swallowed).
- Inside-out STL bodies reported negative volume; they are now flipped to face outward (and the
  report says so).
- Open (non-watertight) meshes reported a made-up volume: STL went through OpenCascade sewing,
  which closes any shell into a "solid". Open geometry now reports volume as n/a with a warning.
- Large STL files are no longer converted to one B-rep face per triangle (minutes and gigabytes
  for a typical 3D-print file); meshes are read directly with trimesh.
- Renamed CAD files showed up as brand-new files; they are now diffed against their old path.
- Uppercase extensions (`PART.STEP`) did not trigger the workflow's path filter.
- Every push posted a new PR comment; theseus now edits its own comment in place.
- One malformed file could crash or hang the whole run; each file now loads in a child process
  with a timeout, and failures become a "Skipped" line.
- Report bodies were passed as a command-line argument (OS length limits) and could exceed
  GitHub's 65,536-character comment limit; long reports are trimmed with a pointer to the job summary.
- Error messages named temporary files instead of the file in the repo.
- `.glb` exports were written in millimetres in a format defined in metres (a 20 mm part measured
  20 m in viewers).
- `cache: pip` in action.yml made setup-python fail in repos without a requirements file.

### Added
- Formats: 3MF, OBJ, PLY, OFF, GLB (alongside STEP, IGES, BREP, STL), detected by content as well as
  extension. Non-CAD files sharing an extension (compiled `.obj` object files) are ignored.
- Units: STEP/IGES/3MF/GLB report their declared unit ("file units: inch, converted to mm");
  `--units` / the `units` action input declare the unit of unitless formats.
- Metrics: surface area, open-body count, and an OpenCascade validity check (invalid geometry is
  flagged in the report).
- Git LFS: LFS-stored CAD files are fetched with `git lfs smudge` instead of being skipped.
- Diffs run against the merge base, so changes merged into the base branch meanwhile aren't
  attributed to the PR.
- Push events are supported (report goes to the job summary).
- The full report is written to the workflow run's job summary.
- Action inputs: `timeout-seconds`, `max-file-mb`, `units`, `python-version`.
- CLI exits with status 2 (and a message) when a file can't be read or written.
- Release workflow; this changelog.

### Changed
- `load_shape()` now only accepts B-rep formats (STEP/IGES/BREP); use `load_model()` for any format.
- Metrics dicts carry `schema`, `format`, `kind`, `units`, `units_note`, `area_mm2`, `open_bodies`,
  `valid` and `warnings`; `volume_mm3` and `com` are `None` for geometry with no closed body.
- The GitHub Action logic moved from `bot.py` to `theseus/ci.py` (`bot.py` still works).

## 1.0.0
- First release: STEP/IGES/BREP/STL volume, bounding box, centre of mass and solid-count diff as a
  PR comment or CLI report, PNG preview and `.glb` export.
