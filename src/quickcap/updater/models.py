"""Core data models, FSM states, and immutable constants for QuickCap Auto-Update (Model A)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

UPDATE_GITHUB_REPO: str = "tamnguyendinh/Cheap_App_quickcap_release"
UPDATE_API_LATEST_URL: str = (
    f"https://api.github.com/repos/{UPDATE_GITHUB_REPO}/releases/latest"
)
UPDATE_WEB_LATEST_URL: str = (
    f"https://github.com/{UPDATE_GITHUB_REPO}/releases/latest"
)
UPDATE_DOWNLOAD_BASE_URL: str = (
    f"https://github.com/{UPDATE_GITHUB_REPO}/releases/download"
)
ALLOWED_UPDATE_HOSTS: frozenset[str] = frozenset(
    {
        "api.github.com",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)
MSI_ASSET_TEMPLATE: str = "quickcap-{version}-windows-x64.msi"
CHECKSUMS_ASSET_NAME: str = "checksums.txt"
CHANGELOG_ASSET_NAME: str = "change.md"

MSI_EXPECTED_PRODUCT_NAME: str = "QuickCap"
MSI_EXPECTED_UPGRADE_CODE: str = "{8B3F4C21-6E9D-4A5B-9C12-7D4E5F8A3B10}"
MSI_EXECUTING_MUTEX_NAME: str = r"Global\_MSIExecute"
MSI_UI_FLAG: str = "/passive"
MSI_RELAUNCH_PROPERTY: str = "QUICKCAP_RELAUNCH=1"

MAX_METADATA_BYTES: int = 1 * 1024 * 1024
MAX_MSI_DOWNLOAD_BYTES: int = 35 * 1024 * 1024
MAX_REDIRECTS: int = 5
DOWNLOAD_CHUNK_BYTES: int = 64 * 1024

STARTUP_CHECK_DELAY_MS: int = 15_000
RETRY_BACKOFF_DELAYS_MS: tuple[int, ...] = (60_000, 300_000)
PERIODIC_CHECK_INTERVAL_MS: int = 6 * 60 * 60 * 1000


class UpdateState(Enum):
    """Finite-state machine stages for background update checks and MSI apply."""

    IDLE = "idle"
    CHECKING = "checking"
    UP_TO_DATE = "up_to_date"
    DOWNLOADING = "downloading"
    VERIFYING = "verifying"
    READY_TO_APPLY = "ready_to_apply"
    APPLYING = "applying"
    ERROR = "error"


@dataclass(frozen=True, order=True)
class SemVer99:
    """Strict 3-part SemVer with each component constrained to integer 0..99."""

    major: int
    minor: int
    patch: int

    @property
    def text(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True)
class ReleaseInfo:
    """Normalized metadata for a published GitHub Release."""

    version: str
    tag_name: str
    release_notes: str
    msi_url: str
    checksums_url: str
    msi_size_bytes: int | None = None
    etag: str = ""


@dataclass(frozen=True)
class StagedUpdate:
    """Verified MSI update staged locally under %LocalAppData%\\QuickCap\\updates."""

    version: str
    msi_path: Path
    sha256: str
    size_bytes: int
    release_notes: str


@dataclass(frozen=True)
class PendingApplyRecord:
    """Marker persisted right before spawning detached msiexec.exe."""

    from_version: str
    target_version: str
    msi_path: Path
    msi_log_path: Path
    started_utc: str


@dataclass(frozen=True)
class PostApplyOutcome:
    """Result of reconciling pending_apply.json after QuickCap restarts."""

    status: Literal["none", "succeeded", "failed"]
    from_version: str = ""
    target_version: str = ""
    detail: str = ""
    msi_log_path: Path | None = None


@dataclass(frozen=True)
class UpdateSnapshot:
    """Immutable view of UpdateService state emitted to UI/Tray subscribers."""

    state: UpdateState
    current_version: str
    staged: StagedUpdate | None = None
    error_reason: str = ""


@dataclass(frozen=True)
class ApplyGuardResult:
    """Outcome of pre-apply safety guards or TOCTOU verification."""

    allowed: bool
    error_key: str = ""
    error_params: tuple[tuple[str, str], ...] = ()
