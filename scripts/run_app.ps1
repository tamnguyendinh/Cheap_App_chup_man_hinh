[CmdletBinding()]
param(
    [switch]$Console,
    [switch]$Tray,
    [switch]$DebugLog
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvPythonW = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Virtual environment not found at $VenvPython. Run .\scripts\setup_env.ps1 first."
}

$AppArgs = @("-m", "quickcap")
if ($Tray) {
    $AppArgs += "--tray"
}
if ($DebugLog) {
    $AppArgs += "--debug"
}

if ($Console) {
    Push-Location $RepoRoot
    try {
        & $VenvPython @AppArgs
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
} else {
    if (-not (Test-Path $VenvPythonW)) {
        throw "Windowless interpreter not found at $VenvPythonW. Run .\scripts\setup_env.ps1 -Force."
    }
    Start-Process -FilePath $VenvPythonW -ArgumentList $AppArgs -WorkingDirectory $RepoRoot -WindowStyle Hidden
    exit 0
}
