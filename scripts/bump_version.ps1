# scripts/bump_version.ps1
# Bump version cho QuickCap theo khoa bien 0..99 + tu cuon Base-100 + cong -AllowVersionJump,
# kiem tra change.md, dong bo pyproject.toml (va marker README neu co), chay test suite va tao commit bump version.

param(
    [Parameter(Mandatory = $false)]
    [string]$Version,

    [Parameter(Mandatory = $false)]
    [ValidateSet("major", "minor", "patch")]
    [string]$Part,

    [switch]$AllowVersionJump,
    [switch]$NoCommit,
    [switch]$SkipTests
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
Set-Location -LiteralPath $repoRoot

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# Cau hinh thong so cua QuickCap
$VersionFileRel   = "src/quickcap/__init__.py"
$PyprojectRel     = "pyproject.toml"
$ChangelogRel     = "change.md"
$ReadmeFiles      = @("README.md", "README_EN.md", "README_VN.md")
$MarkerPrefix     = "quickcap"
$VersionReadRegex = 'APP_VERSION\s*=\s*"(?<ver>[^"]+)"'
$VersionReplRegex = '(APP_VERSION\s*=\s*")[^"]+(")'

# Quy chuan bat bien 0 <= Major, Minor, Patch <= 99 (dung 3 nhom so nguyen, khong so 0 dan dau)
$StrictVersion99Pattern = '^(?<maj>0|[1-9][0-9]?)\.(?<min>0|[1-9][0-9]?)\.(?<pat>0|[1-9][0-9]?)$'

function Parse-StrictSemVer {
    param([string]$Raw)
    if ([string]::IsNullOrWhiteSpace($Raw)) {
        throw "Version khong hop le (rong): bat buoc dung chuan X.Y.Z voi 0 <= X, Y, Z <= 99 va khong co so 0 dan dau."
    }
    $m = [regex]::Match($Raw, $StrictVersion99Pattern)
    if (-not $m.Success) {
        throw "Version '$Raw' khong hop le: bat buoc dung chuan X.Y.Z voi 0 <= X, Y, Z <= 99, khong co so 0 dan dau, khong tien to 'v' hay hau to."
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

function Compare-StrictSemVer {
    param(
        [PSCustomObject]$A,
        [PSCustomObject]$B
    )
    if ($A.Major -ne $B.Major) { return [System.Math]::Sign($A.Major - $B.Major) }
    if ($A.Minor -ne $B.Minor) { return [System.Math]::Sign($A.Minor - $B.Minor) }
    if ($A.Patch -ne $B.Patch) { return [System.Math]::Sign($A.Patch - $B.Patch) }
    return 0
}

# Buoc tuan tu mac dinh (tu cuon Base-100 tai .99, chan cung tai 99.99.99)
function Get-NextSequentialVersion {
    param([PSCustomObject]$CurrentSV)
    $maj = $CurrentSV.Major
    $min = $CurrentSV.Minor
    $pat = $CurrentSV.Patch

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
        throw "Version hien tai da cham tran toi da 99.99.99; khong the tang them phien ban nao nua."
    }
    return Parse-StrictSemVer -Raw "$maj.$min.$pat"
}

function Get-TargetSemVer {
    param(
        [PSCustomObject]$CurrentSV,
        [string]$RequestedVersion,
        [string]$RequestedPart
    )
    if (-not [string]::IsNullOrWhiteSpace($RequestedPart)) {
        switch ($RequestedPart) {
            "patch" { return Get-NextSequentialVersion -CurrentSV $CurrentSV }
            "minor" {
                if ($CurrentSV.Minor -ge 99) {
                    throw "Khong the tang -Part minor tu '$($CurrentSV.String)': thanh phan Minor da cham tran 99."
                }
                return Parse-StrictSemVer -Raw "$($CurrentSV.Major).$($CurrentSV.Minor + 1).0"
            }
            "major" {
                if ($CurrentSV.Major -ge 99) {
                    throw "Khong the tang -Part major tu '$($CurrentSV.String)': thanh phan Major da cham tran 99."
                }
                return Parse-StrictSemVer -Raw "$($CurrentSV.Major + 1).0.0"
            }
            default { throw "Khong ho tro loai bump: $RequestedPart" }
        }
    }
    return Parse-StrictSemVer -Raw ($RequestedVersion.Trim())
}

# Kiem tra change.md da co muc ## [Version X.Y.Z] o tren cung, khong trung lap va co noi dung
function Assert-ChangelogEntry {
    param([string]$NewVersion)
    $changePath = Join-Path $repoRoot $ChangelogRel
    if (-not (Test-Path -LiteralPath $changePath -PathType Leaf)) {
        throw "Thieu file $ChangelogRel o thu muc goc repo."
    }
    $lines = [System.IO.File]::ReadAllLines($changePath, [System.Text.Encoding]::UTF8)

    $headings = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        $hm = [regex]::Match($line, '^## \[Version (?<ver>[^\]]+)\](?:\s*-\s*.*)?$')
        if ($hm.Success) {
            $headings.Add($hm.Groups["ver"].Value.Trim())
        }
    }

    $matchingHeadings = @($headings | Where-Object { $_ -ceq $NewVersion })
    if ($matchingHeadings.Count -eq 0) {
        throw "$ChangelogRel thieu tieu de '## [Version $NewVersion]'. Phai cap nhat release notes vao $ChangelogRel truoc khi bump."
    }
    if ($matchingHeadings.Count -gt 1) {
        throw "$ChangelogRel chua tieu de bi lap '## [Version $NewVersion]' ($($matchingHeadings.Count) lan)."
    }
    if ($headings[0] -cne $NewVersion) {
        throw "CONG CHONG CHEN DAY: '## [Version $NewVersion]' phai la muc version nam tren cung trong $ChangelogRel (hien muc dau la '$($headings[0])')."
    }

    $escaped = [regex]::Escape($NewVersion)
    $headerRegex = "^## \[Version $escaped\](?:\s*-\s*.*)?$"
    $inSection = $false
    $bodyLines = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if (-not $inSection) {
            if ($line -match $headerRegex) { $inSection = $true }
        } else {
            if ($line -match '^## \[Version ') { break }
            $bodyLines.Add($line)
        }
    }

    $body = ($bodyLines.ToArray() -join "`n").Trim()
    $body = [regex]::Replace($body, '(?m)(?:\r?\n)*^---\s*$', '').Trim()
    if ([string]::IsNullOrWhiteSpace($body)) {
        throw "Muc '## [Version $NewVersion]' trong $ChangelogRel dang rong. Phai ghi ro noi dung thay doi truoc khi bump."
    }
}

# Kiem tra marker trong README*.md neu repo co cac file README chua marker dong bo
function Assert-ReadmeMarkers {
    $versionPattern = "<!-- ${MarkerPrefix}:version:start -->.*?<!-- ${MarkerPrefix}:version:end -->"
    $pkgPattern     = "<!-- ${MarkerPrefix}:package:start -->.*?<!-- ${MarkerPrefix}:package:end -->"

    foreach ($relPath in $ReadmeFiles) {
        $fullPath = Join-Path $repoRoot $relPath
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            continue
        }
        $raw = [System.IO.File]::ReadAllText($fullPath, [System.Text.Encoding]::UTF8)
        if ($raw -notmatch "<!-- ${MarkerPrefix}:") {
            continue
        }
        $verCount = [regex]::Matches($raw, $versionPattern, [System.Text.RegularExpressions.RegexOptions]::Singleline).Count
        $pkgCount = [regex]::Matches($raw, $pkgPattern, [System.Text.RegularExpressions.RegexOptions]::Singleline).Count
        if ($verCount -ne 1 -or $pkgCount -ne 1) {
            throw "$relPath phai co dung 1 version marker va 1 package marker (hien tim thay version=$verCount, package=$pkgCount)."
        }
    }
}

# Cap nhat chuoi APP_VERSION moi vao file version goc cua repo
function Update-VersionFile {
    param([string]$NewVersion)
    $versionFile = Join-Path $repoRoot $VersionFileRel
    $raw = [System.IO.File]::ReadAllText($versionFile, [System.Text.Encoding]::UTF8)
    $eol = if ($raw.Contains("`r`n")) { "`r`n" } else { "`n" }
    if (-not [regex]::IsMatch($raw, $VersionReplRegex)) {
        throw "$VersionFileRel khong khop mau khai bao APP_VERSION."
    }
    $updated = [regex]::Replace($raw, $VersionReplRegex, "`${1}$NewVersion`${2}")
    $updated = $updated -replace "\r?\n", $eol
    [System.IO.File]::WriteAllText($versionFile, $updated, $utf8NoBom)
}

# 1. Xac thuc tham so dau vao loai tru lan nhau (-Version hoac -Part)
$hasVersion = -not [string]::IsNullOrWhiteSpace($Version)
$hasPart = -not [string]::IsNullOrWhiteSpace($Part)
if ($hasVersion -eq $hasPart) {
    throw "Chi truyen dung mot trong hai tham so: -Version <X.Y.Z> hoac -Part <major|minor|patch>."
}

# 2. Doc va xac thuc version hien tai theo chuan 0..99
$versionFile = Join-Path $repoRoot $VersionFileRel
if (-not (Test-Path -LiteralPath $versionFile -PathType Leaf)) {
    throw "Thieu file version: $versionFile"
}
$versionRaw = [System.IO.File]::ReadAllText($versionFile, [System.Text.Encoding]::UTF8)
$match = [regex]::Match($versionRaw, $VersionReadRegex)
if (-not $match.Success) {
    throw "Khong doc duoc APP_VERSION hien tai tu $VersionFileRel"
}
$currentSV = Parse-StrictSemVer -Raw $match.Groups["ver"].Value
$CurrentVersion = $currentSV.String

# 3. Tinh va xac thuc version dich theo chuan 0..99
$targetSV = Get-TargetSemVer -CurrentSV $currentSV -RequestedVersion $Version -RequestedPart $Part
$NewVersion = $targetSV.String

# 4. Chan lui so / giu nguyen version vo dieu kien (ke ca khi truyen -AllowVersionJump)
if ((Compare-StrictSemVer -A $targetSV -B $currentSV) -le 0) {
    throw "Version dich ($NewVersion) phai lon hon han version hien tai ($CurrentVersion). Cam giu nguyen hoac lui version ke ca khi co -AllowVersionJump."
}

# 5. Cong khoa buoc nhay tuan tu vs co -AllowVersionJump
$expectedNext = Get-NextSequentialVersion -CurrentSV $currentSV
$isVersionJump = ($targetSV.String -cne $expectedNext.String)
if ($isVersionJump) {
    if (-not $AllowVersionJump) {
        throw "VERSION JUMP BLOCKED: khong duoc nhay tu '$CurrentVersion' sang '$NewVersion' (buoc tuan tu ke tiep la '$($expectedNext.String)'). Chi duoc truyen -AllowVersionJump khi co chi thi truc tiep tu Owner."
    }
    Write-Host "[WARN] EXPLICIT VERSION JUMP AUTHORIZED (-AllowVersionJump): $CurrentVersion -> $NewVersion (expected sequential: $($expectedNext.String))" -ForegroundColor Yellow
}

# Chan commit nham neu git index dang co file stage san tu truoc
if (-not $NoCommit) {
    $staged = @(& git diff --cached --name-only)
    if ($LASTEXITCODE -ne 0) {
        throw "git diff --cached that bai voi exit code $LASTEXITCODE"
    }
    if ($staged.Count -gt 0) {
        throw "Tu choi bump version khi git index dang co san thay doi duoc stage ($($staged -join ', ')). Hay unstage/commit truoc hoac truyen -NoCommit."
    }
}

Write-Host ">>> [1/5] Kiem tra $ChangelogRel va marker (neu co) cho version $NewVersion..." -ForegroundColor Cyan
Assert-ChangelogEntry -NewVersion $NewVersion
Assert-ReadmeMarkers

Write-Host ">>> [2/5] Cap nhat $VersionFileRel ($CurrentVersion -> $NewVersion)..." -ForegroundColor Cyan
Update-VersionFile -NewVersion $NewVersion

Write-Host ">>> [3/5] Dong bo $PyprojectRel va cac muc tieu version (.\scripts\build_windows.ps1 -SyncOnly)..." -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "build_windows.ps1") -SyncOnly
if ($LASTEXITCODE -ne 0) {
    throw "Buoc dong bo version that bai voi exit code $LASTEXITCODE"
}

if (-not $SkipTests) {
    Write-Host ">>> [4/5] Chay toan bo bo test (.\scripts\test.ps1)..." -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot "test.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Bo test that bai trong qua trinh bump version"
    }
} else {
    Write-Host ">>> [4/5] Bo qua bo test (-SkipTests)." -ForegroundColor Yellow
}

$FilesToStage = New-Object System.Collections.Generic.List[string]
$FilesToStage.Add($VersionFileRel)
$FilesToStage.Add($PyprojectRel)
$FilesToStage.Add($ChangelogRel)
foreach ($relPath in $ReadmeFiles) {
    $fullPath = Join-Path $repoRoot $relPath
    if (Test-Path -LiteralPath $fullPath -PathType Leaf) {
        $FilesToStage.Add($relPath)
    }
}

if (-not $NoCommit) {
    Write-Host ">>> [5/5] Stage va commit cac file version release..." -ForegroundColor Cyan
    $stageArray = $FilesToStage.ToArray()
    & git add -- @stageArray
    if ($LASTEXITCODE -ne 0) { throw "git add that bai cho cac file da bump" }
    & git commit -m "chore(release): bump version to $NewVersion"
    if ($LASTEXITCODE -ne 0) { throw "git commit that bai" }
    Write-Host ">>> Da bump va commit thanh cong: $CurrentVersion -> $NewVersion" -ForegroundColor Green
} else {
    Write-Host ">>> [5/5] Bo qua git commit (-NoCommit). Da bump: $CurrentVersion -> $NewVersion" -ForegroundColor Green
}
