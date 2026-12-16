"""Offline integration tests for UpdateService FSM, MsiApplyOrchestrator guards, and Qt UI/Tray."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from quickcap.app.bootstrap import UpdateUiCoordinator
from quickcap.app.config_store import AppConfig
from quickcap.i18n import set_language, tr
from quickcap.platform_win.hotkey import ERROR_HOTKEY_ALREADY_REGISTERED, parse_hotkey_string
from quickcap.platform_win.types import CaptureState, HotkeyRegistrationResult
from quickcap.ui.control_window import ControlWindow
from quickcap.ui.tray_controller import TrayController
from quickcap.ui.update_dialog import UpdateReadyDialog
from quickcap.updater.apply_orchestrator import MsiApplyOrchestrator
from quickcap.updater.models import (
    MSI_EXPECTED_PRODUCT_NAME,
    MSI_EXPECTED_UPGRADE_CODE,
    PendingApplyRecord,
    StagedUpdate,
    UpdateState,
)
from quickcap.updater.service import UpdateService
from quickcap.updater.state_store import UpdateStateStore
from quickcap.updater.winhttp_transport import HttpResponse, UpdateTransportError


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(app: QApplication, predicate, timeout_s: float = 3.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    app.processEvents()
    assert predicate(), "Timed out waiting for Qt/worker condition"


def _make_release_json(version: str, *, notes: str = "- Bug fixes", draft: bool = False, prerelease: bool = False) -> bytes:
    tag = f"v{version}"
    msi_name = f"quickcap-{version}-windows-x64.msi"
    payload = {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "body": notes,
        "assets": [
            {
                "name": msi_name,
                "size": 1024,
                "browser_download_url": (
                    f"https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/{tag}/{msi_name}"
                ),
            },
            {
                "name": "checksums.txt",
                "size": 100,
                "browser_download_url": (
                    f"https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/{tag}/checksums.txt"
                ),
            },
        ],
    }
    return json.dumps(payload).encode("utf-8")


class _ScriptedTransport:
    """Offline UpdateTransport double driving scripted API, 304, 403/429 fallback, and downloads."""

    def __init__(self) -> None:
        self.get_responses: list[HttpResponse | Exception] = []
        self.head_responses: list[HttpResponse | Exception] = []
        self.download_payloads: dict[str, bytes] = {}
        self.download_error: Exception | None = None
        self.download_gate: threading.Event | None = None
        self.get_calls: list[tuple[str, dict[str, str]]] = []
        self.head_calls: list[str] = []
        self.download_calls: list[str] = []
        self.aborted = False

    def get_bytes(self, url, *, headers=None, max_bytes=1024 * 1024, follow_redirects=True, cancel_event=None):
        self.get_calls.append((url, dict(headers or {})))
        if not self.get_responses:
            raise AssertionError(f"Unexpected get_bytes({url})")
        nxt = self.get_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def head(self, url, *, headers=None, follow_redirects=False, cancel_event=None):
        self.head_calls.append(url)
        if not self.head_responses:
            raise AssertionError(f"Unexpected head({url})")
        nxt = self.head_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def download_to_file(self, url, dest_part_path, *, max_bytes=35 * 1024 * 1024, cancel_event=None):
        self.download_calls.append(url)
        if self.download_gate is not None:
            while not self.download_gate.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateTransportError("cancelled", code="cancelled")
                time.sleep(0.01)
        if self.download_error is not None:
            raise self.download_error
        data = self.download_payloads[url]
        dest_part_path.parent.mkdir(parents=True, exist_ok=True)
        dest_part_path.write_bytes(data)
        return (len(data), hashlib.sha256(data).hexdigest())

    def abort_active_request(self) -> None:
        self.aborted = True


def _fake_msi_reader(version: str):
    def _reader(_path: Path) -> dict[str, str]:
        return {
            "ProductName": MSI_EXPECTED_PRODUCT_NAME,
            "ProductVersion": f"{version}.0",
            "UpgradeCode": MSI_EXPECTED_UPGRADE_CODE,
            "Manufacturer": "TAM NGUYEN",
        }

    return _reader


def test_update_service_full_stage_cache_reuse_one_time_notify_and_supersede(tmp_path: Path) -> None:
    app = _ensure_qapp()
    store = UpdateStateStore(tmp_path / "updates")
    transport = _ScriptedTransport()

    msi_v015 = b"msi-payload-0.1.5"
    sha_v015 = hashlib.sha256(msi_v015).hexdigest()
    msi_url_v015 = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/quickcap-0.1.5-windows-x64.msi"
    cs_url_v015 = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/checksums.txt"

    transport.get_responses = [
        HttpResponse(200, {"etag": '"etag-015"'}, _make_release_json("0.1.5", notes="- Auto update"), "https://api.github.com/..."),
        HttpResponse(200, {}, f"{sha_v015}  quickcap-0.1.5-windows-x64.msi\n".encode("utf-8"), cs_url_v015),
    ]
    transport.download_payloads[msi_url_v015] = msi_v015

    svc = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        transport=transport,
        state_store=store,
        msi_property_reader=_fake_msi_reader("0.1.5"),
    )
    ready_events: list[tuple[StagedUpdate, bool]] = []
    svc.update_ready.connect(lambda st, notify: ready_events.append((st, notify)))

    try:
        assert svc.start().status == "none"
        assert svc.check_now(manual=False) is True
        _pump_until(app, lambda: svc.snapshot.state == UpdateState.READY_TO_APPLY)

        assert svc.staged_update is not None
        assert svc.staged_update.version == "0.1.5"
        assert svc.staged_update.msi_path.is_file()
        assert len(ready_events) == 1
        assert ready_events[0][1] is True  # 1st notification for 0.1.5
        assert len(transport.download_calls) == 1

        # Second check returns 304 Not Modified -> reuses cached 0.1.5 (0 extra download, notify=False)
        transport.get_responses = [HttpResponse(304, {}, b"", "https://api.github.com/...")]
        assert svc.check_now(manual=False) is True
        _pump_until(app, lambda: len(ready_events) == 2)
        assert transport.get_calls[-1][1].get("If-None-Match") == '"etag-015"'
        assert len(transport.download_calls) == 1
        assert ready_events[1][1] is False  # Already notified for 0.1.5

        # Failed check for a newer release (0.1.6 network error) MUST preserve existing 0.1.5 READY_TO_APPLY
        transport.get_responses = [UpdateTransportError("offline", code="network")]
        assert svc.check_now(manual=False) is True
        _pump_until(app, lambda: svc.snapshot.state == UpdateState.READY_TO_APPLY and len(transport.get_calls) == 4)
        assert svc.staged_update is not None and svc.staged_update.version == "0.1.5"

        # Supersede with 0.1.6 -> downloads 0.1.6, cleans up 0.1.5 directory, notifies once for 0.1.6
        msi_v016 = b"msi-payload-0.1.6"
        sha_v016 = hashlib.sha256(msi_v016).hexdigest()
        msi_url_v016 = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.6/quickcap-0.1.6-windows-x64.msi"
        cs_url_v016 = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.6/checksums.txt"

        svc._msi_property_reader = _fake_msi_reader("0.1.6")
        transport.get_responses = [
            HttpResponse(200, {"etag": '"etag-016"'}, _make_release_json("0.1.6", notes="- v0.1.6 notes"), "https://api.github.com/..."),
            HttpResponse(200, {}, f"{sha_v016}  quickcap-0.1.6-windows-x64.msi\n".encode("utf-8"), cs_url_v016),
        ]
        transport.download_payloads[msi_url_v016] = msi_v016

        assert svc.check_now(manual=False) is True
        _pump_until(app, lambda: len(ready_events) == 3)
        assert svc.staged_update is not None and svc.staged_update.version == "0.1.6"
        assert ready_events[2][1] is True  # New version 0.1.6 notifies once
        assert not store.get_version_dir("0.1.5").exists()
        assert store.get_version_dir("0.1.6").is_dir()
    finally:
        svc.shutdown()


def test_update_service_403_redirect_fallback_304_missing_cache_and_draft_filter(tmp_path: Path) -> None:
    app = _ensure_qapp()
    store = UpdateStateStore(tmp_path / "updates")
    transport = _ScriptedTransport()

    # 1. API 403 -> HEAD /releases/latest redirect -> change.md + checksums.txt + MSI
    msi_bytes = b"msi-fallback-0.1.5"
    sha_hex = hashlib.sha256(msi_bytes).hexdigest()
    msi_url = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/quickcap-0.1.5-windows-x64.msi"
    cl_url = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/change.md"
    cs_url = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/checksums.txt"

    transport.get_responses = [
        HttpResponse(403, {}, b"rate limit exceeded", "https://api.github.com/..."),
        HttpResponse(
            200,
            {},
            b"## [Version 0.1.5] - 2026-12-15\n- Fallback release notes\n\n## [Version 0.1.4]\n- Old\n",
            cl_url,
        ),
        HttpResponse(200, {}, f"{sha_hex}  quickcap-0.1.5-windows-x64.msi\n".encode("utf-8"), cs_url),
    ]
    transport.head_responses = [
        HttpResponse(
            302,
            {"location": "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/tag/v0.1.5"},
            b"",
            "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/latest",
        )
    ]
    transport.download_payloads[msi_url] = msi_bytes

    svc = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        transport=transport,
        state_store=store,
        msi_property_reader=_fake_msi_reader("0.1.5"),
    )
    try:
        assert svc.check_now(manual=False) is True
        _pump_until(app, lambda: svc.snapshot.state == UpdateState.READY_TO_APPLY)
        assert svc.staged_update is not None
        assert svc.staged_update.version == "0.1.5"
        assert svc.staged_update.release_notes == "- Fallback release notes"
        assert len(transport.head_calls) == 1
    finally:
        svc.shutdown()

    # 2. 304 with missing cached_release clears stale ETag and retries without If-None-Match;
    #    draft release is ignored Fail-Closed -> UP_TO_DATE
    store2 = UpdateStateStore(tmp_path / "updates2")
    store2.save_state({"etag": '"stale-etag"'})
    transport2 = _ScriptedTransport()
    transport2.get_responses = [
        HttpResponse(304, {}, b"", "https://api.github.com/..."),
        HttpResponse(200, {}, _make_release_json("0.1.5", draft=True), "https://api.github.com/..."),
    ]
    feedback: list[tuple[str, str]] = []
    svc2 = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        transport=transport2,
        state_store=store2,
        msi_property_reader=_fake_msi_reader("0.1.5"),
    )
    svc2.manual_check_feedback.connect(lambda t, m: feedback.append((t, m)))
    try:
        assert svc2.check_now(manual=True) is True
        _pump_until(app, lambda: svc2.snapshot.state == UpdateState.UP_TO_DATE)
        assert svc2.staged_update is None
        assert "If-None-Match" in transport2.get_calls[0][1]
        assert "If-None-Match" not in transport2.get_calls[1][1]
        assert len(feedback) == 1
    finally:
        svc2.shutdown()


def test_update_service_single_flight_retry_backoff_shutdown_and_post_apply(tmp_path: Path) -> None:
    app = _ensure_qapp()
    store = UpdateStateStore(tmp_path / "updates")
    transport = _ScriptedTransport()

    # Single-flight + cooperative shutdown while blocked in download
    msi_bytes = b"blocked-msi"
    sha_hex = hashlib.sha256(msi_bytes).hexdigest()
    msi_url = "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/quickcap-0.1.5-windows-x64.msi"
    transport.download_gate = threading.Event()
    transport.download_payloads[msi_url] = msi_bytes
    transport.get_responses = [
        HttpResponse(200, {}, _make_release_json("0.1.5"), "https://api.github.com/..."),
        HttpResponse(200, {}, f"{sha_hex}  quickcap-0.1.5-windows-x64.msi\n".encode("utf-8"), "https://github.com/..."),
    ]

    svc = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        transport=transport,
        state_store=store,
        msi_property_reader=_fake_msi_reader("0.1.5"),
    )
    assert svc.check_now(manual=False) is True
    assert svc.check_now(manual=False) is False  # Single-flight rejects concurrent trigger
    _pump_until(app, lambda: len(transport.download_calls) == 1)
    svc.shutdown()
    assert transport.aborted is True

    # Retry backoff fires on auto-check failure
    store_retry = UpdateStateStore(tmp_path / "updates_retry")
    t_retry = _ScriptedTransport()
    t_retry.get_responses = [
        UpdateTransportError("temp net fail 1", code="network"),
        UpdateTransportError("temp net fail 2", code="network"),
    ]
    svc_retry = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=True,
        transport=t_retry,
        state_store=store_retry,
        startup_delay_ms=10,
        retry_delays_ms=(25,),
        periodic_interval_ms=60_000,
    )
    try:
        svc_retry.start()
        _pump_until(app, lambda: len(t_retry.get_calls) == 2 and svc_retry.snapshot.state == UpdateState.ERROR)
    finally:
        svc_retry.shutdown()

    # Post-apply reconciliation: SemVer numeric 0.1.10 >= 0.1.9 (proves no raw string compare!)
    store_ok = UpdateStateStore(tmp_path / "updates_post_ok")
    old_cache_dir = store_ok.get_version_dir("0.1.9")
    old_cache_dir.mkdir(parents=True, exist_ok=True)
    (old_cache_dir / "quickcap-0.1.9-windows-x64.msi").write_bytes(b"old-msi")
    store_ok.save_pending_apply(
        PendingApplyRecord(
            from_version="0.1.8",
            target_version="0.1.9",
            msi_path=old_cache_dir / "quickcap-0.1.9-windows-x64.msi",
            msi_log_path=store_ok.get_msi_log_path("0.1.9"),
            started_utc="2026-12-14T15:00:00Z",
        )
    )
    svc_ok = UpdateService(current_version="0.1.10", auto_check_enabled=False, state_store=store_ok)
    outcome_ok = svc_ok.start()
    assert outcome_ok.status == "succeeded"
    assert outcome_ok.target_version == "0.1.9"
    assert not store_ok.pending_apply_path.exists()
    assert not old_cache_dir.exists()

    # Post-apply reconciliation: Failed upgrade extracts MSI log summary
    store_fail = UpdateStateStore(tmp_path / "updates_post_fail")
    fail_log = store_fail.get_msi_log_path("0.1.5")
    fail_log.parent.mkdir(parents=True, exist_ok=True)
    fail_log.write_bytes(b"\xff\xfe" + "MainEngineThread is returning 1603\r\n".encode("utf-16-le"))
    store_fail.save_pending_apply(
        PendingApplyRecord(
            from_version="0.1.4",
            target_version="0.1.5",
            msi_path=store_fail.get_msi_paths("0.1.5")[0],
            msi_log_path=fail_log,
            started_utc="2026-12-14T15:00:00Z",
        )
    )
    svc_fail = UpdateService(current_version="0.1.4", auto_check_enabled=False, state_store=store_fail)
    outcome_fail = svc_fail.start()
    assert outcome_fail.status == "failed"
    assert "1603" in outcome_fail.detail
    assert not store_fail.pending_apply_path.exists()

    # Corrupted cached staged MSI on startup is discarded cleanly without crash
    store_corrupt = UpdateStateStore(tmp_path / "updates_corrupt_stage")
    bad_msi, _ = store_corrupt.get_msi_paths("0.1.5")
    bad_msi.parent.mkdir(parents=True, exist_ok=True)
    bad_msi.write_bytes(b"corrupted-by-user")
    store_corrupt.save_state(
        {
            "staged_update": {
                "version": "0.1.5",
                "msi_path": str(bad_msi),
                "sha256": "f" * 64,
                "size_bytes": 17,
                "release_notes": "",
            }
        }
    )
    svc_corrupt = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        state_store=store_corrupt,
        msi_property_reader=_fake_msi_reader("0.1.5"),
    )
    svc_corrupt.start()
    assert svc_corrupt.snapshot.state == UpdateState.IDLE
    assert svc_corrupt.staged_update is None
    assert not bad_msi.exists()


def test_apply_orchestrator_guards_toctou_happy_path_and_spawn_error(tmp_path: Path) -> None:
    store = UpdateStateStore(tmp_path / "updates")
    msi_path, _ = store.get_msi_paths("0.1.5")
    msi_path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"valid-staged-msi-0.1.5"
    msi_path.write_bytes(payload)
    staged = StagedUpdate(
        version="0.1.5",
        msi_path=msi_path,
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        release_notes="- Notes",
    )

    events: list[str] = []
    capture_state = {"state": CaptureState.ANNOTATING}
    frozen_flag = {"frozen": False}
    msi_busy_flag = {"busy": True}

    orch = MsiApplyOrchestrator(
        store,
        "0.1.4",
        is_capture_idle_fn=lambda: capture_state["state"] == CaptureState.IDLE,
        is_frozen_fn=lambda: frozen_flag["frozen"],
        is_msi_busy_fn=lambda: msi_busy_flag["busy"],
        msi_property_reader=_fake_msi_reader("0.1.5"),
        spawner=lambda msi, log: (events.append(f"spawn:{msi.name}:{log.name}") or 4321),
        exit_fn=lambda code: events.append(f"exit:{code}"),
        fallback_error_notifier=lambda t, m: events.append(f"fallback:{t}:{m}"),
    )

    # 1. Capture active blocks apply
    res_capture = orch.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_capture.allowed is False
    assert res_capture.error_key == "update.err_capture_active"
    assert events == []

    # 2. Dev mode blocks apply
    capture_state["state"] = CaptureState.IDLE
    res_dev = orch.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_dev.allowed is False
    assert res_dev.error_key == "update.err_dev_mode"
    assert events == []

    # 3. MSI busy blocks apply
    frozen_flag["frozen"] = True
    res_busy = orch.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_busy.allowed is False
    assert res_busy.error_key == "update.err_msi_busy"
    assert events == []

    # 4. Happy path writes pending_apply.json, tears down BEFORE spawn, spawns, and exits 0
    msi_busy_flag["busy"] = False
    res_ok = orch.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_ok.allowed is True
    assert events == [
        "teardown",
        "spawn:quickcap-0.1.5-windows-x64.msi:msi_install_0.1.5.log",
        "exit:0",
    ]
    assert store.load_pending_apply() is not None
    assert store.load_pending_apply().target_version == "0.1.5"

    # 5. Spawn OSError after teardown clears pending_apply.json, notifies fallback, exits 1
    events.clear()
    orch_err = MsiApplyOrchestrator(
        store,
        "0.1.4",
        is_capture_idle_fn=lambda: True,
        is_frozen_fn=lambda: True,
        is_msi_busy_fn=lambda: False,
        msi_property_reader=_fake_msi_reader("0.1.5"),
        spawner=lambda _msi, _log: (_ for _ in ()).throw(OSError("spawn denied")),
        exit_fn=lambda code: events.append(f"exit:{code}"),
        fallback_error_notifier=lambda t, m: events.append(f"fallback:{t}:{m}"),
    )
    res_spawn_err = orch_err.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_spawn_err.allowed is False
    assert res_spawn_err.error_key == "update.err_launch_failed"
    assert store.load_pending_apply() is None
    assert events[0] == "teardown"
    assert events[1].startswith("fallback:QuickCap:")
    assert events[2] == "exit:1"

    # 6. TOCTOU tamper clears cache and returns err_verify_failed without teardown
    events.clear()
    msi_path.write_bytes(b"tampered-bytes")
    res_tamper = orch.execute_apply(staged, teardown_before_spawn=lambda: events.append("teardown"))
    assert res_tamper.allowed is False
    assert res_tamper.error_key == "update.err_verify_failed"
    assert events == []
    assert not msi_path.exists()


def test_control_window_topbar_update_button_layout_dialog_and_tray_hot_i18n(tmp_path: Path) -> None:
    app = _ensure_qapp()
    set_language("vi")

    cw = ControlWindow(AppConfig(hotkey="Ctrl+Shift+Q", language="vi"))
    tray = TrayController("Ctrl+Shift+Q")
    btn_clicks: list[int] = []
    tray_clicks: list[int] = []
    cw.update_button_clicked.connect(lambda: btn_clicks.append(1))
    tray.update_action_requested.connect(lambda: tray_clicks.append(1))

    try:
        cw.show()
        app.processEvents()

        # Hidden by default
        assert cw.btn_update_ready.isVisible() is False
        assert tray._act_update.text() == "Kiểm tra cập nhật"

        def _assert_topbar_layout_clean() -> None:
            app.processEvents()
            title_geo = cw.lbl_header_title.geometry()
            btn_geo = cw.btn_update_ready.geometry()
            cmb_geo = cw.cmb_language.geometry()

            assert cw.btn_update_ready.isVisible() is True
            assert title_geo.width() >= cw.lbl_header_title.sizeHint().width()
            assert title_geo.right() < btn_geo.left()
            assert btn_geo.right() < cmb_geo.left()
            assert not title_geo.intersects(btn_geo)
            assert not btn_geo.intersects(cmb_geo)
            assert not title_geo.intersects(cmb_geo)
            assert cw.width() >= cw.minimumSizeHint().width()
            assert cw.height() >= cw.minimumSizeHint().height()

        # Show update pill in Vietnamese
        cw.set_update_ready_version("0.1.5")
        tray.set_update_ready_version("0.1.5")
        assert cw.btn_update_ready.text() == "Cập nhật"
        assert "0.1.5" in cw.btn_update_ready.toolTip()
        assert tray._act_update.text() == "Cập nhật lên v0.1.5..."
        _assert_topbar_layout_clean()

        # Add long hotkey conflict text and verify layout remains unclipped
        spec_k = parse_hotkey_string("Ctrl+Shift+K")
        cw.set_hotkey_status(
            HotkeyRegistrationResult(
                registered=False,
                spec=spec_k,
                error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
                error_message="Conflict",
                error_key="hotkey.err_already_registered",
                error_params=(("hotkey", "Ctrl+Shift+K"),),
            ),
            active_hotkey_text="Ctrl+Shift+Q",
        )
        _assert_topbar_layout_clean()

        # Hot-switch to English and verify both topbar pill & tray action update + layout invariant holds
        set_language("en")
        cw.retranslate_ui()
        tray.retranslate_ui()
        assert cw.btn_update_ready.text() == "Update"
        assert "0.1.5" in cw.btn_update_ready.toolTip()
        assert tray._act_update.text() == "Update to v0.1.5..."
        _assert_topbar_layout_clean()

        # Signals emit on interaction
        cw.btn_update_ready.click()
        tray._act_update.trigger()
        assert btn_clicks == [1]
        assert tray_clicks == [1]

        # UpdateReadyDialog guarded OK + inline error + hot retranslate VI <-> EN
        staged = StagedUpdate(
            version="0.1.5",
            msi_path=tmp_path / "quickcap-0.1.5-windows-x64.msi",
            sha256="c" * 64,
            size_bytes=512,
            release_notes="",
        )
        dlg = UpdateReadyDialog("0.1.4", staged, parent=cw)
        ok_emits: list[int] = []
        dlg.confirm_apply_requested.connect(lambda: ok_emits.append(1))
        try:
            dlg.show()
            app.processEvents()
            assert dlg.windowTitle() == "QuickCap Update"
            assert "0.1.5" in dlg.lbl_heading.text()
            assert "0.1.4" in dlg.lbl_body.text()
            assert dlg.txt_release_notes.toPlainText() == "No additional release notes."
            assert dlg.btn_ok.text() == "OK"
            assert dlg.btn_later.text() == "Later"
            assert dlg.lbl_inline_error.isVisible() is False

            # Clicking OK emits confirm_apply_requested, disables buttons, and keeps dialog open
            dlg.btn_ok.click()
            app.processEvents()
            assert ok_emits == [1]
            assert dlg.isVisible() is True
            assert dlg.btn_ok.isEnabled() is False
            assert dlg.btn_later.isEnabled() is False

            # Showing inline error re-enables buttons and stays open
            dlg.show_apply_error(
                "Please finish or close the active capture session before updating.",
                error_key="update.err_capture_active",
            )
            app.processEvents()
            assert dlg.lbl_inline_error.isVisible() is True
            assert dlg.btn_ok.isEnabled() is True
            assert dlg.btn_later.isEnabled() is True

            # Hot switch back to Vietnamese updates dialog & active inline error
            set_language("vi")
            dlg.retranslate_ui()
            app.processEvents()
            assert dlg.windowTitle() == "Cập nhật QuickCap"
            assert dlg.btn_later.text() == "Để sau"
            assert dlg.txt_release_notes.toPlainText() == "Không có ghi chú phát hành bổ sung."
            assert "phiên chụp màn hình" in dlg.lbl_inline_error.text()
        finally:
            dlg.close()

        # Clearing staged version hides pill button and reverts tray menu
        cw.set_update_ready_version(None)
        tray.set_update_ready_version(None)
        app.processEvents()
        assert cw.btn_update_ready.isVisible() is False
        assert tray._act_update.text() == "Kiểm tra cập nhật"
    finally:
        set_language("vi")
        cw.allow_quit()
        cw.close()


def test_update_ui_coordinator_window_modal_and_two_way_capture_mutual_exclusion(
    tmp_path: Path,
) -> None:
    """Regression suite for FINDING-01: WindowModal + 2-way mutual exclusion + Layer 3 I1 guard."""
    app = _ensure_qapp()
    set_language("vi")

    store = UpdateStateStore(tmp_path / "updates_finding01")
    msi_path, _ = store.get_msi_paths("0.1.5")
    msi_path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"valid-staged-msi-finding01"
    msi_path.write_bytes(payload)
    staged = StagedUpdate(
        version="0.1.5",
        msi_path=msi_path,
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        release_notes="- Fix autostart & modal race",
    )

    class _FakeOverlayCoordinator:
        def __init__(self) -> None:
            self.state: CaptureState = CaptureState.IDLE
            self.started_sources: list[str] = []

        def start_capture_session(self, source: str = "hotkey") -> bool:
            if self.state != CaptureState.IDLE:
                return False
            self.started_sources.append(source)
            self.state = CaptureState.SELECTING
            return True

    class _RecordingTray(TrayController):
        def __init__(self) -> None:
            super().__init__("Ctrl+Shift+A")
            self.notifications: list[tuple[str, str]] = []

        def show_notification(self, title: str, message: str, duration_ms: int = 3500) -> None:
            _ = duration_ms
            self.notifications.append((title, message))

    class _RecordingControlWindow(ControlWindow):
        def __init__(self) -> None:
            super().__init__(
                AppConfig(hotkey="Ctrl+Shift+A", language="vi"),
                foreground_activator=lambda _hwnd: (True, ""),
            )
            self.present_calls: int = 0

        def present(self) -> None:
            self.present_calls += 1
            super().present()

    fake_coord = _FakeOverlayCoordinator()
    cw = _RecordingControlWindow()
    tray = _RecordingTray()

    teardown_calls: list[int] = []
    orch = MsiApplyOrchestrator(
        store,
        "0.1.4",
        is_capture_idle_fn=lambda: fake_coord.state == CaptureState.IDLE,
        is_frozen_fn=lambda: True,
        is_msi_busy_fn=lambda: False,
        msi_property_reader=_fake_msi_reader("0.1.5"),
        spawner=lambda _msi, _log: 9999,
        exit_fn=lambda _code: None,
    )
    svc = UpdateService(
        current_version="0.1.4",
        auto_check_enabled=False,
        state_store=store,
        orchestrator=orch,
    )
    svc._staged_update = staged
    svc._set_state(UpdateState.READY_TO_APPLY)
    cw.set_update_ready_version(staged.version)
    tray.set_update_ready_version(staged.version)

    event_log: list[str] = []

    def _record_process_events() -> None:
        event_log.append("process_events")
        app.processEvents()

    def _record_dwm_flush() -> bool:
        event_log.append("dwm_flush")
        return True

    update_ui = UpdateUiCoordinator(
        coordinator=fake_coord,  # type: ignore[arg-type]
        control_window=cw,
        tray=tray,
        update_service=svc,
        teardown_before_spawn=lambda: teardown_calls.append(1),
        current_version="0.1.4",
        dwm_flush_fn=_record_dwm_flush,
        process_events_fn=_record_process_events,
    )

    try:
        cw.show()
        app.processEvents()

        # 1. Direction 1: CaptureState != IDLE blocks BOTH open_update_dialog() and handle_tray_update_action()
        fake_coord.state = CaptureState.SELECTING
        assert update_ui.open_update_dialog() is None
        assert update_ui.active_dialog is None
        assert len(tray.notifications) == 1
        assert tray.notifications[-1][1] == tr("update.err_capture_active")

        present_before = cw.present_calls
        fake_coord.state = CaptureState.ANNOTATING
        update_ui.handle_tray_update_action()
        assert cw.present_calls == present_before  # MUST NOT raise ControlWindow behind overlay
        assert update_ui.active_dialog is None
        assert len(tray.notifications) == 2
        assert tray.notifications[-1][1] == tr("update.err_capture_active")

        # 2. In IDLE, tray update action presents ControlWindow and opens WindowModal UpdateReadyDialog
        fake_coord.state = CaptureState.IDLE
        update_ui.handle_tray_update_action()
        app.processEvents()
        assert cw.present_calls == present_before + 1
        dlg = update_ui.active_dialog
        assert dlg is not None
        assert dlg.isVisible() is True
        assert dlg.windowModality() == Qt.WindowModality.WindowModal

        # 3. Direction 2 (hotkey): auto-closes UpdateReadyDialog, flushes events + DWM, starts capture,
        #    and preserves staged_update & ControlWindow topbar Update button
        event_log.clear()
        assert update_ui.start_capture_session("hotkey") is True
        app.processEvents()
        assert update_ui.active_dialog is None
        assert dlg.isVisible() is False
        assert event_log[0] == "process_events"
        assert "dwm_flush" in event_log
        assert fake_coord.started_sources == ["hotkey"]
        assert svc.staged_update is staged
        assert cw.btn_update_ready.isVisible() is True

        # 4. Direction 2 (tray): same clean close + flush when triggered from tray while dialog is open
        fake_coord.state = CaptureState.IDLE
        dlg2 = update_ui.open_update_dialog()
        assert dlg2 is not None and dlg2.isVisible() is True
        event_log.clear()
        assert update_ui.start_capture_session("tray") is True
        app.processEvents()
        assert update_ui.active_dialog is None
        assert dlg2.isVisible() is False
        assert event_log[0] == "process_events"
        assert "dwm_flush" in event_log
        assert fake_coord.started_sources == ["hotkey", "tray"]

        # 5. Normal capture with NO open dialog does not run redundant dialog-close DWM flushes
        fake_coord.state = CaptureState.IDLE
        event_log.clear()
        assert update_ui.start_capture_session("hotkey") is True
        assert event_log == []
        assert fake_coord.started_sources == ["hotkey", "tray", "hotkey"]

        # 6. UpdateState.APPLYING ignores capture triggers from all 3 entrypoints
        fake_coord.state = CaptureState.IDLE
        svc._set_state(UpdateState.APPLYING)
        for src in ("hotkey", "tray", "control_window"):
            assert update_ui.start_capture_session(src) is False
        assert fake_coord.started_sources == ["hotkey", "tray", "hotkey"]

        # 7. Layer 3 Defense-in-Depth (Invariant I1): confirm_apply_requested blocked if capture became active
        svc._set_state(UpdateState.READY_TO_APPLY)
        dlg3 = update_ui.open_update_dialog()
        assert dlg3 is not None and dlg3.isVisible() is True
        fake_coord.state = CaptureState.ANNOTATING
        dlg3.btn_ok.click()
        app.processEvents()
        assert teardown_calls == []
        assert dlg3.isVisible() is True
        assert dlg3.lbl_inline_error.isVisible() is True
        assert dlg3.lbl_inline_error.text() == tr("update.err_capture_active")
        assert dlg3.btn_ok.isEnabled() is True
        assert dlg3.btn_later.isEnabled() is True

        # Live retranslate via UpdateUiCoordinator updates open dialog & active inline error
        set_language("en")
        update_ui.retranslate_active_dialog()
        app.processEvents()
        assert dlg3.windowTitle() == "QuickCap Update"
        assert dlg3.lbl_inline_error.text() == tr("update.err_capture_active")
    finally:
        update_ui.close_active_dialog()
        svc.shutdown()
        set_language("vi")
        cw.allow_quit()
        cw.close()
