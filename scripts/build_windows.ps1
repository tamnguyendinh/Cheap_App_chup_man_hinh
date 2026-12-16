# scripts/build_windows.ps1
# Build Windows x64 cho QuickCap: khoa bien 0..99, dong bo pyproject.toml/README markers,
# kiem tra tinh, build PyInstaller qua packaging/windows/quickcap.spec (upx=False, allowlist + Gate 1),
# Gate 2A (--audit-payload <= 60 MB), --version, Gate 3 (--self-check), chay test suite,
# dong goi WiX 5 MSI, Assert-MsiMetadata, Gate 2B (--audit-msi <= 25 MB) va tao checksums.txt SHA-256.

param(
    [switch]$SyncOnly,
    [switch]$SkipTests,
    [switch]$Clean
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
Set-Location -LiteralPath $repoRoot

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# Cau hinh thong so cua QuickCap (windows-x64)
$AppDisplayName = "QuickCap"
$AppSlug        = "quickcap"
$TargetArch     = "x64"
$BinaryName     = "quickcap.exe"
$VersionFileRel = "src/quickcap/__init__.py"
$PyprojectRel   = "pyproject.toml"
$MarkerPrefix   = "quickcap"
$ReadmeFiles    = @("README.md", "README_EN.md", "README_VN.md")
$VersionRegex   = 'APP_VERSION\s*=\s*"(?<ver>[^"]+)"'

# Doc va kiem tra chat version chuan tac 0 <= X, Y, Z <= 99 (khong so 0 dan dau)
function Get-RepoVersion {
    $versionFile = Join-Path $repoRoot $VersionFileRel
    if (-not (Test-Path -LiteralPath $versionFile -PathType Leaf)) {
        throw "Thieu file version: $versionFile"
    }
    $content = [System.IO.File]::ReadAllText($versionFile, [System.Text.Encoding]::UTF8)
    $match = [regex]::Match($content, $VersionRegex)
    if (-not $match.Success) {
        throw "Khong doc duoc khai bao APP_VERSION tu $versionFile"
    }
    $verStr = $match.Groups["ver"].Value
    if ($verStr -notmatch '^(?<maj>0|[1-9][0-9]?)\.(?<min>0|[1-9][0-9]?)\.(?<pat>0|[1-9][0-9]?)$') {
        throw "Version '$verStr' trong $versionFile khong hop le: bat buoc dung chuan X.Y.Z voi 0 <= X, Y, Z <= 99 va khong co so 0 dan dau."
    }
    return $verStr
}

function Get-PyprojectVersion {
    $pyprojectPath = Join-Path $repoRoot $PyprojectRel
    if (-not (Test-Path -LiteralPath $pyprojectPath -PathType Leaf)) {
        throw "Thieu file $PyprojectRel"
    }
    $raw = [System.IO.File]::ReadAllText($pyprojectPath, [System.Text.Encoding]::UTF8)
    $m = [regex]::Match($raw, '(?ms)^\[project\]\s*.*?^version\s*=\s*"(?<ver>[^"]+)"')
    if (-not $m.Success) {
        throw "Khong doc duoc truong version trong [project] cua $PyprojectRel"
    }
    return $m.Groups["ver"].Value
}

# Dong bo chuoi version vao pyproject.toml va README*.md (neu co marker)
function Sync-VersionTargets {
    param([string]$Version)

    $pyprojectPath = Join-Path $repoRoot $PyprojectRel
    if (-not (Test-Path -LiteralPath $pyprojectPath -PathType Leaf)) {
        throw "Thieu file $PyprojectRel de dong bo version."
    }
    $pyRaw = [System.IO.File]::ReadAllText($pyprojectPath, [System.Text.Encoding]::UTF8)
    $pyEol = if ($pyRaw.Contains("`r`n")) { "`r`n" } else { "`n" }
    $pyPattern = '(?ms)(^\[project\]\s*.*?^version\s*=\s*")[^"]+(")'
    if (-not [regex]::IsMatch($pyRaw, $pyPattern)) {
        throw "$PyprojectRel khong khop mau khai bao version trong muc [project]."
    }
    $pyUpdated = [regex]::Replace($pyRaw, $pyPattern, "`${1}$Version`${2}", 1)
    $pyUpdated = $pyUpdated -replace "\r?\n", $pyEol
    if ($pyUpdated -cne $pyRaw) {
        [System.IO.File]::WriteAllText($pyprojectPath, $pyUpdated, $utf8NoBom)
    }

    $versionPattern     = "<!-- ${MarkerPrefix}:version:start -->.*?<!-- ${MarkerPrefix}:version:end -->"
    $pkgPattern         = "<!-- ${MarkerPrefix}:package:start -->.*?<!-- ${MarkerPrefix}:package:end -->"
    $packageName        = "$AppSlug-$Version-windows-$TargetArch.msi"
    $versionReplacement = "<!-- ${MarkerPrefix}:version:start -->``$Version``<!-- ${MarkerPrefix}:version:end -->"
    $pkgReplacement     = "<!-- ${MarkerPrefix}:package:start -->``$packageName``<!-- ${MarkerPrefix}:package:end -->"

    foreach ($relPath in $ReadmeFiles) {
        $fullPath = Join-Path $repoRoot $relPath
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            continue
        }
        $raw = [System.IO.File]::ReadAllText($fullPath, [System.Text.Encoding]::UTF8)
        if ($raw -notmatch "<!-- ${MarkerPrefix}:") {
            continue
        }
        $eol = if ($raw.Contains("`r`n")) { "`r`n" } else { "`n" }
        $updated = [regex]::Replace($raw, $versionPattern, $versionReplacement, [System.Text.RegularExpressions.RegexOptions]::Singleline)
        $updated = [regex]::Replace($updated, $pkgPattern, $pkgReplacement, [System.Text.RegularExpressions.RegexOptions]::Singleline)
        $updated = $updated -replace "\r?\n", $eol
        if ($updated -cne $raw) {
            [System.IO.File]::WriteAllText($fullPath, $updated, $utf8NoBom)
        }
    }
}

# Don thu muc build tam an toan trong pham vi repo root (chan path traversal / symlink)
function Remove-SafeBuildDirectory {
    param([string]$RelativePath)
    $target = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $RelativePath))
    if (-not $target.StartsWith($repoRoot + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Duong dan don dep vuot khoi thu muc goc repo: $target"
    }
    if (Test-Path -LiteralPath $target) {
        if ((Get-Item -LiteralPath $target -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "Tu choi xoa qua reparse point/symlink: $target"
        }
        Remove-Item -LiteralPath $target -Recurse -Force -WhatIf:$false
    }
}

# Tinh ma bam SHA-256 cua goi cai dat va ghi ra checksums.txt chuan Unix format
function Write-ChecksumsFile {
    param(
        [string]$ArtifactPath,
        [string]$ChecksumPath
    )
    if (-not (Test-Path -LiteralPath $ArtifactPath -PathType Leaf)) {
        throw "Khong the tao checksums.txt vi thieu artifact: $ArtifactPath"
    }
    $hash = (Get-FileHash -LiteralPath $ArtifactPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $fileName = [System.IO.Path]::GetFileName($ArtifactPath)
    $line = "$hash  $fileName`n"
    [System.IO.File]::WriteAllText($ChecksumPath, $line, $utf8NoBom)
}

function Assert-MsiMetadata {
    param(
        [string]$MsiPath,
        [string]$ExpectedVersion
    )
    if (-not (Test-Path -LiteralPath $MsiPath -PathType Leaf)) {
        throw "Thieu file MSI sau khi build: $MsiPath"
    }
    $msiLen = (Get-Item -LiteralPath $MsiPath).Length
    if ($msiLen -le 0) {
        throw "File MSI rong: $MsiPath"
    }

    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.GetType().InvokeMember("OpenDatabase", "InvokeMethod", $null, $installer, @($MsiPath, 0))
    try {
        $props = @{}
        foreach ($propName in @("ProductName", "ProductVersion", "Manufacturer", "UpgradeCode")) {
            $view = $db.GetType().InvokeMember("OpenView", "InvokeMethod", $null, $db, @("SELECT Value FROM Property WHERE Property='$propName'"))
            $null = $view.GetType().InvokeMember("Execute", "InvokeMethod", $null, $view, $null)
            $rec = $view.GetType().InvokeMember("Fetch", "InvokeMethod", $null, $view, $null)
            if ($null -ne $rec) {
                $props[$propName] = $rec.GetType().InvokeMember("StringData", "GetProperty", $null, $rec, @(1))
            }
            $null = $view.GetType().InvokeMember("Close", "InvokeMethod", $null, $view, $null)
        }
        $expectedMsiVer = "$ExpectedVersion.0"
        if ($props["ProductName"] -cne $AppDisplayName) {
            throw "MSI ProductName khong khop: ky vong '$AppDisplayName', thuc te '$($props['ProductName'])'"
        }
        if ($props["ProductVersion"] -cne $expectedMsiVer) {
            throw "MSI ProductVersion khong khop: ky vong '$expectedMsiVer', thuc te '$($props['ProductVersion'])'"
        }
        Write-Host ">>> Xac thuc MSI metadata PASS: ProductName=$($props['ProductName']), ProductVersion=$($props['ProductVersion']), Manufacturer=$($props['Manufacturer']), Size=$msiLen bytes" -ForegroundColor Gray
    }
    finally {
        if ($db) { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($db) }
        if ($installer) { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($installer) }
    }
}

$Version = Get-RepoVersion
Write-Host ">>> [1/6] Dong bo version $Version cho pyproject.toml va cac muc tieu lien quan..." -ForegroundColor Cyan
Sync-VersionTargets -Version $Version

if ($SyncOnly) {
    Write-Host ">>> [SyncOnly] Da dong bo version $Version thanh cong." -ForegroundColor Green
    exit 0
}

$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    throw "Thieu moi truong .venv tai $venvPython. Hay chay .\scripts\setup_env.ps1 truoc."
}

$specPath         = Join-Path $repoRoot "packaging/windows/quickcap.spec"
$bundlePolicyPath = Join-Path $repoRoot "packaging/windows/bundle_policy.py"
if (-not (Test-Path -LiteralPath $specPath -PathType Leaf)) {
    throw "Thieu PyInstaller spec tai $specPath."
}
if (-not (Test-Path -LiteralPath $bundlePolicyPath -PathType Leaf)) {
    throw "Thieu packaging bundle policy tai $bundlePolicyPath."
}

$wixCmd = Get-Command "wix" -ErrorAction SilentlyContinue
if (-not $wixCmd) {
    throw "Khong tim thay WiX CLI ('wix') trong PATH. Hay cai dat WiX Toolset v5."
}

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $pyiVerOut = (& $venvPython -m PyInstaller --version 2>&1)
    $pyiCheckExit = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prevEap
}
if ($pyiCheckExit -ne 0) {
    throw "Khong tim thay PyInstaller trong .venv. Hay cai dat pyinstaller trong .venv truoc khi build."
}
Write-Host ">>> Toolchain: Python=.venv ($venvPython), PyInstaller=$($pyiVerOut.ToString().Trim()), WiX=$($wixCmd.Source)" -ForegroundColor Gray

Write-Host ">>> [2/6] Chay kiem tra tinh (version parity & python -m compileall)..." -ForegroundColor Cyan
$pyprojVer = Get-PyprojectVersion
if ($pyprojVer -cne $Version) {
    throw "Lech version giua $VersionFileRel ('$Version') va $PyprojectRel ('$pyprojVer')."
}
& $venvPython -m compileall -q src packaging
if ($LASTEXITCODE -ne 0) {
    throw "Kiem tra tinh compileall that bai voi exit code $LASTEXITCODE"
}

Write-Host ">>> [3/6] Chuan bi thu muc build/windows va dist/bin..." -ForegroundColor Cyan
Remove-SafeBuildDirectory -RelativePath "build/windows"
$distBinDir = Join-Path $repoRoot "dist/bin"
if ($Clean) {
    Remove-SafeBuildDirectory -RelativePath "dist"
} elseif (Test-Path -LiteralPath $distBinDir) {
    Get-ChildItem -LiteralPath $distBinDir -Filter "$AppSlug-*-windows-*.msi" -File -ErrorAction SilentlyContinue | Remove-Item -Force -WhatIf:$false
    foreach ($stale in @($BinaryName, "_internal", "checksums.txt")) {
        $stalePath = Join-Path $distBinDir $stale
        if (Test-Path -LiteralPath $stalePath) {
            Remove-Item -LiteralPath $stalePath -Recurse -Force -WhatIf:$false
        }
    }
}
New-Item -ItemType Directory -Path $distBinDir -Force | Out-Null
$buildWinDir = Join-Path $repoRoot "build/windows"
New-Item -ItemType Directory -Path $buildWinDir -Force | Out-Null

$iconPath        = Join-Path $buildWinDir "quickcap.ico"
$versionInfoPath = Join-Path $buildWinDir "version_info.txt"
$pyiDistDir      = Join-Path $buildWinDir "pyinstaller-dist"
$pyiWorkDir      = Join-Path $buildWinDir "pyinstaller-work"
$payloadDir      = Join-Path $pyiDistDir $AppSlug
$packageName     = "$AppSlug-$Version-windows-$TargetArch.msi"
$binaryOut       = Join-Path $distBinDir $BinaryName
$packageOut      = Join-Path $distBinDir $packageName
$checksumOut     = Join-Path $distBinDir "checksums.txt"

Write-Host ">>> [4/6] Build binary Windows x64 (v$Version) qua packaging/windows/quickcap.spec..." -ForegroundColor Cyan
& $venvPython (Join-Path $repoRoot "packaging/windows/generate_icon.py") --output $iconPath
if ($LASTEXITCODE -ne 0) { throw "Tao icon quickcap.ico that bai voi exit code $LASTEXITCODE" }

& $venvPython (Join-Path $repoRoot "packaging/windows/generate_version_info.py") --version $Version --output $versionInfoPath
if ($LASTEXITCODE -ne 0) { throw "Tao version_info.txt that bai voi exit code $LASTEXITCODE" }

$pyiArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--distpath", $pyiDistDir,
    "--workpath", $pyiWorkDir,
    $specPath
)

$prevIconPath = $env:QUICKCAP_ICON_PATH
$prevVersionInfoPath = $env:QUICKCAP_VERSION_INFO_PATH
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $env:QUICKCAP_ICON_PATH = $iconPath
    $env:QUICKCAP_VERSION_INFO_PATH = $versionInfoPath
    & $venvPython @pyiArgs 2>&1 | ForEach-Object { "$_" }
    $pyiExit = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prevEap
    if ($null -eq $prevIconPath) {
        Remove-Item Env:QUICKCAP_ICON_PATH -ErrorAction SilentlyContinue
    } else {
        $env:QUICKCAP_ICON_PATH = $prevIconPath
    }
    if ($null -eq $prevVersionInfoPath) {
        Remove-Item Env:QUICKCAP_VERSION_INFO_PATH -ErrorAction SilentlyContinue
    } else {
        $env:QUICKCAP_VERSION_INFO_PATH = $prevVersionInfoPath
    }
}
if ($pyiExit -ne 0) {
    throw "Build PyInstaller Windows that bai voi exit code $pyiExit"
}

if (-not (Test-Path -LiteralPath (Join-Path $payloadDir $BinaryName) -PathType Leaf)) {
    throw "Thieu binary sau PyInstaller: $payloadDir\$BinaryName"
}

# Stage binary + _internal sang dist/bin de kiem chung truc tiep
Copy-Item -LiteralPath (Join-Path $payloadDir $BinaryName) -Destination $binaryOut -Force
Copy-Item -LiteralPath (Join-Path $payloadDir "_internal") -Destination (Join-Path $distBinDir "_internal") -Recurse -Force

# Gate 2A: Kiem dinh Allowlist/Denylist/Required va Size Budget <= 60 MB tren dist/bin
& $venvPython $bundlePolicyPath --audit-payload $distBinDir
if ($LASTEXITCODE -ne 0) {
    throw "Payload Audit / Size Budget Gate that bai voi exit code $LASTEXITCODE"
}

# Kiem tra binary vua build tra ve dung chuoi version moi (pipe Out-String cho Windows GUI subsystem)
$reportedVersion = (& $binaryOut --version | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "Chay '$binaryOut --version' that bai voi exit code $LASTEXITCODE"
}
if ($reportedVersion -cne "$AppDisplayName $Version") {
    throw "Version binary khong khop: ky vong '$AppDisplayName $Version', thuc te '$reportedVersion'"
}
Write-Host ">>> Xac thuc binary --version PASS: '$reportedVersion'" -ForegroundColor Green

# Gate 3: Frozen Runtime Smoke Gate --self-check (tam bo QT_QPA_PLATFORM de kiem chung qwindows.dll that)
$prevQpa = $env:QT_QPA_PLATFORM
try {
    Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    $selfCheckOut = (& $binaryOut --self-check | Out-String).Trim()
    $selfCheckExit = $LASTEXITCODE
}
finally {
    if ($null -eq $prevQpa) {
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    } else {
        $env:QT_QPA_PLATFORM = $prevQpa
    }
}
if ($selfCheckExit -ne 0) {
    throw "Frozen Runtime Smoke Gate (--self-check) that bai voi exit code ${selfCheckExit}: '$selfCheckOut'"
}
$expectedSelfCheck = "$AppDisplayName $Version SELF_CHECK PASS"
if ($selfCheckOut -cne $expectedSelfCheck) {
    throw "Frozen Runtime Smoke Gate (--self-check) khong khop: ky vong '$expectedSelfCheck', thuc te '$selfCheckOut'"
}
Write-Host ">>> Xac thuc binary --self-check PASS: '$selfCheckOut'" -ForegroundColor Green

if (-not $SkipTests) {
    Write-Host ">>> [5/6] Chay toan bo bo test (.\scripts\test.ps1)..." -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot "test.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Bo test that bai voi exit code $LASTEXITCODE"
    }
} else {
    Write-Host ">>> [5/6] Bo qua bo test (-SkipTests)." -ForegroundColor Yellow
}

Write-Host ">>> [6/6] Dong goi bo cai Windows MSI ($packageName) qua WiX 5 va tao checksums.txt SHA-256..." -ForegroundColor Cyan
$wxsPath = Join-Path $repoRoot "packaging/windows/quickcap.wxs"
$wixArgs = @(
    "build",
    "-arch", $TargetArch,
    "-pdbtype", "none",
    "-d", "AppVersion=$Version",
    "-d", "PayloadDir=$payloadDir",
    "-d", "IconPath=$iconPath",
    "-o", $packageOut,
    $wxsPath
)

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & $wixCmd.Source @wixArgs 2>&1 | ForEach-Object { "$_" }
    $wixExit = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prevEap
}
if ($wixExit -ne 0) {
    throw "Dong goi WiX 5 MSI that bai voi exit code $wixExit"
}

Assert-MsiMetadata -MsiPath $packageOut -ExpectedVersion $Version

# Gate 2B: Kiem dinh MSI Size Budget <= 25 MB
& $venvPython $bundlePolicyPath --audit-msi $packageOut
if ($LASTEXITCODE -ne 0) {
    throw "MSI Size Budget Gate that bai voi exit code $LASTEXITCODE"
}

Write-ChecksumsFile -ArtifactPath $packageOut -ChecksumPath $checksumOut

Write-Host ">>> BUILD WINDOWS HOAN TAT THANH CONG (v$Version)!" -ForegroundColor Green
Get-ChildItem -LiteralPath $distBinDir -File | Select-Object Name, Length, LastWriteTime
