# theseus

[![PyPI](https://img.shields.io/pypi/v/theseus-cad)](https://pypi.org/project/theseus-cad/)
[![Tests](https://github.com/arkapravopal04/Theseus/actions/workflows/test.yml/badge.svg)](https://github.com/arkapravopal04/Theseus/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/arkapravopal04/Theseus/blob/main/LICENSE)

**See exactly what changed between two versions of a CAD file, without opening CAD software.**
Drop in the old and the new file: theseus finds every change, says what it is, where, and by how
much, and shows it in 3D: green where material was added, red where it was removed.

![theseus's 3D view of two versions of a gear: the six wider holes and the wider bore in red, the taller hub in green, and the list of every change beside it, each with its old and new size](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/hero-gear.png)

## Download

### Windows

[![Download Theseus for Windows](https://img.shields.io/badge/Download_for_Windows-Theseus--Setup.exe-0078D6?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/arkapravopal04/Theseus/releases/latest/download/Theseus-Setup.exe)

Double-click it. No admin rights or Python needed. It downloads about 1.4 GB, which takes a few
minutes, then puts **Theseus** in the Start menu.

> [!IMPORTANT]
> **Windows will warn you. This is expected:** Theseus is new and not code-signed yet, so Windows
> doesn't recognise it.
>
> 1. **If your browser blocks the download:** in Edge, click **…** → **Keep** → **Show more** →
>    **Keep anyway**. In Chrome, click **Keep**.
> 2. **"Windows protected your PC":** click **More info**, then **Run anyway**.

Rather not click past warnings? Paste this into PowerShell instead; it never shows them:

```powershell
irm https://github.com/arkapravopal04/Theseus/releases/latest/download/install.ps1 | iex
```

### macOS and Linux

Paste this into a terminal:

```bash
curl -LsSf https://github.com/arkapravopal04/Theseus/releases/latest/download/install.sh | sh
```

Other ways (pipx, pip), updating and removing: [install guide](https://github.com/arkapravopal04/Theseus/blob/main/docs/install.md).

## Assemblies too

Whole assemblies are compared part by part: theseus names each part that was added, removed,
edited or moved, and parts that moved together are one change.

![theseus's 3D view of two versions of a gearbox assembly: the added spacer, the motor, mount and pinion that moved 5 mm together, and the gear's wider bore and keyway, listed part by part](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/hero-assembly.png)

Works with STEP, IGES, BREP, STL, 3MF, OBJ, PLY, OFF and GLB. Everything runs on your own
computer; your files are never uploaded. Rotate, slice and measure in the 3D view, or click a
change to fly to it.

## Use it where you work

| You have… | Run | You get |
|---|---|---|
| two files | `theseus app` | a report in your browser |
| a git repo, on any host | `theseus setup git` | `git diff` shows CAD changes as readable text |
| a GitHub repo | `theseus setup github` | a report comment on every pull request |
| an AI agent that edits CAD | `theseus setup ai` | Claude, Cursor, VS Code and others can check what they changed |

`theseus setup` finds what you have and sets each one up after asking. Full instructions:
[user guide](https://github.com/arkapravopal04/Theseus/blob/main/docs/guide.md).
Precision, formats, limits and how it works: [details](https://github.com/arkapravopal04/Theseus/blob/main/docs/details.md).

## Feedback

theseus is in beta. If a result is wrong or a file won't load, please
[open an issue](https://github.com/arkapravopal04/theseus/issues/new/choose) with the report text
and `theseus --version`. **Don't attach confidential CAD files:** issues are public.

## Privacy

theseus collects nothing: no accounts, no analytics, no tracking, and your CAD files are never
uploaded. The network is used only to install and update, by AI tools you connect yourself (their
own privacy terms apply), and by the GitHub pull-request report if you add it to your repository.

## License

MIT. The geometry kernel underneath ([OpenCascade](https://github.com/CadQuery/OCP)) is
LGPL-2.1. The Windows installer includes [uv](https://github.com/astral-sh/uv) (MIT), and the 3D
view includes [three.js](https://threejs.org) (MIT); their notices ship with theseus.
[Code signing policy](https://github.com/arkapravopal04/Theseus/blob/main/CODE_SIGNING_POLICY.md).
