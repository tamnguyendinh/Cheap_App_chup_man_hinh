[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PytestArgs
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Virtual environment not found at $VenvPython. Run .\scripts\setup_env.ps1 first."
}

$PreviousQpa = $env:QT_QPA_PLATFORM
if (-not $PreviousQpa) {
    $env:QT_QPA_PLATFORM = "offscreen"
}

Push-Location $RepoRoot
try {
    if ($PytestArgs -and $PytestArgs.Count -gt 0) {
        & $VenvPython -m pytest @PytestArgs
    } else {
        & $VenvPython -m pytest -v
    }
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
    if ($null -eq $PreviousQpa) {
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    } else {
        $env:QT_QPA_PLATFORM = $PreviousQpa
    }
}

exit $exitCode
