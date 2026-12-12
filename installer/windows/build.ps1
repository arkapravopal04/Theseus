# Builds Theseus-Setup.exe: the Windows installer for people who'd rather not use a terminal.
# It bundles a pinned uv (checked against its published SHA-256); at install time uv fetches
# Python and theseus-cad from PyPI into the user's own folder, so no admin rights are needed.
#
#   powershell -ExecutionPolicy Bypass -File installer\windows\build.ps1
#
# Output: installer\windows\dist\Theseus-Setup.exe
$ErrorActionPreference = "Stop"
$UvVersion = "0.13.15"
$UvSha256 = "acd56d3aa1f34368c52f7f5d3230abdf3e17f43247c396c0096821f5219b5c6c"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$work = Join-Path $here "work"
New-Item -ItemType Directory -Force $work | Out-Null

$uvExe = Join-Path $work "uv.exe"
if (-not (Test-Path $uvExe)) {
    $zip = Join-Path $work "uv.zip"
    Invoke-WebRequest "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip
    $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $UvSha256) { throw "uv download doesn't match its published checksum ($got)" }
    Expand-Archive $zip -DestinationPath (Join-Path $work "uv") -Force
    Copy-Item (Join-Path $work "uv\uv.exe") $uvExe
}

$iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found (winget install JRSoftware.InnoSetup)" }

$version = (Select-String -Path (Join-Path $here "..\..\theseus\__init__.py") -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
& $iscc "/DAppVersion=$version" (Join-Path $here "theseus.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
