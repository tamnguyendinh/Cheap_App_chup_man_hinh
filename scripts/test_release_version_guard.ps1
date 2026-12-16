# scripts/test_release_version_guard.ps1
# Bo kiem thu PowerShell co lap trong .tmp/ bao phu day du ma tran 9 tinh huong (0..99,
# Base-100 rollover, -AllowVersionJump), Cong 2 nguon (change.md + releases/latest),
# quy tac Zero-Code assets/ + -SyncDocsOnly (-SkipTag) va dong bo marker README.md
# cua scripts/bump_version.ps1, scripts/build_windows.ps1 va updater/publish_release_github.ps1.

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$sandboxRoot = Join-Path $repoRoot (".tmp\version_guard_test_" + [Guid]::NewGuid().ToString("N"))
$docsSandboxRoot = Join-Path $repoRoot (".tmp\zerocode_docs_test_" + [Guid]::NewGuid().ToString("N"))

$passed = 0
$failed = 0

function Assert-Case {
    param(
        [string]$Name,
        [bool]$ExpectSuccess,
        [string]$ExpectedPattern,
        [scriptblock]$Action
    )
    $ok = $true
    $output = ""
    try {
        $res = & $Action 2>&1
        $output = ($res | ForEach-Object { "$_" }) -join "`n"
    }
    catch {
        $ok = $false
        $output = $_.Exception.Message
    }

    if ($ExpectSuccess -and -not $ok) {
        $script:failed++
        Write-Host "[FAIL] $Name -> Expected SUCCESS, got ERROR: $output" -ForegroundColor Red
        return
    }
    if (-not $ExpectSuccess -and $ok) {
        $script:failed++
        Write-Host "[FAIL] $Name -> Expected FAILURE, but succeeded: $output" -ForegroundColor Red
        return
    }
    if ($ExpectedPattern -and ($output -notmatch $ExpectedPattern)) {
        $script:failed++
        Write-Host "[FAIL] $Name -> Output did not match /$ExpectedPattern/. Actual: $output" -ForegroundColor Red
        return
    }
    $script:passed++
    Write-Host "[PASS] $Name" -ForegroundColor Green
}

function Parse-StrictBase100Version {
    param([string]$Raw)
    $m = [regex]::Match($Raw, '^(?<maj>0|[1-9][0-9]?)\.(?<min>0|[1-9][0-9]?)\.(?<pat>0|[1-9][0-9]?)$')
    if (-not $m.Success) {
        throw "Version '$Raw' khong hop le theo chuan Base-100 0..99 (X.Y.Z)."
    }
    $maj = [int]$m.Groups["maj"].Value
    $min = [int]$m.Groups["min"].Value
    $pat = [int]$m.Groups["pat"].Value
    return [PSCustomObject]@{
        Major  = $maj
        Minor  = $min
        Patch  = $pat
        String = "$maj.$min.$pat"
    }
}

function Get-RepoAppVersion {
    param([string]$RootPath)
    $initFile = Join-Path $RootPath "src\quickcap\__init__.py"
    if (-not (Test-Path -LiteralPath $initFile -PathType Leaf)) {
        throw "Thieu file version goc cua repo: $initFile"
    }
    $raw = [System.IO.File]::ReadAllText($initFile, [System.Text.Encoding]::UTF8)
    $m = [regex]::Match($raw, 'APP_VERSION\s*=\s*"(?<ver>[^"]+)"')
    if (-not $m.Success) {
        throw "Khong doc duoc APP_VERSION tu $initFile"
    }
    return Parse-StrictBase100Version -Raw $m.Groups["ver"].Value
}

function Get-NextBase100Version {
    param([PSCustomObject]$SemVer)
    $maj = $SemVer.Major
    $min = $SemVer.Minor
    $pat = $SemVer.Patch
    if ($pat -lt 99) {
        $pat++
    } elseif ($min -lt 99) {
        $min++
        $pat = 0
    } elseif ($maj -lt 99) {
        $maj++
        $min = 0
        $pat = 0
    } else {
        throw "Version hien tai ($($SemVer.String)) da cham tran toi da 99.99.99; khong the tinh version ke tiep."
    }
    return Parse-StrictBase100Version -Raw "$maj.$min.$pat"
}

function Get-PrevBase100Version {
    param([PSCustomObject]$SemVer)
    $maj = $SemVer.Major
    $min = $SemVer.Minor
    $pat = $SemVer.Patch
    if ($pat -gt 0) {
        $pat--
    } elseif ($min -gt 0) {
        $min--
        $pat = 99
    } elseif ($maj -gt 0) {
        $maj--
        $min = 99
        $pat = 99
    } else {
        return $null
    }
    return Parse-StrictBase100Version -Raw "$maj.$min.$pat"
}

function Reset-SandboxFixture {
    param(
        [string]$CurrentVer,
        [string]$ChangeMdContent
    )
    $initPath = Join-Path $sandboxRoot "src\quickcap\__init__.py"
    $pyprojPath = Join-Path $sandboxRoot "pyproject.toml"
    $changePath = Join-Path $sandboxRoot "change.md"

    [System.IO.File]::WriteAllText($initPath, "APP_NAME = `"QuickCap`"`nAPP_VERSION = `"$CurrentVer`"`n", $utf8NoBom)
    [System.IO.File]::WriteAllText($pyprojPath, "[project]`nname = `"quickcap`"`nversion = `"$CurrentVer`"`n", $utf8NoBom)
    [System.IO.File]::WriteAllText($changePath, $ChangeMdContent, $utf8NoBom)
}

function Invoke-IsolatedPsScript {
    param(
        [string]$ScriptPath,
        [string[]]$ArgList,
        [string]$FakeGhDir
    )
    $origPath = $env:PATH
    try {
        if ($FakeGhDir) {
            $env:PATH = "$FakeGhDir;$origPath"
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ScriptPath @ArgList 2>&1
            $code = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        $text = ($out | ForEach-Object { "$_" }) -join "`n"
        if ($code -ne 0) {
            throw $text
        }
        return $text
    }
    finally {
        $env:PATH = $origPath
    }
}

try {
    New-Item -ItemType Directory -Path (Join-Path $sandboxRoot "scripts") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $sandboxRoot "updater") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $sandboxRoot "src\quickcap") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $sandboxRoot "fake_gh") -Force | Out-Null

    Copy-Item -LiteralPath (Join-Path $repoRoot "scripts\bump_version.ps1") -Destination (Join-Path $sandboxRoot "scripts\bump_version.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "scripts\build_windows.ps1") -Destination (Join-Path $sandboxRoot "scripts\build_windows.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "updater\publish_release_github.ps1") -Destination (Join-Path $sandboxRoot "updater\publish_release_github.ps1") -Force

    $bumpScript = Join-Path $sandboxRoot "scripts\bump_version.ps1"
    $buildScript = Join-Path $sandboxRoot "scripts\build_windows.ps1"
    $pubScript = Join-Path $sandboxRoot "updater\publish_release_github.ps1"
    $fakeGhDir = Join-Path $sandboxRoot "fake_gh"
    $fakeGhCmd = Join-Path $fakeGhDir "gh.cmd"

    # Case 1: Sequential patch 1.5.6 -> 1.5.7 (ALLOW without flag)
    Reset-SandboxFixture -CurrentVer "1.5.6" -ChangeMdContent "## [Version 1.5.7] - 2026-12-12: Patch`n- Fix`n`n## [Version 1.5.6] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #1: Sequential patch 1.5.6 -> 1.5.7 allowed" -ExpectSuccess $true -ExpectedPattern "1\.5\.6 -> 1\.5\.7" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
    }

    # Case 2a: Base-100 rollover 1.5.99 -> 1.6.0 (ALLOW without flag)
    Reset-SandboxFixture -CurrentVer "1.5.99" -ChangeMdContent "## [Version 1.6.0] - 2026-12-12: Rollover`n- Rollover`n`n## [Version 1.5.99] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #2a: Base-100 rollover 1.5.99 -> 1.6.0 allowed without flag" -ExpectSuccess $true -ExpectedPattern "1\.5\.99 -> 1\.6\.0" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
    }

    # Case 2b: Base-100 rollover 1.99.99 -> 2.0.0 (ALLOW without flag)
    Reset-SandboxFixture -CurrentVer "1.99.99" -ChangeMdContent "## [Version 2.0.0] - 2026-12-12: Rollover`n- Rollover`n`n## [Version 1.99.99] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #2b: Base-100 rollover 1.99.99 -> 2.0.0 allowed without flag" -ExpectSuccess $true -ExpectedPattern "1\.99\.99 -> 2\.0\.0" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
    }

    # Case 3a: Patch skip 2.1.0 -> 2.1.2 without flag (BLOCK)
    Reset-SandboxFixture -CurrentVer "2.1.0" -ChangeMdContent "## [Version 2.1.2] - 2026-12-12: Skip`n- Skip`n`n## [Version 2.1.0] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #3a: Patch jump 2.1.0 -> 2.1.2 blocked without flag" -ExpectSuccess $false -ExpectedPattern "VERSION JUMP BLOCKED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "2.1.2", "-NoCommit", "-SkipTests")
    }

    # Case 3b: Patch skip 2.1.0 -> 2.1.2 WITH -AllowVersionJump (ALLOW + WARN)
    Assert-Case -Name "Matrix #3b: Patch jump 2.1.0 -> 2.1.2 allowed with -AllowVersionJump" -ExpectSuccess $true -ExpectedPattern "EXPLICIT VERSION JUMP AUTHORIZED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "2.1.2", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }

    # Case 4: Early minor jump 2.1.0 -> 2.2.0 blocked without flag, allowed with flag
    Reset-SandboxFixture -CurrentVer "2.1.0" -ChangeMdContent "## [Version 2.2.0] - 2026-12-12: Minor`n- Minor`n`n## [Version 2.1.0] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #4a: Minor jump 2.1.0 -> 2.2.0 blocked without flag" -ExpectSuccess $false -ExpectedPattern "VERSION JUMP BLOCKED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "minor", "-NoCommit", "-SkipTests")
    }
    Assert-Case -Name "Matrix #4b: Minor jump 2.1.0 -> 2.2.0 allowed with -AllowVersionJump" -ExpectSuccess $true -ExpectedPattern "EXPLICIT VERSION JUMP AUTHORIZED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "minor", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }

    # Case 5: Major jump 2.1.0 -> 3.0.0 blocked without flag, allowed with flag
    Reset-SandboxFixture -CurrentVer "2.1.0" -ChangeMdContent "## [Version 3.0.0] - 2026-12-12: Major`n- Major`n`n## [Version 2.1.0] - 2026-12-11: Prev`n- Init`n"
    Assert-Case -Name "Matrix #5a: Major jump 2.1.0 -> 3.0.0 blocked without flag" -ExpectSuccess $false -ExpectedPattern "VERSION JUMP BLOCKED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "major", "-NoCommit", "-SkipTests")
    }
    Assert-Case -Name "Matrix #5b: Major jump 2.1.0 -> 3.0.0 allowed with -AllowVersionJump" -ExpectSuccess $true -ExpectedPattern "EXPLICIT VERSION JUMP AUTHORIZED" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "major", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }

    # Case 6: Over 99 ceiling & leading zeros & 99.99.99 ceiling (ALWAYS BLOCK even with -AllowVersionJump)
    Reset-SandboxFixture -CurrentVer "1.5.99" -ChangeMdContent "## [Version 1.5.100] - 2026-12-12: Bad`n- Bad`n"
    Assert-Case -Name "Matrix #6a: Ceiling >99 (1.5.100) rejected even with -AllowVersionJump" -ExpectSuccess $false -ExpectedPattern "khong hop le" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "1.5.100", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }
    Assert-Case -Name "Matrix #6b: Leading zero (01.6.0) rejected even with -AllowVersionJump" -ExpectSuccess $false -ExpectedPattern "khong hop le" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "01.6.0", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }
    Reset-SandboxFixture -CurrentVer "99.99.99" -ChangeMdContent "## [Version 99.99.99] - 2026-12-12: Max`n- Max`n"
    Assert-Case -Name "Matrix #6c: Hard ceiling at 99.99.99 blocks -Part patch" -ExpectSuccess $false -ExpectedPattern "99\.99\.99" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Part", "patch", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }
    Reset-SandboxFixture -CurrentVer "01.0.0" -ChangeMdContent "## [Version 01.0.0] - 2026-12-12: Bad`n- Bad`n"
    Assert-Case -Name "Matrix #6d: build_windows.ps1 rejects invalid 0..99 source version" -ExpectSuccess $false -ExpectedPattern "khong hop le" -Action {
        Invoke-IsolatedPsScript -ScriptPath $buildScript -ArgList @("-SyncOnly")
    }

    # Case 7: Same or downgrade (ALWAYS BLOCK even with -AllowVersionJump)
    Reset-SandboxFixture -CurrentVer "2.1.0" -ChangeMdContent "## [Version 2.1.0] - 2026-12-12: Same`n- Same`n"
    Assert-Case -Name "Matrix #7a: Same version 2.1.0 -> 2.1.0 rejected even with flag" -ExpectSuccess $false -ExpectedPattern "phai lon hon han" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "2.1.0", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }
    Assert-Case -Name "Matrix #7b: Downgrade 2.1.0 -> 2.0.9 rejected even with flag" -ExpectSuccess $false -ExpectedPattern "phai lon hon han" -Action {
        Invoke-IsolatedPsScript -ScriptPath $bumpScript -ArgList @("-Version", "2.0.9", "-AllowVersionJump", "-NoCommit", "-SkipTests")
    }

    # Case 8: Manual edit bypass caught by Source 1 (change.md) and Source 2 (GitHub releases/latest)
    # 8a: Bottom-insert in change.md blocked fail-fast
    Reset-SandboxFixture -CurrentVer "0.1.1" -ChangeMdContent "## [Version 0.1.0] - 2026-12-11: Top`n- Old`n`n## [Version 0.1.1] - 2026-12-12: Bottom`n- New`n"
    Assert-Case -Name "Matrix #8a: Source 1 anti-bottom-insert blocks publish fail-fast" -ExpectSuccess $false -ExpectedPattern "CONG CHONG CHEN DAY" -Action {
        Invoke-IsolatedPsScript -ScriptPath $pubScript -ArgList @("-SkipBuild", "-DryRun")
    }

    # 8b: Manual jump in source + change.md caught by Source 1 without flag
    Reset-SandboxFixture -CurrentVer "0.2.0" -ChangeMdContent "## [Version 0.2.0] - 2026-12-12: Jump`n- Jump`n`n## [Version 0.1.0] - 2026-12-11: Prev`n- Old`n"
    Assert-Case -Name "Matrix #8b: Source 1 blocks manual jump 0.1.0 -> 0.2.0 without flag" -ExpectSuccess $false -ExpectedPattern "VERSION JUMP BLOCKED \[Source 1" -Action {
        Invoke-IsolatedPsScript -ScriptPath $pubScript -ArgList @("-SkipBuild", "-DryRun")
    }

    # 8c: Source 2 (mocked gh returning v0.1.0 live) blocks manual jump 0.1.0 -> 0.1.2 when change.md was forged
    $fakeGhScript = @'
@echo off
if "%1"=="auth" exit /b 0
if "%1"=="repo" (
    echo false
    exit /b 0
)
if "%1"=="api" (
    echo v0.1.0
    exit /b 0
)
exit /b 1
'@
    [System.IO.File]::WriteAllText($fakeGhCmd, $fakeGhScript, $utf8NoBom)
    Reset-SandboxFixture -CurrentVer "0.1.2" -ChangeMdContent "## [Version 0.1.2] - 2026-12-12: Single forged`n- Jump`n"
    Assert-Case -Name "Matrix #8c: Source 2 blocks jump vs live v0.1.0 even if change.md has 1 entry" -ExpectSuccess $false -ExpectedPattern "VERSION JUMP BLOCKED \[Source 2" -Action {
        Invoke-IsolatedPsScript -ScriptPath $pubScript -ArgList @("-SkipBuild", "-DryRun") -FakeGhDir $fakeGhDir
    }

    # 8d: Source 2 blocks downgrade vs live v0.2.0 even with -AllowVersionJump
    $fakeGhDowngrade = @'
@echo off
if "%1"=="auth" exit /b 0
if "%1"=="repo" (
    echo false
    exit /b 0
)
if "%1"=="api" (
    echo v0.2.0
    exit /b 0
)
exit /b 1
'@
    [System.IO.File]::WriteAllText($fakeGhCmd, $fakeGhDowngrade, $utf8NoBom)
    Reset-SandboxFixture -CurrentVer "0.1.1" -ChangeMdContent "## [Version 0.1.1] - 2026-12-12: Lower`n- Lower`n`n## [Version 0.1.0] - 2026-12-11: Prev`n- Prev`n"
    Assert-Case -Name "Matrix #8d: Source 2 blocks downgrade 0.1.1 < live 0.2.0 even with flag" -ExpectSuccess $false -ExpectedPattern "VERSION GUARD FAILED \[Source 2" -Action {
        Invoke-IsolatedPsScript -ScriptPath $pubScript -ArgList @("-SkipBuild", "-DryRun", "-AllowVersionJump") -FakeGhDir $fakeGhDir
    }

    # Case 9: Idempotent retry when target == live passes Jump Gate (proceeds to artifact/immutability checks)
    $fakeGhSame = @'
@echo off
if "%1"=="auth" exit /b 0
if "%1"=="repo" (
    echo false
    exit /b 0
)
if "%1"=="api" (
    echo v0.1.1
    exit /b 0
)
exit /b 1
'@
    [System.IO.File]::WriteAllText($fakeGhCmd, $fakeGhSame, $utf8NoBom)
    Reset-SandboxFixture -CurrentVer "0.1.1" -ChangeMdContent "## [Version 0.1.1] - 2026-12-12: Retry`n- Retry`n`n## [Version 0.1.0] - 2026-12-11: Prev`n- Prev`n"
    Assert-Case -Name "Matrix #9: target == live passes Source 2 Jump Gate (reaches artifact check)" -ExpectSuccess $false -ExpectedPattern "khop ban live hien tai" -Action {
        Invoke-IsolatedPsScript -ScriptPath $pubScript -ArgList @("-SkipBuild", "-DryRun") -FakeGhDir $fakeGhDir
    }

    # --- Zero-Code assets/, -SyncDocsOnly (-SkipTag) & README.md marker sync tests (dedicated git sandbox) ---
    $repoVerSV = Get-RepoAppVersion -RootPath $repoRoot
    $repoVersion = $repoVerSV.String
    $prevVerSV = Get-PrevBase100Version -SemVer $repoVerSV
    $nextVerSV = Get-NextBase100Version -SemVer $repoVerSV
    $nextVersion = $nextVerSV.String
    $nextVersionToken = $nextVersion.Replace(".", "_")

    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "scripts") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "updater") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "src\quickcap") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "assets") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "outside_assets") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $docsSandboxRoot "fake_gh") -Force | Out-Null

    Copy-Item -LiteralPath (Join-Path $repoRoot "scripts\bump_version.ps1") -Destination (Join-Path $docsSandboxRoot "scripts\bump_version.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "scripts\build_windows.ps1") -Destination (Join-Path $docsSandboxRoot "scripts\build_windows.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "updater\publish_release_github.ps1") -Destination (Join-Path $docsSandboxRoot "updater\publish_release_github.ps1") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "README.md") -Destination (Join-Path $docsSandboxRoot "README.md") -Force
    Copy-Item -LiteralPath (Join-Path $repoRoot "assets\quickcap-ui.png") -Destination (Join-Path $docsSandboxRoot "assets\quickcap-ui.png") -Force

    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "src\quickcap\__init__.py"), "APP_NAME = `"QuickCap`"`nAPP_VERSION = `"$repoVersion`"`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "src\quickcap\secret.py"), "SECRET = True`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "pyproject.toml"), "[project]`nname = `"quickcap`"`nversion = `"$repoVersion`"`n", $utf8NoBom)
    $docsInitialChangeMd = if ($null -ne $prevVerSV) {
        "## [Version $repoVersion] - 2026-12-14: Current`n- Current`n`n## [Version $($prevVerSV.String)] - 2026-12-13: Prev`n- Prev`n"
    } else {
        "## [Version $repoVersion] - 2026-12-14: Current`n- Current`n"
    }
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "change.md"), $docsInitialChangeMd, $utf8NoBom)

    # Plant non-image files inside assets/ and an NTFS junction pointing outside assets/
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "assets\evil.py"), "print('leak')`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "assets\helper.ps1"), "Write-Host 'leak'`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "assets\Thumbs.db"), "thumb-cache`n", $utf8NoBom)
    Copy-Item -LiteralPath (Join-Path $repoRoot "assets\quickcap-ui.png") -Destination (Join-Path $docsSandboxRoot "outside_assets\leaked.png") -Force

    $junctionPath = Join-Path $docsSandboxRoot "assets\linked_dir"
    $outsideTarget = Join-Path $docsSandboxRoot "outside_assets"
    $null = & cmd.exe /c "mklink /J `"$junctionPath`" `"$outsideTarget`"" 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Khong tao duoc directory junction trong sandbox de kiem thu chong reparse point."
    }

    & git -C $docsSandboxRoot init --quiet
    if ($LASTEXITCODE -ne 0) { throw "git init trong docs sandbox that bai." }
    & git -C $docsSandboxRoot config user.name "QuickCap Guard Test"
    & git -C $docsSandboxRoot config user.email "guard-test@quickcap.local"

    $docsBumpScript = Join-Path $docsSandboxRoot "scripts\bump_version.ps1"
    $docsBuildScript = Join-Path $docsSandboxRoot "scripts\build_windows.ps1"
    $docsPubScript = Join-Path $docsSandboxRoot "updater\publish_release_github.ps1"
    $docsFakeGhDir = Join-Path $docsSandboxRoot "fake_gh"
    $docsFakeGhCmd = Join-Path $docsFakeGhDir "gh.cmd"

    $fakeGhPublic = @'
@echo off
if "%1"=="auth" exit /b 0
if "%1"=="repo" (
    echo false
    exit /b 0
)
exit /b 1
'@
    [System.IO.File]::WriteAllText($docsFakeGhCmd, $fakeGhPublic, $utf8NoBom)

    # Case 10a: -SyncDocsOnly and -StageOnly are mutually exclusive (fail-fast)
    Assert-Case -Name "Zero-Code #10a: -SyncDocsOnly combined with -StageOnly rejected fail-fast" -ExpectSuccess $false -ExpectedPattern "loai tru lan nhau" -Action {
        Invoke-IsolatedPsScript -ScriptPath $docsPubScript -ArgList @("-SyncDocsOnly", "-StageOnly", "-DryRun") -FakeGhDir $docsFakeGhDir
    }

    # Case 10b: -SyncDocsOnly -DryRun builds orphan Zero-Code commit with ONLY [assets/quickcap-ui.png, change.md, README.md], skips tag, filters evil.py/ps1/Thumbs.db/junction
    Assert-Case -Name "Zero-Code #10b: -SyncDocsOnly -DryRun stages exact 3 Zero-Code files, filters code/junction, sets -SkipTag" -ExpectSuccess $true -ExpectedPattern "VERIFIED_3_BLOBS_0_PARENTS_SKIP_TAG" -Action {
        $out = Invoke-IsolatedPsScript -ScriptPath $docsPubScript -ArgList @("-SyncDocsOnly", "-DryRun") -FakeGhDir $docsFakeGhDir
        if ($out -notmatch 'files: assets/quickcap-ui\.png, change\.md, README\.md') {
            throw "Danh sach file DryRun khong dung: $out"
        }
        if ($out -notmatch 'Bo qua push tag \(-SkipTag\)') {
            throw "Thieu xac nhan -SkipTag trong DryRun output: $out"
        }
        if ($out -match 'refs/tags/v') {
            throw "Phat hien lenh push tag khi dang o che do -SyncDocsOnly: $out"
        }
        $shaMatch = [regex]::Match($out, 'Zero-Code orphan commit:\s*(?<sha>[0-9a-f]{40})')
        if (-not $shaMatch.Success) {
            throw "Khong trich xuat duoc SHA orphan commit tu output: $out"
        }
        $commitSha = $shaMatch.Groups["sha"].Value
        $parentTokens = ((& git -C $docsSandboxRoot rev-list --parents -n 1 $commitSha) -split '\s+') | Where-Object { $_ -ne "" }
        if ($parentTokens.Count -ne 1) {
            throw "Commit Zero-Code khong phai orphan (parents=$($parentTokens.Count - 1))."
        }
        $treeFiles = @(& git -C $docsSandboxRoot -c core.quotepath=false ls-tree -r --name-only $commitSha | Sort-Object -CaseSensitive)
        $expectedTree = @("assets/quickcap-ui.png", "change.md", "README.md")
        if (($treeFiles -join "|") -cne ($expectedTree -join "|")) {
            throw "Cay blob trong orphan commit khong khop: [$($treeFiles -join ', ')]"
        }
        $commitMsg = (& git -C $docsSandboxRoot log -1 --pretty=%B $commitSha).Trim()
        $expectedCommitMsg = "Docs: sync public README and assets (v$repoVersion)"
        if ($commitMsg -cne $expectedCommitMsg) {
            throw "Commit message khong khop: '$commitMsg' (ky vong '$expectedCommitMsg')"
        }
        return "VERIFIED_3_BLOBS_0_PARENTS_SKIP_TAG ($commitSha)"
    }

    # Case 10c: -SyncDocsOnly fails closed when target repository is private
    $fakeGhPrivate = @'
@echo off
if "%1"=="auth" exit /b 0
if "%1"=="repo" (
    echo true
    exit /b 0
)
exit /b 1
'@
    [System.IO.File]::WriteAllText($docsFakeGhCmd, $fakeGhPrivate, $utf8NoBom)
    Assert-Case -Name "Zero-Code #10c: -SyncDocsOnly fails closed when target repo is private" -ExpectSuccess $false -ExpectedPattern "CONG BAO MAT" -Action {
        Invoke-IsolatedPsScript -ScriptPath $docsPubScript -ArgList @("-SyncDocsOnly", "-DryRun") -FakeGhDir $docsFakeGhDir
    }

    # Case 11a: Real README.md markers are idempotent under build_windows.ps1 -SyncOnly (UTF-8 no BOM)
    Assert-Case -Name "README #11a: build_windows.ps1 -SyncOnly preserves exact README.md markers at $repoVersion (UTF-8 no BOM)" -ExpectSuccess $true -ExpectedPattern "README_SYNC_IDEMPOTENT_OK" -Action {
        $sandboxReadme = Join-Path $docsSandboxRoot "README.md"
        $beforeHash = (Get-FileHash -LiteralPath $sandboxReadme -Algorithm SHA256).Hash
        $null = Invoke-IsolatedPsScript -ScriptPath $docsBuildScript -ArgList @("-SyncOnly")
        $afterHash = (Get-FileHash -LiteralPath $sandboxReadme -Algorithm SHA256).Hash
        if ($beforeHash -cne $afterHash) {
            throw "build_windows.ps1 -SyncOnly lam bien doi README.md du version dang khop $repoVersion."
        }
        $bytes = [System.IO.File]::ReadAllBytes($sandboxReadme)
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
            throw "README.md chua UTF-8 BOM."
        }
        $readmeText = [System.IO.File]::ReadAllText($sandboxReadme, [System.Text.Encoding]::UTF8)
        $expectedVerMarker = '<!-- quickcap:version:start -->`{0}`<!-- quickcap:version:end -->' -f $repoVersion
        $expectedPkgMarker = '<!-- quickcap:package:start -->`quickcap-{0}-windows-x64.msi`<!-- quickcap:package:end -->' -f $repoVersion
        if (-not $readmeText.Contains($expectedVerMarker)) {
            throw "README.md khong chua dung version marker cho $repoVersion."
        }
        if (-not $readmeText.Contains($expectedPkgMarker)) {
            throw "README.md khong chua dung package marker cho quickcap-$repoVersion-windows-x64.msi."
        }
        return "README_SYNC_IDEMPOTENT_OK"
    }

    # Case 11b: bump_version.ps1 + build_windows.ps1 -SyncOnly updates README.md version & package markers cleanly without altering prose/image or adding BOM
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "change.md"), "## [Version $nextVersion] - 2026-12-15: Next`n- Next`n`n## [Version $repoVersion] - 2026-12-14: Prev`n- Prev`n", $utf8NoBom)
    Assert-Case -Name "README #11b: bump_version.ps1 + build_windows.ps1 -SyncOnly updates README.md markers ($repoVersion -> $nextVersion, UTF-8 no BOM)" -ExpectSuccess $true -ExpectedPattern ("README_MARKERS_BUMPED_" + [regex]::Escape($nextVersionToken)) -Action {
        $sandboxReadme = Join-Path $docsSandboxRoot "README.md"
        $beforeReadme = [System.IO.File]::ReadAllText($sandboxReadme, [System.Text.Encoding]::UTF8)
        $null = Invoke-IsolatedPsScript -ScriptPath $docsBumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
        $updatedBytes = [System.IO.File]::ReadAllBytes($sandboxReadme)
        if ($updatedBytes.Length -ge 3 -and $updatedBytes[0] -eq 0xEF -and $updatedBytes[1] -eq 0xBB -and $updatedBytes[2] -eq 0xBF) {
            throw "README.md bi chen UTF-8 BOM sau khi dong bo len $nextVersion."
        }
        $updatedReadme = [System.IO.File]::ReadAllText($sandboxReadme, [System.Text.Encoding]::UTF8)
        $expectedVerMarker = '<!-- quickcap:version:start -->`{0}`<!-- quickcap:version:end -->' -f $nextVersion
        $expectedPkgName = "quickcap-$nextVersion-windows-x64.msi"
        $expectedPkgMarker = '<!-- quickcap:package:start -->`{0}`<!-- quickcap:package:end -->' -f $expectedPkgName
        if (-not $updatedReadme.Contains($expectedVerMarker)) {
            throw "Version marker trong README.md khong duoc dong bo len $nextVersion."
        }
        if (-not $updatedReadme.Contains($expectedPkgMarker)) {
            throw "Package marker trong README.md khong duoc dong bo len $expectedPkgName."
        }
        if (-not $updatedReadme.Contains('src="assets/quickcap-ui.png"')) {
            throw "Lien ket anh giao dien assets/quickcap-ui.png trong README.md bi bien doi sau khi dong bo."
        }
        $verMarkerPattern = '<!-- quickcap:version:start -->.*?<!-- quickcap:version:end -->'
        $pkgMarkerPattern = '<!-- quickcap:package:start -->.*?<!-- quickcap:package:end -->'
        $expectedReadme = [regex]::Replace($beforeReadme, $verMarkerPattern, $expectedVerMarker, [System.Text.RegularExpressions.RegexOptions]::Singleline)
        $expectedReadme = [regex]::Replace($expectedReadme, $pkgMarkerPattern, $expectedPkgMarker, [System.Text.RegularExpressions.RegexOptions]::Singleline)
        if ($updatedReadme -cne $expectedReadme) {
            throw "Noi dung prose/dinh dang ngoai 2 marker trong README.md bi thay doi ngoai y muon khi dong bo len $nextVersion."
        }
        $updatedPyproj = [System.IO.File]::ReadAllText((Join-Path $docsSandboxRoot "pyproject.toml"), [System.Text.Encoding]::UTF8)
        if ($updatedPyproj -notmatch ("(?m)^version\s*=\s*`"" + [regex]::Escape($nextVersion) + "`"\s*$")) {
            throw "pyproject.toml trong sandbox khong duoc dong bo len $nextVersion."
        }
        return "README_MARKERS_BUMPED_$nextVersionToken"
    }

    # Case 11c: bump_version.ps1 fails closed when README.md is missing package or version marker
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "src\quickcap\__init__.py"), "APP_NAME = `"QuickCap`"`nAPP_VERSION = `"$repoVersion`"`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "pyproject.toml"), "[project]`nname = `"quickcap`"`nversion = `"$repoVersion`"`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $docsSandboxRoot "change.md"), "## [Version $nextVersion] - 2026-12-15: BadReadme`n- Bad`n`n## [Version $repoVersion] - 2026-12-14: Prev`n- Prev`n", $utf8NoBom)
    Assert-Case -Name "README #11c: bump_version.ps1 fails closed when README.md is missing package or version marker" -ExpectSuccess $false -ExpectedPattern "dung 1 version marker va 1 package marker \(hien tim thay version=0, package=1\)" -Action {
        $sandboxReadme = Join-Path $docsSandboxRoot "README.md"
        $onlyVerReadme = "# QuickCap`n" + ('<!-- quickcap:version:start -->`{0}`<!-- quickcap:version:end -->' -f $repoVersion) + "`n"
        [System.IO.File]::WriteAllText($sandboxReadme, $onlyVerReadme, $utf8NoBom)
        $missingPkgRejected = $false
        try {
            $null = Invoke-IsolatedPsScript -ScriptPath $docsBumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
        }
        catch {
            $errMsg = $_.Exception.Message
            if ($errMsg -notmatch 'dung 1 version marker va 1 package marker \(hien tim thay version=1, package=0\)') {
                throw "UNEXPECTED_MISSING_PACKAGE_ERROR: $errMsg"
            }
            $missingPkgRejected = $true
        }
        if (-not $missingPkgRejected) {
            return "UNEXPECTED_SUCCESS_MISSING_PACKAGE_MARKER"
        }

        $onlyPkgReadme = "# QuickCap`n" + ('<!-- quickcap:package:start -->`quickcap-{0}-windows-x64.msi`<!-- quickcap:package:end -->' -f $repoVersion) + "`n"
        [System.IO.File]::WriteAllText($sandboxReadme, $onlyPkgReadme, $utf8NoBom)
        Invoke-IsolatedPsScript -ScriptPath $docsBumpScript -ArgList @("-Part", "patch", "-NoCommit", "-SkipTests")
    }

    Write-Host "`n>>> VERSION GUARD TEST SUMMARY: $passed passed, $failed failed." -ForegroundColor Cyan
    if ($failed -gt 0) {
        exit 1
    }
    exit 0
}
finally {
    if (Test-Path -LiteralPath $sandboxRoot) {
        Remove-Item -LiteralPath $sandboxRoot -Recurse -Force -WhatIf:$false -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $docsSandboxRoot) {
        $junc = Join-Path $docsSandboxRoot "assets\linked_dir"
        if (Test-Path -LiteralPath $junc) {
            $null = & cmd.exe /c "rmdir `"$junc`"" 2>&1
        }
        Remove-Item -LiteralPath $docsSandboxRoot -Recurse -Force -WhatIf:$false -ErrorAction SilentlyContinue
    }
}
