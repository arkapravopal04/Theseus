# One-line install of theseus on Windows, for people at home in a terminal:
#   irm https://github.com/arkapravopal04/Theseus/releases/latest/download/install.ps1 | iex
# Installs uv (Astral's official installer) if it's missing, then theseus-cad with its own Python,
# then offers `theseus setup` (git, GitHub, AI tools; nothing changes without a yes).
# Prefer a normal installer? Download Theseus-Setup.exe from the same release page.
$ErrorActionPreference = "Stop"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (https://docs.astral.sh/uv/)..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
uv tool install --python 3.12 --upgrade theseus-cad
if ($LASTEXITCODE -ne 0) { throw "uv couldn't install theseus-cad" }
uv tool update-shell | Out-Null
$theseus = Join-Path (uv tool dir --bin) "theseus.exe"
& $theseus --version
Write-Host ""
& $theseus setup
Write-Host "`nOpen a new terminal for the 'theseus' command. Try: theseus app"
