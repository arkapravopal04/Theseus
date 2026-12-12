#!/bin/sh
# One-line install of theseus on macOS and Linux:
#   curl -LsSf https://github.com/arkapravopal04/Theseus/releases/latest/download/install.sh | sh
# Installs uv (Astral's official installer) if it's missing, then theseus-cad with its own Python,
# then offers `theseus setup` (git, GitHub, AI tools; nothing changes without a yes).
set -eu
if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
fi
uv tool install --python 3.12 --upgrade theseus-cad
uv tool update-shell >/dev/null 2>&1 || true
theseus="$(uv tool dir --bin)/theseus"
"$theseus" --version
echo
# stdin is the script itself when piped into sh; ask on the terminal instead
if [ -r /dev/tty ]; then "$theseus" setup </dev/tty; else "$theseus" setup; fi
echo
echo "Open a new terminal for the 'theseus' command. Try: theseus app"
