"""Single-flight background update coordinator (FSM, timers, GitHub API + fallback, post-apply)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import threading
from typing import Callable, Literal
from urllib.parse import urljoin, urlsplit

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from quickcap import APP_NAME, APP_VERSION
from quickcap.i18n import tr
from quickcap.updater.apply_orchestrator import MsiApplyOrchestrator
from quickcap.updater.models import (
    CHANGELOG_ASSET_NAME,
    CHECKSUMS_ASSET_NAME,
    MAX_METADATA_BYTES,
    MAX_MSI_DOWNLOAD_BYTES,
    MSI_ASSET_TEMPLATE,
    PERIODIC_CHECK_INTERVAL_MS,
    RETRY_BACKOFF_DELAYS_MS,
    STARTUP_CHECK_DELAY_MS,
    UPDATE_API_LATEST_URL,
    UPDATE_DOWNLOAD_BASE_URL,
    UPDATE_WEB_LATEST_URL,
    ApplyGuardResult,
    PostApplyOutcome,
    ReleaseInfo,
    StagedUpdate,
    UpdateSnapshot,
    UpdateState,
)
from quickcap.updater.state_store import UpdateStateStore
from quickcap.updater.verifier import (
    UpdateVerificationError,
    parse_checksums_txt,
    verify_staged_msi,
)
from quickcap.updater.versioning import (
    extract_changelog_section,
    is_remote_newer,
    parse_release_tag,
    parse_strict_semver99,
)
from quickcap.updater.winhttp_transport import (
    UpdateTransport,
    UpdateTransportError,
    WinHttpTransport,
    validate_allowed_https_url,
)

logger = logging.getLogger(__name__)

_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class _WorkerOutcome:
    kind: Literal["up_to_date", "ready", "error", "cancelled"]
    manual: bool
    release: ReleaseInfo | None = None
    staged: StagedUpdate | None = None
    etag: str = ""
    clear_etag: bool = False
    error_reason: str = ""


class UpdateService(QObject):
    """Coordinates startup/periodic checks, background staging, and safe MSI apply handoff."""

    state_changed = Signal(object)
    update_ready = Signal(object, bool)
    manual_check_feedback = Signal(str, str)
    post_apply_outcome = Signal(object)

    _worker_finished = Signal(object)
    _worker_stage_changed = Signal(object)

    def __init__(
        self,
        *,
        current_version: str = APP_VERSION,
        auto_check_enabled: bool = True,
        transport: UpdateTransport | None = None,
        state_store: UpdateStateStore | None = None,
        orchestrator: MsiApplyOrchestrator | None = None,
        msi_property_reader: Callable[[Path], dict[str, str]] | None = None,
        startup_delay_ms: int = STARTUP_CHECK_DELAY_MS,
        retry_delays_ms: tuple[int, ...] = RETRY_BACKOFF_DELAYS_MS,
        periodic_interval_ms: int = PERIODIC_CHECK_INTERVAL_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._current_version = current_version
        self._auto_check_enabled = bool(auto_check_enabled)
        self._transport: UpdateTransport = transport if transport is not None else WinHttpTransport()
        self._state_store = state_store if state_store is not None else UpdateStateStore()
        self._msi_property_reader = msi_property_reader
        self._orchestrator = (
            orchestrator
            if orchestrator is not None
            else MsiApplyOrchestrator(
                state_store=self._state_store,
                current_version=self._current_version,
                is_capture_idle_fn=lambda: True,
                msi_property_reader=self._msi_property_reader,
            )
        )

        self._startup_delay_ms = max(0, int(startup_delay_ms))
        self._retry_delays_ms = tuple(max(0, int(d)) for d in retry_delays_ms)
        self._periodic_interval_ms = max(1, int(periodic_interval_ms))

        self._state = UpdateState.IDLE
        self._staged_update: StagedUpdate | None = None
        self._error_reason: str = ""
        self._retry_attempt: int = 0
        self._shutting_down: bool = False

        self._cancel_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._on_scheduled_check)

        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._on_scheduled_check)

        self._periodic_timer = QTimer(self)
        self._periodic_timer.setSingleShot(False)
        self._periodic_timer.timeout.connect(self._on_periodic_check)

        self._worker_finished.connect(
            self._on_worker_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self._worker_stage_changed.connect(
            self._on_worker_stage_changed,
            Qt.ConnectionType.QueuedConnection,
        )

    @property
    def snapshot(self) -> UpdateSnapshot:
        return UpdateSnapshot(
            state=self._state,
            current_version=self._current_version,
            staged=self._staged_update,
            error_reason=self._error_reason,
        )

    @property
    def staged_update(self) -> StagedUpdate | None:
        return self._staged_update

    def _set_state(self, new_state: UpdateState, *, error_reason: str = "") -> None:
        changed = (self._state != new_state) or (self._error_reason != error_reason)
        self._state = new_state
        self._error_reason = error_reason
        if changed:
            self.state_changed.emit(self.snapshot)

    def _is_busy(self) -> bool:
        if self._state in (
            UpdateState.CHECKING,
            UpdateState.DOWNLOADING,
            UpdateState.VERIFYING,
            UpdateState.APPLYING,
        ):
            return True
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return True
        return False

    def reconcile_post_apply_state(self) -> PostApplyOutcome:
        """Reconcile pending_apply.json using strict SemVer99 comparison (never raw string compare)."""
        record = self._state_store.load_pending_apply()
        if record is None:
            return PostApplyOutcome(status="none")

        try:
            current_sv = parse_strict_semver99(self._current_version)
            target_sv = parse_strict_semver99(record.target_version)
        except ValueError as exc:
            logger.warning("Invalid version in post-apply reconciliation: %s", exc)
            self._state_store.clear_pending_apply()
            return PostApplyOutcome(status="none")

        if current_sv >= target_sv:
            self._state_store.clear_pending_apply()
            self._state_store.clear_staged_update()
            self._state_store.cleanup_stale_files(keep_version=None)
            outcome = PostApplyOutcome(
                status="succeeded",
                from_version=record.from_version,
                target_version=record.target_version,
                msi_log_path=record.msi_log_path,
            )
            logger.info(
                "Post-apply reconciliation SUCCEEDED: %s -> %s (running v%s)",
                record.from_version,
                record.target_version,
                self._current_version,
            )
        else:
            detail = self._state_store.extract_msi_log_error_summary(record.msi_log_path)
            self._state_store.clear_pending_apply()
            outcome = PostApplyOutcome(
                status="failed",
                from_version=record.from_version,
                target_version=record.target_version,
                detail=detail,
                msi_log_path=record.msi_log_path,
            )
            logger.warning(
                "Post-apply reconciliation FAILED: expected >= %s, running %s (%s)",
                record.target_version,
                self._current_version,
                detail,
            )

        self.post_apply_outcome.emit(outcome)
        return outcome

    def start(self) -> PostApplyOutcome:
        """Reconcile post-apply marker, re-verify cached staged MSI, and arm background timers."""
        self._shutting_down = False
        outcome = self.reconcile_post_apply_state()

        stored_staged = self._state_store.load_staged_update()
        if stored_staged is not None:
            try:
                if not is_remote_newer(stored_staged.version, self._current_version):
                    raise UpdateVerificationError(
                        f"Cached update {stored_staged.version} is not newer than {self._current_version}"
                    )
                verify_staged_msi(
                    stored_staged.msi_path,
                    stored_staged.version,
                    stored_staged.sha256,
                    current_version=self._current_version,
                    msi_property_reader=self._msi_property_reader,
                )
            except (UpdateVerificationError, OSError, ValueError) as exc:
                logger.warning("Discarding invalid cached staged update on startup: %s", exc)
                self._state_store.clear_staged_update()
                self._state_store.cleanup_stale_files(keep_version=None)
            else:
                self._staged_update = stored_staged
                self._set_state(UpdateState.READY_TO_APPLY)
                should_notify = self._state_store.get_notified_version() != stored_staged.version
                if should_notify:
                    try:
                        self._state_store.mark_notified_version(stored_staged.version)
                    except OSError as exc:
                        logger.warning("Could not persist notified_version: %s", exc)
                self.update_ready.emit(stored_staged, should_notify)

        if self._auto_check_enabled:
            self._startup_timer.start(self._startup_delay_ms)
            self._periodic_timer.start(self._periodic_interval_ms)

        return outcome

    def _on_scheduled_check(self) -> None:
        if not self._shutting_down and self._auto_check_enabled:
            self.check_now(manual=False)

    def _on_periodic_check(self) -> None:
        if not self._shutting_down and self._auto_check_enabled:
            self._retry_attempt = 0
            self.check_now(manual=False)

    def check_now(self, *, manual: bool = False) -> bool:
        """Trigger a single-flight background check/stage cycle; returns False if already busy."""
        if self._shutting_down or self._is_busy():
            return False

        self._retry_timer.stop()
        self._cancel_event.clear()

        etag = self._state_store.get_etag()
        cached_release = self._state_store.load_cached_release()
        existing_staged = self._staged_update

        # Preserve self._staged_update while checking for an even newer release
        self._set_state(UpdateState.CHECKING)

        worker = threading.Thread(
            target=self._run_check_worker,
            args=(manual, etag, cached_release, existing_staged),
            name="QuickCapUpdateWorker",
            daemon=True,
        )
        self._worker_thread = worker
        worker.start()
        return True

    def _on_worker_stage_changed(self, stage: object) -> None:
        if self._shutting_down or self._state == UpdateState.APPLYING:
            return
        if isinstance(stage, UpdateState):
            self._set_state(stage)

    def _on_worker_finished(self, result: object) -> None:
        if not isinstance(result, _WorkerOutcome):
            return
        worker = self._worker_thread
        self._worker_thread = None
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.0)
        if self._shutting_down or self._state == UpdateState.APPLYING:
            return

        if result.clear_etag:
            try:
                self._state_store.clear_etag()
            except OSError:
                pass

        if result.kind == "cancelled":
            if self._staged_update is not None:
                self._set_state(UpdateState.READY_TO_APPLY)
            else:
                self._set_state(UpdateState.IDLE)
            return

        if result.kind == "up_to_date":
            self._retry_attempt = 0
            if self._staged_update is not None:
                self._staged_update = None
                try:
                    self._state_store.clear_staged_update()
                    self._state_store.cleanup_stale_files(keep_version=None)
                except OSError as exc:
                    logger.warning("Cleanup after up-to-date failed: %s", exc)
            try:
                self._state_store.save_check_metadata(
                    etag=result.etag,
                    cached_release=result.release,
                    clear_staged=True,
                )
            except OSError as exc:
                logger.warning("Could not persist up-to-date metadata: %s", exc)
            self._set_state(UpdateState.UP_TO_DATE)
            if result.manual:
                self.manual_check_feedback.emit(
                    APP_NAME,
                    tr("update.notify_up_to_date", version=self._current_version),
                )
            return

        if result.kind == "ready" and result.staged is not None and result.release is not None:
            self._retry_attempt = 0
            staged = result.staged
            prev_notified = self._state_store.get_notified_version()
            should_notify_tray = prev_notified != staged.version
            try:
                self._state_store.save_staged_update(
                    staged,
                    etag=result.etag,
                    cached_release=result.release,
                )
                if should_notify_tray:
                    self._state_store.mark_notified_version(staged.version)
                self._state_store.cleanup_stale_files(keep_version=staged.version)
            except OSError as exc:
                logger.warning("Could not persist staged update metadata: %s", exc)

            self._staged_update = staged
            self._set_state(UpdateState.READY_TO_APPLY)
            self.update_ready.emit(staged, should_notify_tray)
            return

        # Error outcome: preserve previously staged valid update if one already exists
        reason = result.error_reason or "unknown error"
        if self._staged_update is not None:
            self._set_state(UpdateState.READY_TO_APPLY)
        else:
            self._set_state(UpdateState.ERROR, error_reason=reason)

        if result.manual:
            self.manual_check_feedback.emit(
                APP_NAME,
                tr("update.notify_check_failed", reason=reason),
            )
        elif self._auto_check_enabled and self._retry_attempt < len(self._retry_delays_ms):
            delay_ms = self._retry_delays_ms[self._retry_attempt]
            self._retry_attempt += 1
            self._retry_timer.start(delay_ms)

    def _run_check_worker(
        self,
        manual: bool,
        etag: str,
        cached_release: ReleaseInfo | None,
        existing_staged: StagedUpdate | None,
    ) -> None:
        clear_etag = False
        part_path: Path | None = None
        final_path: Path | None = None
        staged_newly_created = False

        try:
            release, clear_etag = self._fetch_latest_release(etag=etag, cached_release=cached_release)
            if self._cancel_event.is_set():
                self._worker_finished.emit(_WorkerOutcome(kind="cancelled", manual=manual))
                return

            if release is None:
                # Draft or pre-release ignored (Fail-Closed)
                self._worker_finished.emit(
                    _WorkerOutcome(kind="up_to_date", manual=manual, release=None, etag="", clear_etag=clear_etag)
                )
                return

            if not is_remote_newer(release.version, self._current_version):
                self._worker_finished.emit(
                    _WorkerOutcome(
                        kind="up_to_date",
                        manual=manual,
                        release=release,
                        etag=release.etag,
                        clear_etag=clear_etag,
                    )
                )
                return

            # Reuse already-staged verified MSI if version matches and re-verification passes
            if existing_staged is not None and existing_staged.version == release.version:
                try:
                    verify_staged_msi(
                        existing_staged.msi_path,
                        release.version,
                        existing_staged.sha256,
                        current_version=self._current_version,
                        msi_property_reader=self._msi_property_reader,
                    )
                except (UpdateVerificationError, OSError):
                    pass
                else:
                    reused = StagedUpdate(
                        version=existing_staged.version,
                        msi_path=existing_staged.msi_path,
                        sha256=existing_staged.sha256,
                        size_bytes=existing_staged.size_bytes,
                        release_notes=release.release_notes or existing_staged.release_notes,
                    )
                    self._worker_finished.emit(
                        _WorkerOutcome(
                            kind="ready",
                            manual=manual,
                            release=release,
                            staged=reused,
                            etag=release.etag,
                            clear_etag=clear_etag,
                        )
                    )
                    return

            # Stage new MSI
            self._worker_stage_changed.emit(UpdateState.DOWNLOADING)

            msi_filename = MSI_ASSET_TEMPLATE.format(version=release.version)
            cs_resp = self._transport.get_bytes(
                release.checksums_url,
                headers={"User-Agent": f"{APP_NAME}/{self._current_version}"},
                max_bytes=MAX_METADATA_BYTES,
                follow_redirects=True,
                cancel_event=self._cancel_event,
            )
            if cs_resp.status_code != 200:
                raise UpdateTransportError(
                    f"checksums.txt returned HTTP {cs_resp.status_code}",
                    code="http_status",
                    status_code=cs_resp.status_code,
                )
            expected_sha256 = parse_checksums_txt(
                cs_resp.body.decode("utf-8", errors="strict"),
                msi_filename,
            )

            final_path, part_path = self._state_store.get_msi_paths(release.version)
            _bytes_written, stream_sha256 = self._transport.download_to_file(
                release.msi_url,
                part_path,
                max_bytes=MAX_MSI_DOWNLOAD_BYTES,
                cancel_event=self._cancel_event,
            )

            if self._cancel_event.is_set():
                raise UpdateTransportError("Download cancelled", code="cancelled")

            self._worker_stage_changed.emit(UpdateState.VERIFYING)
            if stream_sha256 != expected_sha256:
                raise UpdateVerificationError("Downloaded MSI SHA-256 mismatch")

            os.replace(part_path, final_path)
            staged_newly_created = True

            actual_sha256, actual_size = verify_staged_msi(
                final_path,
                release.version,
                expected_sha256,
                current_version=self._current_version,
                msi_property_reader=self._msi_property_reader,
            )

            staged = StagedUpdate(
                version=release.version,
                msi_path=final_path,
                sha256=actual_sha256,
                size_bytes=actual_size,
                release_notes=release.release_notes,
            )
            self._worker_finished.emit(
                _WorkerOutcome(
                    kind="ready",
                    manual=manual,
                    release=release,
                    staged=staged,
                    etag=release.etag,
                    clear_etag=clear_etag,
                )
            )
        except UpdateTransportError as exc:
            self._cleanup_failed_download(part_path, final_path if staged_newly_created else None)
            if exc.code == "cancelled" or self._cancel_event.is_set():
                self._worker_finished.emit(_WorkerOutcome(kind="cancelled", manual=manual))
            else:
                logger.warning("Update transport error (%s): %s", exc.code, exc)
                self._worker_finished.emit(
                    _WorkerOutcome(
                        kind="error",
                        manual=manual,
                        clear_etag=clear_etag,
                        error_reason=str(exc),
                    )
                )
        except (UpdateVerificationError, UnicodeDecodeError, ValueError, OSError) as exc:
            self._cleanup_failed_download(part_path, final_path if staged_newly_created else None)
            logger.warning("Update verification/IO error: %s", exc)
            self._worker_finished.emit(
                _WorkerOutcome(
                    kind="error",
                    manual=manual,
                    clear_etag=clear_etag,
                    error_reason=str(exc),
                )
            )
        except Exception as exc:
            self._cleanup_failed_download(part_path, final_path if staged_newly_created else None)
            logger.exception("Unexpected error in update worker")
            self._worker_finished.emit(
                _WorkerOutcome(
                    kind="error",
                    manual=manual,
                    clear_etag=clear_etag,
                    error_reason=str(exc),
                )
            )

    @staticmethod
    def _cleanup_failed_download(part_path: Path | None, bad_final_path: Path | None) -> None:
        for candidate in (part_path, bad_final_path):
            if candidate is not None:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass

    def _fetch_latest_release(
        self,
        *,
        etag: str,
        cached_release: ReleaseInfo | None,
    ) -> tuple[ReleaseInfo | None, bool]:
        """Fetch latest release via GitHub API (with ETag 304) or web redirect fallback on 403/429."""
        base_headers = {
            "User-Agent": f"{APP_NAME}/{self._current_version}",
            "Accept": "application/vnd.github+json",
        }
        req_headers = dict(base_headers)
        if etag:
            req_headers["If-None-Match"] = etag

        resp = self._transport.get_bytes(
            UPDATE_API_LATEST_URL,
            headers=req_headers,
            max_bytes=MAX_METADATA_BYTES,
            follow_redirects=True,
            cancel_event=self._cancel_event,
        )

        clear_etag = False
        if resp.status_code == 304:
            if cached_release is not None:
                try:
                    validate_allowed_https_url(cached_release.msi_url)
                    validate_allowed_https_url(cached_release.checksums_url)
                except UpdateTransportError:
                    cached_release = None
                else:
                    return (cached_release, False)
            # 304 without valid cached_release -> clear stale ETag and retry unconditionally
            clear_etag = True
            resp = self._transport.get_bytes(
                UPDATE_API_LATEST_URL,
                headers=base_headers,
                max_bytes=MAX_METADATA_BYTES,
                follow_redirects=True,
                cancel_event=self._cancel_event,
            )

        if resp.status_code in (403, 429):
            logger.info(
                "GitHub API rate-limited (HTTP %d); falling back to web releases/latest redirect.",
                resp.status_code,
            )
            return (self._fetch_release_via_redirect_fallback(), clear_etag)

        if resp.status_code != 200:
            raise UpdateTransportError(
                f"GitHub releases API returned HTTP {resp.status_code}",
                code="http_status",
                status_code=resp.status_code,
            )

        try:
            data = json.loads(resp.body.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateVerificationError(f"Invalid GitHub release JSON: {exc}") from exc

        if not isinstance(data, dict):
            raise UpdateVerificationError("GitHub release JSON root is not an object")

        if data.get("draft") is True or data.get("prerelease") is True:
            logger.info("Ignoring draft or pre-release from GitHub API (Fail-Closed).")
            return (None, clear_etag)

        raw_tag = data.get("tag_name")
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            raise UpdateVerificationError("GitHub release JSON missing tag_name")

        sv = parse_release_tag(raw_tag)
        expected_msi_name = MSI_ASSET_TEMPLATE.format(version=sv.text)
        assets = data.get("assets")
        if not isinstance(assets, list):
            raise UpdateVerificationError("GitHub release JSON missing assets list")

        msi_url = ""
        msi_size_bytes: int | None = None
        checksums_url = ""

        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = asset.get("name")
            dl_url = asset.get("browser_download_url")
            if not isinstance(name, str) or not isinstance(dl_url, str):
                continue
            if name == expected_msi_name:
                validate_allowed_https_url(dl_url)
                msi_url = dl_url
                raw_size = asset.get("size")
                if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0:
                    msi_size_bytes = raw_size
            elif name == CHECKSUMS_ASSET_NAME:
                validate_allowed_https_url(dl_url)
                checksums_url = dl_url

        if not msi_url or not checksums_url:
            raise UpdateVerificationError(
                f"Release v{sv.text} missing required assets ({expected_msi_name} / {CHECKSUMS_ASSET_NAME})"
            )

        body_text = data.get("body")
        release_notes = body_text.strip() if isinstance(body_text, str) else ""
        new_etag = resp.headers.get("etag", "")

        return (
            ReleaseInfo(
                version=sv.text,
                tag_name=raw_tag.strip(),
                release_notes=release_notes,
                msi_url=msi_url,
                checksums_url=checksums_url,
                msi_size_bytes=msi_size_bytes,
                etag=new_etag,
            ),
            clear_etag,
        )

    def _fetch_release_via_redirect_fallback(self) -> ReleaseInfo:
        """Resolve latest release tag via HEAD /releases/latest Location header (0 API quota)."""
        head_resp = self._transport.head(
            UPDATE_WEB_LATEST_URL,
            headers={"User-Agent": f"{APP_NAME}/{self._current_version}"},
            follow_redirects=False,
            cancel_event=self._cancel_event,
        )
        if head_resp.status_code not in _REDIRECT_STATUS_CODES:
            raise UpdateTransportError(
                f"Web releases/latest fallback returned HTTP {head_resp.status_code}",
                code="http_status",
                status_code=head_resp.status_code,
            )

        location = head_resp.headers.get("location", "").strip()
        if not location:
            raise UpdateVerificationError("Web releases/latest redirect missing Location header")

        resolved_url = urljoin(UPDATE_WEB_LATEST_URL, location)
        validate_allowed_https_url(resolved_url)
        path_segments = [seg for seg in urlsplit(resolved_url).path.split("/") if seg]
        if len(path_segments) < 3 or path_segments[-2] != "tag":
            raise UpdateVerificationError(
                f"Unexpected releases/latest redirect path: '{resolved_url}'"
            )

        raw_tag = path_segments[-1]
        sv = parse_release_tag(raw_tag)
        msi_name = MSI_ASSET_TEMPLATE.format(version=sv.text)
        msi_url = f"{UPDATE_DOWNLOAD_BASE_URL}/{raw_tag}/{msi_name}"
        checksums_url = f"{UPDATE_DOWNLOAD_BASE_URL}/{raw_tag}/{CHECKSUMS_ASSET_NAME}"
        changelog_url = f"{UPDATE_DOWNLOAD_BASE_URL}/{raw_tag}/{CHANGELOG_ASSET_NAME}"
        validate_allowed_https_url(msi_url)
        validate_allowed_https_url(checksums_url)
        validate_allowed_https_url(changelog_url)

        release_notes = ""
        try:
            cl_resp = self._transport.get_bytes(
                changelog_url,
                headers={"User-Agent": f"{APP_NAME}/{self._current_version}"},
                max_bytes=MAX_METADATA_BYTES,
                follow_redirects=True,
                cancel_event=self._cancel_event,
            )
            if cl_resp.status_code == 200:
                release_notes = extract_changelog_section(
                    cl_resp.body.decode("utf-8", errors="replace"),
                    sv.text,
                )
        except Exception as exc:
            logger.debug("Optional change.md fetch in fallback skipped: %s", exc)

        return ReleaseInfo(
            version=sv.text,
            tag_name=raw_tag,
            release_notes=release_notes,
            msi_url=msi_url,
            checksums_url=checksums_url,
            msi_size_bytes=None,
            etag="",
        )

    def apply_ready_update(
        self,
        *,
        teardown_before_spawn: Callable[[], None],
    ) -> ApplyGuardResult:
        """Apply the staged update if guards and TOCTOU re-verify pass."""
        if self._staged_update is None:
            return ApplyGuardResult(
                allowed=False,
                error_key="update.err_verify_failed",
                error_params=(("detail", "no staged update"),),
            )
        if self._state == UpdateState.APPLYING:
            return ApplyGuardResult(allowed=False, error_key="update.err_msi_busy")

        staged = self._staged_update

        def _teardown_wrapper() -> None:
            self._set_state(UpdateState.APPLYING)
            self.shutdown()
            teardown_before_spawn()

        result = self._orchestrator.execute_apply(
            staged,
            teardown_before_spawn=_teardown_wrapper,
        )
        if not result.allowed and result.error_key == "update.err_verify_failed":
            self._staged_update = None
            detail = dict(result.error_params).get("detail", "verification failed")
            self._set_state(UpdateState.ERROR, error_reason=detail)
        return result

    def shutdown(self) -> None:
        """Idempotently stop all timers, abort active WinHTTP handle, and join worker <= 2.0s."""
        self._shutting_down = True
        self._startup_timer.stop()
        self._retry_timer.stop()
        self._periodic_timer.stop()
        self._cancel_event.set()
        try:
            self._transport.abort_active_request()
        except Exception:
            pass

        worker = self._worker_thread
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=2.0)
        self._worker_thread = None
