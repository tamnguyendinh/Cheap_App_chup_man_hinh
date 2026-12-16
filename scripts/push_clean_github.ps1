# scripts/push_clean_github.ps1
# QuickCap - Clean GitHub Source Publisher
# Day ban source sach len GitHub remote KHONG chua cac thu muc noi bo (docs/, reports/, plans/),
# dong thoi BAO TOAN 100% reports va lich su commit o may local.

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    # Ten Git remote dich (mac dinh: origin)
    [Parameter(Position = 0)]
    [string]$Remote = "origin",

    # Danh sach nhanh remote dich de day source sach (mac dinh: main)
    [Parameter(Position = 1)]
    [string[]]$Branches = @("main"),

    # Cac thu muc noi bo can loai bo khoi cay day len GitHub
    [string[]]$ExcludeDirs = @("docs", "reports", "plans"),

    # Thong diep commit tuy chinh cho ban xuat sach
    [string]$CommitMessage,

    # Tao orphan commit de lich su qua khu chua thu muc noi bo khong bi day len GitHub
    [bool]$Orphan = $true,

    # Bat force push tuong minh (khi $Orphan = $true se tu dong dung --force)
    [switch]$Force,

    # Che do chay thu khong day len remote
    [switch]$DryRun
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

if ($DryRun) {
    $WhatIfPreference = $true
}

Write-Host "[Clean GitHub Publisher] Khoi dong kiem tra an toan cho QuickCap..." -ForegroundColor Cyan

# 1. Kiem tra thu muc goc Git
$repoRoot = (git rev-parse --show-toplevel 2>$null)
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($repoRoot)) {
    throw "Loi: Lenh phai duoc chay ben trong mot Git repository hop le."
}
Set-Location -LiteralPath $repoRoot.Trim()

# 2. Kiem tra remote ton tai
$remotes = @(& git remote)
if (-not ($remotes -contains $Remote)) {
    Write-Host "Canh bao: Remote '$Remote' chua duoc cau hinh tren repo nay." -ForegroundColor Yellow
    Write-Host "Huong dan: git remote add $Remote https://github.com/tamnguyendinh/Cheap_App_quickcap.git" -ForegroundColor DarkCyan
    throw "Dung tien trinh vi thieu cau hinh remote '$Remote'."
}

# 3. Lay thong tin HEAD commit hien tai
$headSha = (& git rev-parse HEAD).Trim()
$shortSha = (& git rev-parse --short HEAD).Trim()
$currentBranch = (& git symbolic-ref --short HEAD 2>$null)
if ($currentBranch) { $currentBranch = $currentBranch.Trim() }
$timestamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")

if (-not $CommitMessage) {
    $CommitMessage = "Release: sanitized QuickCap source export from commit $shortSha ($timestamp)"
}

Write-Host ">>> Nguon Local HEAD: $shortSha (branch: $currentBranch) | Remote Dich: $Remote | Nhanh: $($Branches -join ', ')" -ForegroundColor Gray
Write-Host ">>> Thu muc loai bo khoi GitHub: $($ExcludeDirs -join ', ')" -ForegroundColor DarkYellow

# 4. Tao Index co lap (GIT_INDEX_FILE tam) de loc sach ma khong dung vao workspace local
$gitDir = (& git rev-parse --git-dir).Trim()
$tempIndex = Join-Path $gitDir ("temp_index_" + [Guid]::NewGuid().ToString("N"))
$prevIndex = $env:GIT_INDEX_FILE

try {
    $env:GIT_INDEX_FILE = $tempIndex

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & git read-tree HEAD 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Loi khi nap HEAD vao index tam." }

        foreach ($dir in $ExcludeDirs) {
            & git rm -r --cached --ignore-unmatch --quiet $dir 2>$null
        }

        $cleanFiles = @(& git ls-files)
        if ($LASTEXITCODE -ne 0) { throw "Loi khi liet ke file trong index tam." }
    }
    finally {
        $ErrorActionPreference = $prevEap
    }

    # Xac minh khong con bat ky file nao thuoc ExcludeDirs hay thu muc cam trong clean tree
    foreach ($f in $cleanFiles) {
        $norm = $f.Trim().Replace("\", "/")
        foreach ($dir in $ExcludeDirs) {
            $prefix = ($dir.TrimEnd("/") + "/")
            if ($norm.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) -or $norm -ieq $dir) {
                throw "VI PHAM CLEAN TREE: van con file bi loai tru '$norm' trong cay source sach."
            }
        }
        if ($norm -ieq "AGENTS.md" -or $norm -ieq "CLAUDE.md" -or $norm.StartsWith(".venv/") -or $norm.StartsWith("dist/") -or $norm.StartsWith(".tmp/")) {
            throw "VI PHAM CLEAN TREE: phat hien file cam '$norm' trong cay source sach."
        }
    }

    $cleanTree = (& git write-tree).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($cleanTree)) {
        throw "Loi: Khong the tao clean tree object."
    }

    if ($Orphan) {
        $cleanCommit = (& git commit-tree $cleanTree -m $CommitMessage).Trim()
    } else {
        $cleanCommit = (& git commit-tree $cleanTree -p $headSha -m $CommitMessage).Trim()
    }
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($cleanCommit)) {
        throw "Loi: Khong the tao clean commit."
    }
    Write-Host "Da tao thanh cong Clean Commit: $cleanCommit ($($cleanFiles.Count) files)" -ForegroundColor Green

    # 5. Day sang cac nhanh tren GitHub Remote
    foreach ($branch in $Branches) {
        $refSpec = "${cleanCommit}:refs/heads/${branch}"
        $pushArgs = @("push", $Remote, $refSpec)
        if ($Orphan -or $Force) {
            $pushArgs += "--force"
        }

        if ($DryRun) {
            Write-Host "[DryRun] Clean tree verified ($($cleanFiles.Count) files, 0 excluded files)." -ForegroundColor Green
            Write-Host "[DryRun] Du kien lenh: git $($pushArgs -join ' ')" -ForegroundColor DarkCyan
            continue
        }

        if ($PSCmdlet.ShouldProcess("$Remote/$branch", "Git Push clean commit $cleanCommit")) {
            Write-Host "Dang day code sach sang $Remote/$branch..." -ForegroundColor Cyan
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & git @pushArgs 2>&1 | ForEach-Object { "$_" }
                $pushExit = $LASTEXITCODE
            }
            finally {
                $ErrorActionPreference = $prevEap
            }
            if ($pushExit -ne 0) {
                throw "Loi khi git push sang $Remote/$branch (Exit code: $pushExit)"
            }

            if ($branch -cne $currentBranch) {
                & git update-ref "refs/heads/$branch" $cleanCommit
                if ($LASTEXITCODE -ne 0) {
                    throw "Loi khi cap nhat ref local refs/heads/$branch"
                }
            }
            Write-Host "Day thanh cong sang $Remote/$branch (clean commit: $cleanCommit)!" -ForegroundColor Green
        }
    }
}
finally {
    # 6. Don dep tuyet doi bien moi truong va file index tam
    if ($prevIndex) {
        $env:GIT_INDEX_FILE = $prevIndex
    } else {
        Remove-Item env:GIT_INDEX_FILE -WhatIf:$false -ErrorAction SilentlyContinue
    }
    foreach ($candidate in @($tempIndex, "$tempIndex.lock")) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            Remove-Item -LiteralPath $candidate -Force -WhatIf:$false -ErrorAction SilentlyContinue
        }
    }
}

Write-Host "`nHOAN TAT XUAT BAN SOURCE SACH LEN GITHUB!" -ForegroundColor Green
