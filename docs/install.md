# Installing theseus

The quick ways are on the [front page](https://github.com/arkapravopal04/Theseus#download): the Windows installer, or one command.
This page has the other ways, how to update, and how to remove it.

## With pipx

theseus runs on Windows, macOS and Linux with Python 3.11 or newer. If you don't have Python,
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

## Update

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

## Remove

- **Installed with `Theseus-Setup.exe`:** *Settings → Apps → Theseus → Uninstall*. Your AI apps'
  settings are put back the way they were.
- **The one-command install, or `uv tool`:** `theseus setup ai --remove`, then `uv tool uninstall theseus-cad`.
- **pipx:** `theseus setup ai --remove`, then `pipx uninstall theseus-cad`.
