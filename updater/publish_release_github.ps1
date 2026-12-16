# updater/publish_release_github.ps1
# Xuat ban GitHub Release cong khai atomic cho QuickCap (app-desktop, windows-x64)
# voi Cong chong bypass 2 nguon (change.md + releases/latest), khoa bien 0..99,
# co -AllowVersionJump, che do 2 pha (-StageOnly / -SkipBuild), dong bo tai lieu
# cong khai (-SyncDocsOnly) va Zero-Code orphan tree (root docs + anh tinh assets/).
# Target Repository: https://github.com/tamnguyendinh/Cheap_App_quickcap_release

param(
    [string]$Repo = "tamnguyendinh/Cheap_App_quickcap_release",
    [string]$TargetBranch = "main",
    [switch]$StageOnly,
    [switch]$SyncDocsOnly,
    [switch]$SkipBuild,
    [switch]$DryRun,
    [switch]$AllowVersionJump,
    [string]$ReleaseNotes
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
$VersionRegex   = 'APP_VERSION\s*=\s*"(?<ver>[^"]+)"'
$ChangelogRel   = "change.md"
$BuildScriptRel = "scripts/build_windows.ps1"

# Whitelist Zero-Code cong khai cho repo phat hanh (chi root docs + anh tinh trong assets/)
$ZeroCodeRootDocs        = @("change.md", "LICENSE", "README.md", "README_EN.md", "README_VN.md")
$ZeroCodeAssetExtensions = @(".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")
$ZeroCodeAssetPathRegex  = '(?i)^assets/(?!.*\.\.)[^/]+(?:/[^/]+)*\.(?:png|jpg|jpeg|webp|gif|svg)$'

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

function Get-AppVersionFromSource {
    $versionFile = Join-Path $repoRoot $VersionFileRel
    if (-not (Test-Path -LiteralPath $versionFile -PathType Leaf)) {
        throw "Thieu file version: $versionFile"
    }
    $versionRaw = [System.IO.File]::ReadAllText($versionFile, [System.Text.Encoding]::UTF8)
    $verMatch = [regex]::Match($versionRaw, $VersionRegex)
    if (-not $verMatch.Success) {
        throw "Khong doc duoc khai bao APP_VERSION tu $VersionFileRel"
    }
    return Parse-StrictSemVer -Raw $verMatch.Groups["ver"].Value
}

# Nguon 1: Doc muc version lien truoc tu change.md (chong chen day & chong trung tieu de)
function Get-PreviousChangelogVersion {
    param([string]$CurrentVersion)
    $changePath = Join-Path $repoRoot $ChangelogRel
    if (-not (Test-Path -LiteralPath $changePath -PathType Leaf)) {
        throw "Thieu file $ChangelogRel o thu muc goc repo."
    }
    $lines = [System.IO.File]::ReadAllLines($changePath, [System.Text.Encoding]::UTF8)
    $headings = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        $m = [regex]::Match($line, '^## \[Version (?<ver>[^\]]+)\](?:\s*-\s*.*)?$')
        if ($m.Success) {
            $headings.Add($m.Groups["ver"].Value.Trim())
        }
    }
    $matchesCurrent = @($headings | Where-Object { $_ -ceq $CurrentVersion })
    if ($matchesCurrent.Count -eq 0) {
        throw "$ChangelogRel khong co muc '## [Version $CurrentVersion]'."
    }
    if ($matchesCurrent.Count -gt 1) {
        throw "$ChangelogRel chua tieu de bi lap '## [Version $CurrentVersion]' ($($matchesCurrent.Count) lan)."
    }
    if ($headings[0] -cne $CurrentVersion) {
        throw "CONG CHONG CHEN DAY: '## [Version $CurrentVersion]' phai la muc version nam tren cung trong $ChangelogRel (hien muc dau la '$($headings[0])')."
    }
    if ($headings.Count -eq 1) {
        return $null
    }
    return Parse-StrictSemVer -Raw $headings[1]
}

function Assert-ChangelogVersionJumpGuard {
    param(
        [PSCustomObject]$TargetSV,
        [switch]$AllowVersionJump
    )
    $prevSV = Get-PreviousChangelogVersion -CurrentVersion $TargetSV.String
    if ($null -eq $prevSV) {
        Write-Host ">>> [Version Guard - Source 1] $ChangelogRel chi co 1 muc duy nhat (first release v$($TargetSV.String))." -ForegroundColor Gray
        return
    }
    if ((Compare-StrictSemVer -A $TargetSV -B $prevSV) -le 0) {
        throw "VERSION GUARD FAILED [Source 1 - $ChangelogRel]: version phat hanh '$($TargetSV.String)' phai lon hon han muc lien truoc '$($prevSV.String)' (cam lui/trung ke ca co -AllowVersionJump)."
    }
    $expectedNext = Get-NextSequentialVersion -CurrentSV $prevSV
    if ($TargetSV.String -cne $expectedNext.String) {
        if (-not $AllowVersionJump) {
            throw "VERSION JUMP BLOCKED [Source 1 - $ChangelogRel]: phat hien buoc nhay tu '$($prevSV.String)' sang '$($TargetSV.String)' (tuan tu ke tiep la '$($expectedNext.String)'). Chi duoc truyen -AllowVersionJump khi Owner ra lenh truc tiep."
        }
        Write-Host "[WARN] EXPLICIT VERSION JUMP AUTHORIZED (-AllowVersionJump) [Source 1 - $ChangelogRel]: $($prevSV.String) -> $($TargetSV.String) (expected sequential: $($expectedNext.String))" -ForegroundColor Yellow
    } else {
        Write-Host ">>> [Version Guard - Source 1] PASS ($($prevSV.String) -> $($TargetSV.String), sequential)." -ForegroundColor Gray
    }
}

# Nguon 2: Doc ban release live moi nhat tren GitHub Releases (404 = first release, loi khac fail-closed)
function Get-LatestLiveReleaseVersion {
    param([string]$TargetRepo)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $rawOut = @(& gh api "repos/$TargetRepo/releases/latest" --jq .tag_name 2>&1)
        $apiExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    $joined = ($rawOut -join " ").Trim()
    if ($apiExit -ne 0) {
        if ($joined -match '(?i)(HTTP\s+404|\b404\b|Not Found)') {
            return $null
        }
        throw "VERSION GUARD FAILED [Source 2 - GitHub Live]: khong truy van duoc releases/latest tren '$TargetRepo' (exit $apiExit): $joined"
    }
    if ([string]::IsNullOrWhiteSpace($joined)) {
        throw "VERSION GUARD FAILED [Source 2 - GitHub Live]: releases/latest tren '$TargetRepo' tra ve tag_name rong."
    }
    $cleanTag = $joined -replace '^[vV]', ''
    return Parse-StrictSemVer -Raw $cleanTag
}

function Assert-RemoteReleaseVersionJumpGuard {
    param(
        [string]$TargetRepo,
        [PSCustomObject]$TargetSV,
        [switch]$AllowVersionJump
    )
    $liveSV = Get-LatestLiveReleaseVersion -TargetRepo $TargetRepo
    if ($null -eq $liveSV) {
        Write-Host ">>> [Version Guard - Source 2] Chua co ban release live nao tren $TargetRepo (HTTP 404 - first release)." -ForegroundColor Gray
        return
    }
    $cmp = Compare-StrictSemVer -A $TargetSV -B $liveSV
    if ($cmp -lt 0) {
        throw "VERSION GUARD FAILED [Source 2 - GitHub Live]: version phat hanh '$($TargetSV.String)' nho hon ban live hien tai '$($liveSV.String)' tren $TargetRepo (cam lui so tuyet doi ke ca co -AllowVersionJump)."
    }
    if ($cmp -eq 0) {
        Write-Host ">>> [Version Guard - Source 2] Version '$($TargetSV.String)' khop ban live hien tai (di qua Jump Gate de kiem tra idempotent/immutability)." -ForegroundColor Gray
        return
    }
    $expectedNext = Get-NextSequentialVersion -CurrentSV $liveSV
    if ($TargetSV.String -cne $expectedNext.String) {
        if (-not $AllowVersionJump) {
            throw "VERSION JUMP BLOCKED [Source 2 - GitHub Live]: phat hien buoc nhay tu ban live '$($liveSV.String)' sang '$($TargetSV.String)' (tuan tu ke tiep la '$($expectedNext.String)'). Chi duoc truyen -AllowVersionJump khi Owner ra lenh truc tiep."
        }
        Write-Host "[WARN] EXPLICIT VERSION JUMP AUTHORIZED (-AllowVersionJump) [Source 2 - GitHub Live]: $($liveSV.String) -> $($TargetSV.String) (expected sequential: $($expectedNext.String))" -ForegroundColor Yellow
    } else {
        Write-Host ">>> [Version Guard - Source 2] PASS ($($liveSV.String) -> $($TargetSV.String), sequential)." -ForegroundColor Gray
    }
}

function Test-GhAuthReady {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $null = & gh auth status 2>&1
        return ($LASTEXITCODE -eq 0)
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
}

# Kiem tra trang thai dang nhap gh CLI va xac nhan repo phat hanh la public
function Assert-GitHubPublicRepo {
    param([string]$TargetRepo)

    if (-not (Test-GhAuthReady)) {
        throw "GitHub CLI (gh) chua dang nhap. Hay chay 'gh auth login' truoc khi publish."
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $isPrivateRaw = (& gh repo view $TargetRepo --json isPrivate --jq .isPrivate 2>&1)
        $viewExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if ($viewExit -ne 0 -or [string]::IsNullOrWhiteSpace("$isPrivateRaw")) {
        throw "Khong kiem tra duoc quyen hien thi cua repo '$TargetRepo': $isPrivateRaw"
    }
    $isPrivate = ("$isPrivateRaw").Trim().ToLowerInvariant()
    if ($isPrivate -ne "false") {
        throw "CONG BAO MAT: Repo dich '$TargetRepo' dang o trang thai private hoac khong cong khai (isPrivate=$isPrivate). Tu choi publish."
    }
}

# Trich xuat dung muc release notes cua [Version X.Y.Z] tu change.md
function Get-ChangeLogSection {
    param([string]$Version)
    $changePath = Join-Path $repoRoot $ChangelogRel
    if (-not (Test-Path -LiteralPath $changePath -PathType Leaf)) {
        throw "Thieu file $ChangelogRel o thu muc goc repo."
    }
    $lines = [System.IO.File]::ReadAllLines($changePath, [System.Text.Encoding]::UTF8)
    $escaped = [regex]::Escape($Version)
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

    if (-not $inSection) {
        throw "$ChangelogRel khong co muc '## [Version $Version]'."
    }
    $body = ($bodyLines.ToArray() -join "`n").Trim()
    $body = [regex]::Replace($body, '(?m)(?:\r?\n)*^---\s*$', '').Trim()
    if ([string]::IsNullOrWhiteSpace($body)) {
        throw "Noi dung muc '## [Version $Version]' trong $ChangelogRel dang rong."
    }
    return $body
}

# Kiem tra goi cai dat (quickcap-$Version-windows-x64.msi), binary --version, parity change.md va doi chieu SHA-256
function Assert-ArtifactIntegrity {
    param(
        [string]$Version,
        [switch]$NoBuild,
        [switch]$ForceStageCopy
    )
    $pkgName         = "$AppSlug-$Version-windows-$TargetArch.msi"
    $distBinDir      = Join-Path $repoRoot "dist/bin"
    $pkgPath         = Join-Path $distBinDir $pkgName
    $checksumPath    = Join-Path $distBinDir "checksums.txt"
    $binaryPath      = Join-Path $distBinDir $BinaryName
    $stagedChange    = Join-Path $distBinDir $ChangelogRel
    $rootChange      = Join-Path $repoRoot $ChangelogRel

    $missing = (-not (Test-Path -LiteralPath $pkgPath -PathType Leaf)) -or (-not (Test-Path -LiteralPath $checksumPath -PathType Leaf)) -or (-not (Test-Path -LiteralPath $binaryPath -PathType Leaf))
    if ($missing -or ($ForceStageCopy -and -not $NoBuild)) {
        if ($NoBuild) {
            throw "Thieu artifact build ($pkgPath, $checksumPath hoac $binaryPath) trong khi da truyen -SkipBuild."
        }
        Write-Host ">>> Chay build artifact Windows qua $BuildScriptRel..." -ForegroundColor Cyan
        & (Join-Path $repoRoot $BuildScriptRel)
        if ($LASTEXITCODE -ne 0) {
            throw "$BuildScriptRel that bai voi exit code $LASTEXITCODE"
        }
    }

    if ($ForceStageCopy -or -not (Test-Path -LiteralPath $stagedChange -PathType Leaf)) {
        Copy-Item -LiteralPath $rootChange -Destination $stagedChange -Force
    }

    # Xac minh parity change.md giua root va dist/bin
    $rootChangeHash = (Get-FileHash -LiteralPath $rootChange -Algorithm SHA256).Hash.ToLowerInvariant()
    $stagedChangeHash = (Get-FileHash -LiteralPath $stagedChange -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($rootChangeHash -cne $stagedChangeHash) {
        throw "Lech parity giua $ChangelogRel goc ($rootChangeHash) va dist/bin/$ChangelogRel ($stagedChangeHash). Hay stage lai truoc khi publish."
    }

    $reportedVer = (& $binaryPath --version | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Chay '$binaryPath --version' that bai voi exit code $LASTEXITCODE"
    }
    if ($reportedVer -cne "$AppDisplayName $Version") {
        throw "Binary khong khop version: '$binaryPath --version' tra ve '$reportedVer', ky vong '$AppDisplayName $Version'."
    }

    $checksumRaw = [System.IO.File]::ReadAllText($checksumPath, [System.Text.Encoding]::UTF8).Trim()
    $expectedMatch = [regex]::Match($checksumRaw, "^(?<hash>[0-9a-f]{64})  $([regex]::Escape($pkgName))$")
    if (-not $expectedMatch.Success) {
        throw "Sai dinh dang checksums.txt: '$checksumRaw' (ky vong '<64-hex>  $pkgName')"
    }
    $recordedHash = $expectedMatch.Groups["hash"].Value
    $actualHash = (Get-FileHash -LiteralPath $pkgPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -cne $recordedHash) {
        throw "Lech ma bam SHA-256 cho ${pkgName}: checksums.txt ghi $recordedHash, thuc te la $actualHash"
    }

    Write-Host ">>> Artifact integrity PASS: $pkgName (SHA-256=$actualHash), binary --version='$reportedVer', change.md parity=OK" -ForegroundColor Green

    return @{
        PackagePath  = $pkgPath
        ChecksumPath = $checksumPath
        BinaryPath   = $binaryPath
        Sha256       = $actualHash
        PackageName  = $pkgName
    }
}

function Test-IsReparsePoint {
    param([System.IO.FileSystemInfo]$Item)
    return (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
}

# Thu thap danh sach file cong khai Zero-Code (root docs + anh tinh hop le trong assets/, chong symlink/traversal)
function Get-ZeroCodePublicFiles {
    $allowedList = New-Object System.Collections.Generic.List[string]
    $repoRootWithSep = $repoRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar

    $changeFull = Join-Path $repoRoot $ChangelogRel
    if (-not (Test-Path -LiteralPath $changeFull -PathType Leaf)) {
        throw "Thieu file Zero-Code bat buoc: $ChangelogRel"
    }
    $changeItem = Get-Item -LiteralPath $changeFull -Force
    if (Test-IsReparsePoint -Item $changeItem) {
        throw "VI PHAM ZERO-CODE GUARD: file '$ChangelogRel' khong duoc la symlink/reparse point."
    }
    if ($changeItem.Length -le 0) {
        throw "Thieu hoac rong file Zero-Code bat buoc: $ChangelogRel"
    }
    $allowedList.Add($ChangelogRel)

    foreach ($optPublic in @("LICENSE", "README.md", "README_EN.md", "README_VN.md")) {
        $optFull = Join-Path $repoRoot $optPublic
        if (Test-Path -LiteralPath $optFull -PathType Leaf) {
            $optItem = Get-Item -LiteralPath $optFull -Force
            if (Test-IsReparsePoint -Item $optItem) {
                throw "VI PHAM ZERO-CODE GUARD: file '$optPublic' khong duoc la symlink/reparse point."
            }
            if ($optItem.Length -le 0) {
                throw "File Zero-Code rong: $optPublic"
            }
            $allowedList.Add($optPublic)
        }
    }

    $assetsRoot = Join-Path $repoRoot "assets"
    if (Test-Path -LiteralPath $assetsRoot -PathType Container) {
        $assetsRootItem = Get-Item -LiteralPath $assetsRoot -Force
        if (-not (Test-IsReparsePoint -Item $assetsRootItem)) {
            $assetsRootFull = [System.IO.Path]::GetFullPath($assetsRootItem.FullName)
            $assetsRootWithSep = $assetsRootFull.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
            $dirQueue = New-Object System.Collections.Generic.Queue[string]
            $dirQueue.Enqueue($assetsRootFull)

            while ($dirQueue.Count -gt 0) {
                $currentDir = $dirQueue.Dequeue()

                $subDirs = @(Get-ChildItem -LiteralPath $currentDir -Directory -Force -ErrorAction Stop)
                foreach ($subDir in $subDirs) {
                    if ($null -eq $subDir -or (Test-IsReparsePoint -Item $subDir)) {
                        continue
                    }
                    $subFull = [System.IO.Path]::GetFullPath($subDir.FullName)
                    if ($subFull.StartsWith($assetsRootWithSep, [System.StringComparison]::OrdinalIgnoreCase)) {
                        $dirQueue.Enqueue($subFull)
                    }
                }

                $files = @(Get-ChildItem -LiteralPath $currentDir -File -Force -ErrorAction Stop)
                foreach ($fileItem in $files) {
                    if ($null -eq $fileItem -or (Test-IsReparsePoint -Item $fileItem)) {
                        continue
                    }
                    $ext = [System.IO.Path]::GetExtension($fileItem.Name).ToLowerInvariant()
                    if (-not ($ZeroCodeAssetExtensions -contains $ext)) {
                        continue
                    }
                    $fileFull = [System.IO.Path]::GetFullPath($fileItem.FullName)
                    if (-not $fileFull.StartsWith($assetsRootWithSep, [System.StringComparison]::OrdinalIgnoreCase)) {
                        continue
                    }
                    if (-not $fileFull.StartsWith($repoRootWithSep, [System.StringComparison]::OrdinalIgnoreCase)) {
                        continue
                    }
                    $relPath = $fileFull.Substring($repoRootWithSep.Length).Replace("\", "/")
                    if ($relPath.Contains("..") -or (-not [regex]::IsMatch($relPath, $ZeroCodeAssetPathRegex))) {
                        continue
                    }
                    if ($fileItem.Length -le 0) {
                        throw "File anh Zero-Code rong: $relPath"
                    }
                    $allowedList.Add($relPath)
                }
            }
        }
    }

    return @($allowedList | Select-Object -Unique | Sort-Object -CaseSensitive)
}

# Tao orphan commit chi chua danh sach file cong khai (Zero-Code) va day nhanh (+ tag neu khong -SkipTag) len repo phat hanh
function Publish-ZeroCodeOrphanTree {
    param(
        [string]$TargetRepo,
        [string]$Branch,
        [string]$Version,
        [switch]$SkipTag,
        [string]$CommitMessage,
        [switch]$IsDryRun
    )

    if ([string]::IsNullOrWhiteSpace($CommitMessage)) {
        $CommitMessage = "Release v$Version"
    }

    $allowedFiles = @(Get-ZeroCodePublicFiles)
    foreach ($rel in $allowedFiles) {
        $full = Join-Path $repoRoot $rel
        if (-not (Test-Path -LiteralPath $full -PathType Leaf) -or (Get-Item -LiteralPath $full).Length -le 0) {
            throw "Thieu hoac rong file Zero-Code bat buoc: $rel"
        }
    }

    $gitDir = (& git rev-parse --git-dir).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($gitDir)) {
        throw "git rev-parse --git-dir that bai."
    }
    $tempIndex = Join-Path $gitDir ("temp_zerocode_index_" + [Guid]::NewGuid().ToString("N"))
    $prevIndex = $env:GIT_INDEX_FILE

    try {
        $env:GIT_INDEX_FILE = $tempIndex
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & git read-tree --empty 2>$null
            if ($LASTEXITCODE -ne 0) { throw "git read-tree --empty that bai" }

            & git add -- @allowedFiles 2>$null
            if ($LASTEXITCODE -ne 0) { throw "git add that bai cho whitelist Zero-Code" }

            $staged = @(& git -c core.quotepath=false ls-files)
            if ($LASTEXITCODE -ne 0) { throw "git ls-files that bai" }
        }
        finally {
            $ErrorActionPreference = $prevEap
        }

        $stagedNormalized = @($staged | ForEach-Object { $_.Trim().Replace("\", "/") } | Where-Object { $_ -ne "" })
        $expectedSorted = ($allowedFiles | Sort-Object -CaseSensitive) -join "|"
        $actualSorted = ($stagedNormalized | Sort-Object -CaseSensitive) -join "|"
        if ($stagedNormalized.Count -ne $allowedFiles.Count -or $actualSorted -cne $expectedSorted) {
            throw "VI PHAM WHITELIST ZERO-CODE: cac file duoc stage [$actualSorted] khong khop [$expectedSorted]"
        }

        # Post-Stage Defense-in-Depth Zero-Code Guard truoc git write-tree
        foreach ($stagedRel in $stagedNormalized) {
            $isAllowedRootDoc = ($ZeroCodeRootDocs -ccontains $stagedRel)
            $isAllowedAsset = [regex]::IsMatch($stagedRel, $ZeroCodeAssetPathRegex)
            if (-not ($isAllowedRootDoc -or $isAllowedAsset)) {
                throw "VI PHAM ZERO-CODE GUARD: phat hien file khong thuoc whitelist Zero-Code trong stage: '$stagedRel'"
            }
        }

        $cleanTree = (& git write-tree).Trim()
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($cleanTree)) { throw "git write-tree that bai" }

        $cleanCommit = (& git commit-tree $cleanTree -m $CommitMessage).Trim()
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($cleanCommit)) { throw "git commit-tree that bai" }
    }
    finally {
        if ($prevIndex) { $env:GIT_INDEX_FILE = $prevIndex } else { Remove-Item env:GIT_INDEX_FILE -WhatIf:$false -ErrorAction SilentlyContinue }
        foreach ($candidate in @($tempIndex, "$tempIndex.lock")) {
            if ($candidate -and (Test-Path -LiteralPath $candidate)) { Remove-Item -LiteralPath $candidate -Force -WhatIf:$false -ErrorAction SilentlyContinue }
        }
    }

    $remoteUrl = "https://github.com/$TargetRepo.git"
    if ($IsDryRun) {
        Write-Host "[DryRun] Da kiem chung Zero-Code orphan commit: $cleanCommit (files: $($allowedFiles -join ', '))" -ForegroundColor Green
        Write-Host "[DryRun] Du kien push nhanh: git push --force $remoteUrl ${cleanCommit}:refs/heads/${Branch}" -ForegroundColor DarkCyan
        if ($SkipTag) {
            Write-Host "[DryRun] Bo qua push tag (-SkipTag): giu nguyen toan bo tags va GitHub Releases hien co." -ForegroundColor DarkCyan
        } else {
            Write-Host "[DryRun] Du kien push tag:   git push --force $remoteUrl ${cleanCommit}:refs/tags/v${Version}" -ForegroundColor DarkCyan
        }
        return $cleanCommit
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & git push --force $remoteUrl "${cleanCommit}:refs/heads/${Branch}" 2>&1 | ForEach-Object { "$_" }
        $pushBranchExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if ($pushBranchExit -ne 0) { throw "Push nhanh orphan $Branch toi $remoteUrl that bai (exit $pushBranchExit)" }

    if (-not $SkipTag) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & git push --force $remoteUrl "${cleanCommit}:refs/tags/v${Version}" 2>&1 | ForEach-Object { "$_" }
            $pushTagExit = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($pushTagExit -ne 0) { throw "Push tag v$Version toi $remoteUrl that bai (exit $pushTagExit)" }
        Write-Host ">>> Da push Zero-Code orphan commit $cleanCommit ($Branch + tag v$Version) toi $TargetRepo" -ForegroundColor Green
    } else {
        Write-Host ">>> Da push Zero-Code orphan commit $cleanCommit ($Branch only, -SkipTag) toi $TargetRepo" -ForegroundColor Green
    }
    return $cleanCommit
}

# Tao draft release -> xoa asset trung/cu -> upload dung 3 asset -> verify du asset -> chuyen public (draft=false)
function Publish-AtomicDraftRelease {
    param(
        [string]$TargetRepo,
        [string]$Version,
        [string]$NotesBody,
        [string]$PackagePath,
        [string]$ChecksumPath,
        [bool]$ExistingDraft,
        [switch]$IsDryRun
    )

    $changePath = Join-Path $repoRoot $ChangelogRel
    $pkgName = [System.IO.Path]::GetFileName($PackagePath)

    if ($pkgName -ieq $BinaryName) {
        throw "CONG BAO MAT: Cam tuyet doi upload binary tho '$BinaryName' lam release asset cong khai."
    }

    if ($IsDryRun) {
        Write-Host "[DryRun] Du kien GitHub Release: v$Version tren $TargetRepo (existingDraft=$ExistingDraft)" -ForegroundColor DarkCyan
        Write-Host "[DryRun] Du kien 3 assets cong khai (khong gom $BinaryName): $pkgName, checksums.txt, $ChangelogRel" -ForegroundColor DarkCyan
        return
    }

    $tmpDir = Join-Path $repoRoot ".tmp"
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    $notesFile = Join-Path $tmpDir ("release_notes_v" + $Version + "_" + [Guid]::NewGuid().ToString("N") + ".md")

    try {
        [System.IO.File]::WriteAllText($notesFile, $NotesBody + "`n", $utf8NoBom)

        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            if (-not $ExistingDraft) {
                & gh release create "v$Version" --repo $TargetRepo --draft --verify-tag --title "$AppDisplayName v$Version" --notes-file $notesFile 2>&1 | ForEach-Object { "$_" }
            } else {
                & gh release edit "v$Version" --repo $TargetRepo --draft=true --title "$AppDisplayName v$Version" --notes-file $notesFile 2>&1 | ForEach-Object { "$_" }
            }
            $relCreateExit = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($relCreateExit -ne 0) { throw "gh release create/edit that bai cho v$Version (exit $relCreateExit)" }

        # Don sach cac asset cu/xung dot neu dang cap nhat lai mot draft release co san
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $assetLines = @(& gh release view "v$Version" --repo $TargetRepo --json assets --jq '.assets[].name' 2>$null)
        }
        finally {
            $ErrorActionPreference = $prevEap
        }

        $cleanupNames = @($pkgName, "checksums.txt", $ChangelogRel)
        foreach ($existingName in $assetLines) {
            $trimmed = ("$existingName").Trim()
            if ($trimmed -and ($cleanupNames -contains $trimmed)) {
                Write-Host ">>> Xoa release asset cu/trung: $trimmed" -ForegroundColor Yellow
                & gh release delete-asset "v$Version" $trimmed --repo $TargetRepo --yes
                if ($LASTEXITCODE -ne 0) { throw "Xoa asset $trimmed tren v$Version that bai" }
            }
        }

        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & gh release upload "v$Version" $PackagePath $ChecksumPath $changePath --repo $TargetRepo --clobber 2>&1 | ForEach-Object { "$_" }
            $uploadExit = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($uploadExit -ne 0) { throw "gh release upload that bai cho v$Version (exit $uploadExit)" }

        $uploadedAssets = @(& gh release view "v$Version" --repo $TargetRepo --json assets --jq '.assets[].name')
        foreach ($reqAsset in @($pkgName, "checksums.txt", $ChangelogRel)) {
            if (-not ($uploadedAssets -contains $reqAsset)) {
                throw "Kiem tra sau upload that bai: thieu asset '$reqAsset' tren release v$Version"
            }
        }
        if ($uploadedAssets -contains $BinaryName) {
            throw "CONG BAO MAT: Phat hien asset cam '$BinaryName' tren release v$Version"
        }

        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & gh release edit "v$Version" --repo $TargetRepo --draft=false 2>&1 | ForEach-Object { "$_" }
            $pubExit = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($pubExit -ne 0) { throw "Chuyen draft=false tren release v$Version that bai (exit $pubExit)" }

        $liveUrl = (& gh release view "v$Version" --repo $TargetRepo --json url --jq .url).Trim()
        Write-Host ">>> PUBLISHED GITHUB RELEASE v${Version}: $liveUrl" -ForegroundColor Green
    }
    finally {
        if ($notesFile -and (Test-Path -LiteralPath $notesFile)) {
            Remove-Item -LiteralPath $notesFile -Force -WhatIf:$false -ErrorAction SilentlyContinue
        }
    }
}

# --- MAIN EXECUTION ---
if ($SyncDocsOnly -and $StageOnly) {
    throw "Tham so -SyncDocsOnly va -StageOnly loai tru lan nhau; khong the ket hop hai che do nay."
}

# Doc version chuan tac 0..99 va chay Nguon 1 fail-fast ngay tu dau (truoc moi buoc build)
$VersionSV = Get-AppVersionFromSource
$Version = $VersionSV.String
Assert-ChangelogVersionJumpGuard -TargetSV $VersionSV -AllowVersionJump:$AllowVersionJump

if ($SyncDocsOnly) {
    Write-Host ">>> [SyncDocsOnly] Kiem tra dang nhap GitHub va trang thai public cua $Repo..." -ForegroundColor Cyan
    Assert-GitHubPublicRepo -TargetRepo $Repo
    Write-Host ">>> [SyncDocsOnly] Dong bo Zero-Code README & assets len $Repo/$TargetBranch (giu nguyen tags & releases)..." -ForegroundColor Cyan
    $docsCommit = Publish-ZeroCodeOrphanTree `
        -TargetRepo $Repo `
        -Branch $TargetBranch `
        -Version $Version `
        -SkipTag `
        -CommitMessage "Docs: sync public README and assets (v$Version)" `
        -IsDryRun:$DryRun
    Write-Host ">>> [SyncDocsOnly] HOAN TAT! Zero-Code commit: $docsCommit (da giu nguyen 100% tags va GitHub Releases tren $Repo)." -ForegroundColor Green
    exit 0
}

if ($StageOnly) {
    Write-Host ">>> [StageOnly - Pha 1] Kiem tra dieu kien & stage artifact cuc bo cho QuickCap v$Version..." -ForegroundColor Cyan
    if (Test-GhAuthReady) {
        Assert-GitHubPublicRepo -TargetRepo $Repo
        Assert-RemoteReleaseVersionJumpGuard -TargetRepo $Repo -TargetSV $VersionSV -AllowVersionJump:$AllowVersionJump
    } else {
        Write-Host ">>> [StageOnly] gh chua dang nhap; bo qua Nguon 2 tam thoi (se bat buoc fail-closed o Pha 2)." -ForegroundColor Yellow
    }

    $null = Get-ChangeLogSection -Version $Version
    $artifacts = Assert-ArtifactIntegrity -Version $Version -NoBuild:$SkipBuild -ForceStageCopy
    Write-Host ">>> [StageOnly] HOAN TAT PHA 1! Da stage & xac thuc tai dist/bin/ (khong cham toi $Repo)." -ForegroundColor Green
    Write-Host "    Package:  $($artifacts.PackagePath)" -ForegroundColor Gray
    Write-Host "    SHA-256:  $($artifacts.Sha256)" -ForegroundColor Gray
    Write-Host "    Binary:   $($artifacts.BinaryPath)" -ForegroundColor Gray
    exit 0
}

Write-Host ">>> [1/5] Kiem tra dang nhap GitHub, trang thai public va Nguon 2 (releases/latest) cua $Repo..." -ForegroundColor Cyan
Assert-GitHubPublicRepo -TargetRepo $Repo
Assert-RemoteReleaseVersionJumpGuard -TargetRepo $Repo -TargetSV $VersionSV -AllowVersionJump:$AllowVersionJump

Write-Host ">>> [2/5] Trich xuat release notes [Version $Version] tu $ChangelogRel..." -ForegroundColor Cyan
$extractedNotes = Get-ChangeLogSection -Version $Version
$finalNotes = if (-not [string]::IsNullOrWhiteSpace($ReleaseNotes)) { $ReleaseNotes.Trim() } else { $extractedNotes }

Write-Host ">>> [3/5] Kiem tra toan ven artifact va SHA-256 (v$Version)..." -ForegroundColor Cyan
$artifacts = Assert-ArtifactIntegrity -Version $Version -NoBuild:$SkipBuild

# Kiem tra truoc xem tag v$Version da phat hanh live chua truoc khi mutating refs
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $draftOut = (& gh release view "v$Version" --repo $Repo --json isDraft --jq .isDraft 2>$null)
    $relViewExit = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prevEap
}

$existingDraft = $false
if ($relViewExit -eq 0 -and (-not [string]::IsNullOrWhiteSpace("$draftOut"))) {
    if (("$draftOut").Trim().ToLowerInvariant() -eq "false") {
        throw "Release v$Version da duoc publish cong khai (isDraft=false) tren $Repo. Hay bump version truoc khi phat hanh ban moi."
    }
    $existingDraft = $true
}

Write-Host ">>> [4/5] Chuan bi Zero-Code orphan commit cho $Repo/$TargetBranch..." -ForegroundColor Cyan
$null = Publish-ZeroCodeOrphanTree -TargetRepo $Repo -Branch $TargetBranch -Version $Version -IsDryRun:$DryRun

Write-Host ">>> [5/5] Thuc thi quy trinh GitHub Release atomic (v$Version)..." -ForegroundColor Cyan
Publish-AtomicDraftRelease `
    -TargetRepo $Repo `
    -Version $Version `
    -NotesBody $finalNotes `
    -PackagePath $artifacts.PackagePath `
    -ChecksumPath $artifacts.ChecksumPath `
    -ExistingDraft $existingDraft `
    -IsDryRun:$DryRun
