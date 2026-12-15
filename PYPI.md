# theseus

**See exactly what changed between two versions of a CAD file, without opening CAD software.**
Give it the old and the new file: theseus finds every change, says what it is, where, and by how
much, and shows it in 3D: green where material was added, red where it was removed.

![theseus's 3D view of two versions of a gear: the six wider holes and the wider bore in red, the taller hub in green, and the list of every change beside it, each with its old and new size](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/hero-gear.png)

## Install

```bash
pipx install theseus-cad
```

or `uv tool install theseus-cad`, or plain `pip install theseus-cad`. Needs Python 3.11 or newer;
the download is about 1.4 GB (mostly the OpenCascade geometry kernel). Then:

```bash
theseus app                            # a page in your browser: drop the old and the new file
theseus compare old.step new.step      # or straight from a terminal
```

**No Python?** On Windows, download
[Theseus-Setup.exe](https://github.com/arkapravopal04/Theseus/releases/latest/download/Theseus-Setup.exe)
and double-click it: no admin rights or Python needed.

> ⚠️ **Windows will warn you. This is expected:** the installer is new and not code-signed yet.
> If your browser blocks the download, choose **Keep** (in Edge: **…** → **Keep** → **Show more** →
> **Keep anyway**). On *"Windows protected your PC"*, click **More info**, then **Run anyway**.

On macOS and Linux without Python, one command sets everything up:

```bash
curl -LsSf https://github.com/arkapravopal04/Theseus/releases/latest/download/install.sh | sh
```

## Assemblies too

Whole assemblies are compared part by part: theseus names each part that was added, removed,
edited or moved, and parts that moved together are one change.

![theseus's 3D view of two versions of a gearbox assembly: the added spacer, the motor, mount and pinion that moved 5 mm together, and the gear's wider bore and keyway, listed part by part](https://raw.githubusercontent.com/arkapravopal04/Theseus/main/docs/hero-assembly.png)

Works with STEP, IGES, BREP, STL, 3MF, OBJ, PLY, OFF and GLB. Changes down to a thousandth of a
millimetre are found, even ones that leave the volume and size the same.

## Use it where you work

| You have… | Run | You get |
|---|---|---|
| two files | `theseus app` | a report in your browser |
| a git repo, on any host | `theseus setup git` | `git diff` shows CAD changes as readable text |
| a GitHub repo | `theseus setup github` | a report comment on every pull request |
| an AI agent that edits CAD | `theseus setup ai` | Claude, Cursor, VS Code and others can check what they changed |

`theseus setup` finds what you have and sets each one up after asking.

- [User guide](https://github.com/arkapravopal04/Theseus/blob/main/docs/guide.md)
- [Install, update and remove](https://github.com/arkapravopal04/Theseus/blob/main/docs/install.md)
- [Precision, formats, limits and how it works](https://github.com/arkapravopal04/Theseus/blob/main/docs/details.md)
- [Changelog](https://github.com/arkapravopal04/Theseus/blob/main/CHANGELOG.md)
- [Report a problem](https://github.com/arkapravopal04/theseus/issues/new/choose) (issues are public: don't attach confidential CAD files)

## Privacy

theseus collects nothing: no accounts, no analytics, no tracking, and your CAD files are never
uploaded. It runs on your own computer.

## License

MIT. The geometry kernel ([OpenCascade](https://github.com/CadQuery/OCP)) is LGPL-2.1; the 3D
view includes [three.js](https://threejs.org) (MIT).
