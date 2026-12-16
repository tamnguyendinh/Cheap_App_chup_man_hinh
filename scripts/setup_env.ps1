[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPythonW = Join-Path $VenvDir "Scripts\pythonw.exe"

function Resolve-TargetPython {
    $candidates = @()

    $pyCmd = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyCmd) {
        try {
            $p313 = & $pyCmd.Source -3.13 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $p313) {
                $candidates += $p313.Trim()
            }
        } catch {}
    }

    $pythonCmd = Get-Command "python" -ErrorAction SilentlyContinue
    if ($pythonCmd) {
        try {
            $pPath = & $pythonCmd.Source -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $pPath) {
                $candidates += $pPath.Trim()
            }
        } catch {}
    }

    if ($pyCmd) {
        try {
            $p3 = & $pyCmd.Source -3 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $p3) {
                $candidates += $p3.Trim()
            }
        } catch {}
    }

    foreach ($exe in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path $exe)) {
            continue
        }
        $ver = & $exe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $ver) {
            continue
        }
        $parts = $ver.Trim().Split(".")
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 13)) {
            return $exe
        }
    }

    throw "Python >= 3.13 was not found. Please install Python 3.13+ and retry."
}

$TargetPython = Resolve-TargetPython
Write-Host "[QuickCap] Using base Python: $TargetPython"

if ($Force -and (Test-Path $VenvDir)) {
    Write-Host "[QuickCap] Removing existing .venv (-Force)..."
    Remove-Item -Recurse -Force $VenvDir
}

$UvCmd = Get-Command "uv" -ErrorAction SilentlyContinue
$InstalledWithUv = $false

if ($UvCmd) {
    Write-Host "[QuickCap] Found uv at $($UvCmd.Source). Setting up .venv via uv..."
    try {
        if (-not (Test-Path $VenvPython)) {
            & $UvCmd.Source venv --python $TargetPython $VenvDir
            if ($LASTEXITCODE -ne 0) {
                throw "uv venv exited with code $LASTEXITCODE"
            }
        }
        Push-Location $RepoRoot
        try {
            & $UvCmd.Source pip install --link-mode=copy --python $VenvPython -e ".[dev]"
            if ($LASTEXITCODE -ne 0) {
                throw "uv pip install exited with code $LASTEXITCODE"
            }
        } finally {
            Pop-Location
        }
        $InstalledWithUv = $true
    } catch {
        Write-Warning "[QuickCap] uv setup failed ($($_.Exception.Message)). Falling back to standard venv + pip..."
        if (Test-Path $VenvDir) {
            Remove-Item -Recurse -Force $VenvDir
        }
    }
}

if (-not $InstalledWithUv) {
    Write-Host "[QuickCap] Setting up .venv via python -m venv + pip..."
    if (-not (Test-Path $VenvPython)) {
        & $TargetPython -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) {
            throw "python -m venv exited with code $LASTEXITCODE"
        }
    }
    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        throw "pip upgrade exited with code $LASTEXITCODE"
    }
    Push-Location $RepoRoot
    try {
        & $VenvPython -m pip install -e ".[dev]"
        if ($LASTEXITCODE -ne 0) {
            throw "pip install -e .[dev] exited with code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path $VenvPython)) {
    throw "Expected virtual environment interpreter missing: $VenvPython"
}
if (-not (Test-Path $VenvPythonW)) {
    throw "Expected virtual environment windowless interpreter missing: $VenvPythonW"
}

$InstalledVersion = & $VenvPython -c "import quickcap, PySide6, mss, psutil, pytest; print(f'quickcap={quickcap.APP_VERSION}, PySide6={PySide6.__version__}, mss={mss.__version__}, psutil={psutil.__version__}, pytest={pytest.__version__}')"
if ($LASTEXITCODE -ne 0) {
    throw "Dependency verification inside .venv failed with exit code $LASTEXITCODE"
}

Write-Host "[QuickCap] Environment ready: $InstalledVersion"
exit 0
