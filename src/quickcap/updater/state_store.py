"""Local update cache, atomic JSON state persistence, and MSI log diagnostics."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any

from quickcap.updater.models import (
    MSI_ASSET_TEMPLATE,
    PendingApplyRecord,
    ReleaseInfo,
    StagedUpdate,
)
from quickcap.updater.versioning import parse_strict_semver99

logger = logging.getLogger(__name__)

STATE_SCHEMA_VERSION: int = 1
STATE_FILENAME: str = "state.json"
PENDING_APPLY_FILENAME: str = "pending_apply.json"

_MSI_MAIN_ENGINE_RE = re.compile(r"MainEngineThread is returning (\d+)", re.IGNORECASE)
_MSI_INSTALL_STATUS_RE = re.compile(
    r"Installation success or error status:\s*(\d+)",
    re.IGNORECASE,
)
_MSI_ERROR_LINE_RE = re.compile(r"\bError\s+(\d+)\.\s*(.{0,180})")


def get_default_updates_dir() -> Path:
    """Return %LOCALAPPDATA%\\QuickCap\\updates (local, never roamed)."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    return base / "QuickCap" / "updates"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f"{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path = target_path.with_name(tmp_name)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except OSError:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _release_to_dict(release: ReleaseInfo) -> dict[str, Any]:
    return {
        "version": release.version,
        "tag_name": release.tag_name,
        "release_notes": release.release_notes,
        "msi_url": release.msi_url,
        "checksums_url": release.checksums_url,
        "msi_size_bytes": release.msi_size_bytes,
    }


def _release_from_dict(raw: Any, *, etag: str = "") -> ReleaseInfo | None:
    if not isinstance(raw, dict):
        return None
    version = raw.get("version")
    tag_name = raw.get("tag_name")
    msi_url = raw.get("msi_url")
    checksums_url = raw.get("checksums_url")
    release_notes = raw.get("release_notes", "")
    msi_size_bytes = raw.get("msi_size_bytes")

    if not all(isinstance(v, str) and v.strip() for v in (version, tag_name, msi_url, checksums_url)):
        return None
    try:
        normalized_ver = parse_strict_semver99(version.strip()).text
    except ValueError:
        return None
    if not isinstance(release_notes, str):
        release_notes = ""
    if msi_size_bytes is not None and (isinstance(msi_size_bytes, bool) or not isinstance(msi_size_bytes, int)):
        msi_size_bytes = None
    return ReleaseInfo(
        version=normalized_ver,
        tag_name=tag_name.strip(),
        release_notes=release_notes,
        msi_url=msi_url.strip(),
        checksums_url=checksums_url.strip(),
        msi_size_bytes=msi_size_bytes,
        etag=etag,
    )


def _staged_to_dict(staged: StagedUpdate) -> dict[str, Any]:
    return {
        "version": staged.version,
        "msi_path": str(staged.msi_path),
        "sha256": staged.sha256,
        "size_bytes": int(staged.size_bytes),
        "release_notes": staged.release_notes,
    }


def _staged_from_dict(raw: Any) -> StagedUpdate | None:
    if not isinstance(raw, dict):
        return None
    version = raw.get("version")
    msi_path = raw.get("msi_path")
    sha256 = raw.get("sha256")
    size_bytes = raw.get("size_bytes")
    release_notes = raw.get("release_notes", "")

    if not all(isinstance(v, str) and v.strip() for v in (version, msi_path, sha256)):
        return None
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
        return None
    try:
        normalized_ver = parse_strict_semver99(version.strip()).text
    except ValueError:
        return None
    if not isinstance(release_notes, str):
        release_notes = ""
    return StagedUpdate(
        version=normalized_ver,
        msi_path=Path(msi_path),
        sha256=sha256.strip().lower(),
        size_bytes=size_bytes,
        release_notes=release_notes,
    )


class UpdateStateStore:
    """Manages local update cache, atomic state.json, pending_apply.json, and stale file cleanup."""

    def __init__(self, updates_dir: Path | None = None) -> None:
        self._updates_dir = Path(updates_dir) if updates_dir is not None else get_default_updates_dir()

    @property
    def updates_dir(self) -> Path:
        return self._updates_dir

    @property
    def state_path(self) -> Path:
        return self._updates_dir / STATE_FILENAME

    @property
    def pending_apply_path(self) -> Path:
        return self._updates_dir / PENDING_APPLY_FILENAME

    def get_version_dir(self, version: str) -> Path:
        sv = parse_strict_semver99(version)
        return self._updates_dir / sv.text

    def get_msi_paths(self, version: str) -> tuple[Path, Path]:
        sv = parse_strict_semver99(version)
        version_dir = self._updates_dir / sv.text
        msi_name = MSI_ASSET_TEMPLATE.format(version=sv.text)
        final_path = version_dir / msi_name
        part_path = version_dir / f"{msi_name}.part"
        return (final_path, part_path)

    def get_msi_log_path(self, version: str) -> Path:
        sv = parse_strict_semver99(version)
        return self._updates_dir / f"msi_install_{sv.text}.log"

    def load_state(self) -> dict[str, Any]:
        """Load state.json; safely delete and return {} if corrupted."""
        if not self.state_path.exists():
            return {}
        try:
            raw_text = self.state_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("state.json root must be a JSON object")
            return parsed
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Corrupt updater state at %s (%s); resetting.", self.state_path, exc)
            try:
                self.state_path.unlink(missing_ok=True)
            except OSError:
                pass
            return {}

    def save_state(self, data: dict[str, Any]) -> None:
        """Atomically persist state.json."""
        payload = dict(data)
        payload["schema_version"] = STATE_SCHEMA_VERSION
        _atomic_write_json(self.state_path, payload)

    def get_etag(self) -> str:
        state = self.load_state()
        etag = state.get("etag", "")
        return etag if isinstance(etag, str) else ""

    def get_notified_version(self) -> str:
        state = self.load_state()
        ver = state.get("notified_version", "")
        return ver if isinstance(ver, str) else ""

    def mark_notified_version(self, version: str) -> None:
        state = self.load_state()
        state["notified_version"] = version
        self.save_state(state)

    def load_cached_release(self) -> ReleaseInfo | None:
        state = self.load_state()
        etag = state.get("etag", "") if isinstance(state.get("etag"), str) else ""
        return _release_from_dict(state.get("cached_release"), etag=etag)

    def load_staged_update(self) -> StagedUpdate | None:
        state = self.load_state()
        return _staged_from_dict(state.get("staged_update"))

    def save_staged_update(
        self,
        staged: StagedUpdate,
        *,
        etag: str,
        cached_release: ReleaseInfo,
    ) -> None:
        state = self.load_state()
        state["etag"] = etag
        state["last_checked_utc"] = _utc_now_iso()
        state["cached_release"] = _release_to_dict(cached_release)
        state["staged_update"] = _staged_to_dict(staged)
        self.save_state(state)

    def save_check_metadata(
        self,
        *,
        etag: str,
        cached_release: ReleaseInfo | None,
        clear_staged: bool = False,
    ) -> None:
        state = self.load_state()
        state["etag"] = etag
        state["last_checked_utc"] = _utc_now_iso()
        if cached_release is not None:
            state["cached_release"] = _release_to_dict(cached_release)
        if clear_staged:
            state.pop("staged_update", None)
        self.save_state(state)

    def clear_etag(self) -> None:
        state = self.load_state()
        if "etag" in state:
            state.pop("etag", None)
            self.save_state(state)

    def clear_staged_update(self) -> None:
        state = self.load_state()
        if "staged_update" in state:
            state.pop("staged_update", None)
            self.save_state(state)

    def load_pending_apply(self) -> PendingApplyRecord | None:
        """Load pending_apply.json; delete safely and return None if corrupted/incomplete."""
        if not self.pending_apply_path.exists():
            return None
        try:
            raw_text = self.pending_apply_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("pending_apply.json root must be an object")
            from_version = parsed.get("from_version")
            target_version = parsed.get("target_version")
            msi_path = parsed.get("msi_path")
            msi_log_path = parsed.get("msi_log_path")
            started_utc = parsed.get("started_utc")
            if not all(
                isinstance(v, str) and v.strip()
                for v in (from_version, target_version, msi_path, msi_log_path, started_utc)
            ):
                raise ValueError("pending_apply.json missing required string fields")
            # Validate target/from versions strictly
            from_sv = parse_strict_semver99(from_version.strip())
            target_sv = parse_strict_semver99(target_version.strip())
            return PendingApplyRecord(
                from_version=from_sv.text,
                target_version=target_sv.text,
                msi_path=Path(msi_path),
                msi_log_path=Path(msi_log_path),
                started_utc=started_utc.strip(),
            )
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning(
                "Corrupt pending_apply marker at %s (%s); clearing safely.",
                self.pending_apply_path,
                exc,
            )
            self.clear_pending_apply()
            return None

    def save_pending_apply(self, record: PendingApplyRecord) -> None:
        payload = {
            "schema_version": STATE_SCHEMA_VERSION,
            "from_version": record.from_version,
            "target_version": record.target_version,
            "msi_path": str(record.msi_path),
            "msi_log_path": str(record.msi_log_path),
            "started_utc": record.started_utc,
        }
        _atomic_write_json(self.pending_apply_path, payload)

    def clear_pending_apply(self) -> None:
        try:
            self.pending_apply_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not delete pending_apply.json: %s", exc)

    def cleanup_stale_files(self, *, keep_version: str | None = None) -> None:
        """Delete stale *.part files and old version folders without touching JSON state or logs."""
        if not self._updates_dir.is_dir():
            return

        keep_name: str | None = None
        if keep_version is not None:
            try:
                keep_name = parse_strict_semver99(keep_version).text
            except ValueError:
                keep_name = None

        try:
            entries = list(self._updates_dir.iterdir())
        except OSError:
            return

        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_file():
                    if entry.name.endswith(".part"):
                        entry.unlink(missing_ok=True)
                    continue
                if entry.is_dir():
                    if keep_name is not None and entry.name == keep_name:
                        for child in list(entry.iterdir()):
                            if child.is_file() and not child.is_symlink() and child.name.endswith(".part"):
                                child.unlink(missing_ok=True)
                    else:
                        shutil.rmtree(entry, ignore_errors=True)
            except OSError as exc:
                logger.debug("Ignoring cleanup error for %s: %s", entry, exc)

    def extract_msi_log_error_summary(self, log_path: Path) -> str:
        """Read tail of UTF-16LE/UTF-8 MSI verbose log and extract concise error summary."""
        target = Path(log_path)
        if not target.is_file():
            return "MSI log unavailable"

        max_tail_bytes = 128 * 1024
        try:
            size = target.stat().st_size
            with open(target, "rb") as fh:
                head_probe = fh.read(min(size, 512))
                is_utf16_le = head_probe.startswith(b"\xff\xfe") or (
                    len(head_probe) >= 4 and head_probe[1::2].count(0) > len(head_probe) // 4
                )
                if size > max_tail_bytes:
                    offset = size - max_tail_bytes
                    if is_utf16_le and (offset % 2 != 0):
                        offset += 1
                    fh.seek(offset)
                else:
                    fh.seek(0)
                raw = fh.read()
        except OSError as exc:
            return f"Could not read MSI log ({exc})"

        if is_utf16_le:
            if raw.startswith(b"\xff\xfe"):
                raw = raw[2:]
            if len(raw) % 2 != 0:
                raw = raw[:-1]
            text = raw.decode("utf-16-le", errors="ignore")
        else:
            text = raw.decode("utf-8", errors="ignore")

        main_matches = _MSI_MAIN_ENGINE_RE.findall(text)
        err_matches = _MSI_ERROR_LINE_RE.findall(text)
        status_matches = _MSI_INSTALL_STATUS_RE.findall(text)

        parts: list[str] = []
        if main_matches:
            parts.append(f"exit code {main_matches[-1]}")
        elif status_matches:
            parts.append(f"exit code {status_matches[-1]}")

        if err_matches:
            code, detail = err_matches[-1]
            cleaned_detail = " ".join(detail.strip().split())
            if cleaned_detail:
                parts.append(f"Error {code}: {cleaned_detail}")
            else:
                parts.append(f"Error {code}")

        if parts:
            return "; ".join(parts)
        return "Windows Installer did not finish upgrading"
