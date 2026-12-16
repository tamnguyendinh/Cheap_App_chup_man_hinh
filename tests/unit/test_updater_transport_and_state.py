"""Offline unit tests for WinHTTP URL/redirect/header safety, UpdateStateStore, and MSI launcher."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import threading

import pytest

from quickcap.updater.apply_orchestrator import (
    build_msiexec_args,
    is_msi_execute_mutex_busy,
)
from quickcap.updater.models import (
    ALLOWED_UPDATE_HOSTS,
    MSI_RELAUNCH_PROPERTY,
    MSI_UI_FLAG,
    PendingApplyRecord,
    ReleaseInfo,
    StagedUpdate,
)
from quickcap.updater.state_store import UpdateStateStore
from quickcap.updater.winhttp_transport import (
    UpdateTransportError,
    WinHttpTransport,
    _sanitize_redirect_headers,
    validate_allowed_https_url,
)


def test_validate_allowed_https_url_accepts_allowlist_and_blocks_unsafe_urls() -> None:
    for host in ALLOWED_UPDATE_HOSTS:
        parsed_host, port, pq = validate_allowed_https_url(f"https://{host}/a/b?x=1")
        assert parsed_host == host
        assert port == 443
        assert pq == "/a/b?x=1"

    # Case-insensitive host normalization & default path "/"
    host, port, pq = validate_allowed_https_url("HTTPS://GitHub.COM")
    assert (host, port, pq) == ("github.com", 443, "/")

    # Reject non-HTTPS, unlisted hosts, spoofed suffixes, userinfo, control chars
    for blocked in (
        "http://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/latest",
        "file:///C:/Windows/System32/calc.exe",
        "https://evil.example.com/payload.msi",
        "https://github.com.evil.com/payload.msi",
        "https://user:pass@github.com/releases/latest",
        "https://github.com/releases/latest\r\nX-Inject: 1",
        "",
    ):
        with pytest.raises(UpdateTransportError) as exc_info:
            validate_allowed_https_url(blocked)
        assert exc_info.value.code == "host_blocked"


def test_sanitize_redirect_headers_strips_api_headers_cross_host() -> None:
    orig = {
        "User-Agent": "QuickCap/0.1.4",
        "Accept": "application/vnd.github+json",
        "If-None-Match": '"etag-123"',
    }
    same_host = _sanitize_redirect_headers(orig, "github.com", "GITHUB.COM", "QuickCap/0.1.4")
    assert same_host == orig

    cross_host = _sanitize_redirect_headers(
        orig,
        "github.com",
        "objects.githubusercontent.com",
        "QuickCap/0.1.4",
    )
    assert cross_host == {"User-Agent": "QuickCap/0.1.4"}
    assert "If-None-Match" not in cross_host
    assert "Accept" not in cross_host


class _FakeWinHttpDll:
    """In-memory WinHTTP double testing manual redirect allowlist, limits, and single-close safety."""

    def __init__(self, responses: list[tuple[int, dict[str, str], bytes]]) -> None:
        self._responses = list(responses)
        self._next_handle = 100
        self.closed_handles: list[int] = []
        self.recorded_requests: list[tuple[str, str, dict[str, str]]] = []
        self._handle_state: dict[int, dict[str, object]] = {}

    def _alloc(self, kind: str, **meta: object) -> int:
        self._next_handle += 1
        h = self._next_handle
        self._handle_state[h] = {"kind": kind, **meta}
        return h

    def WinHttpOpen(self, _ua, _access, _proxy, _bypass, _flags):
        return self._alloc("session")

    def WinHttpSetTimeouts(self, _h, _r, _c, _s, _recv):
        return 1

    def WinHttpSetOption(self, _h, _opt, _buf, _len):
        return 1

    def WinHttpConnect(self, _h_sess, host, _port, _reserved):
        return self._alloc("connect", host=host)

    def WinHttpOpenRequest(self, h_conn, method, path, _v, _ref, _acc, _flags):
        conn_host = self._handle_state[int(h_conn.value)]["host"]
        return self._alloc("request", host=conn_host, method=method, path=path, headers={})

    def WinHttpAddRequestHeaders(self, h_req, hdr_line, _length, _flags):
        st = self._handle_state[int(h_req.value)]
        name, value = hdr_line.strip().split(":", 1)
        st["headers"][name.strip()] = value.strip()  # type: ignore[index]
        return 1

    def WinHttpSendRequest(self, h_req, *_args):
        st = self._handle_state[int(h_req.value)]
        self.recorded_requests.append(
            (str(st["host"]), str(st["path"]), dict(st["headers"]))  # type: ignore[arg-type]
        )
        status, resp_headers, body = self._responses.pop(0)
        st["status"] = status
        st["resp_headers"] = resp_headers
        st["body"] = body
        st["offset"] = 0
        return 1

    def WinHttpReceiveResponse(self, _h_req, _reserved):
        return 1

    def WinHttpQueryHeaders(self, h_req, info_level, _name, buf_ptr, buf_len_ptr, _idx):
        st = self._handle_state[int(h_req.value)]
        if info_level == (19 | 0x20000000):  # status code DWORD
            ctypes.memmove(buf_ptr, ctypes.byref(wintypes.DWORD(int(st["status"]))), 4)
            return 1
        raw_lines = ["HTTP/1.1 200 OK"]
        for k, v in dict(st["resp_headers"]).items():  # type: ignore[arg-type]
            raw_lines.append(f"{k}: {v}")
        raw_text = "\r\n".join(raw_lines) + "\r\n\r\n"
        encoded = (raw_text + "\x00").encode("utf-16-le")
        needed = len(encoded)
        if buf_ptr is None:
            buf_len_ptr._obj.value = needed
            ctypes.set_last_error(122)  # ERROR_INSUFFICIENT_BUFFER
            return 0
        ctypes.memmove(buf_ptr, encoded, needed)
        buf_len_ptr._obj.value = needed
        return 1

    def WinHttpQueryDataAvailable(self, h_req, avail_ptr):
        st = self._handle_state[int(h_req.value)]
        body: bytes = st["body"]  # type: ignore[assignment]
        offset = int(st["offset"])
        avail_ptr._obj.value = max(0, len(body) - offset)
        return 1

    def WinHttpReadData(self, h_req, buf, to_read, read_ptr):
        st = self._handle_state[int(h_req.value)]
        body: bytes = st["body"]  # type: ignore[assignment]
        offset = int(st["offset"])
        chunk = body[offset : offset + int(to_read.value)]
        if chunk:
            ctypes.memmove(buf, chunk, len(chunk))
        st["offset"] = offset + len(chunk)
        read_ptr._obj.value = len(chunk)
        return 1

    def WinHttpCloseHandle(self, h_ptr):
        handle_val = int(h_ptr.value)
        assert handle_val not in self.closed_handles, f"Double-close detected on handle {handle_val}!"
        self.closed_handles.append(handle_val)
        return 1


def test_winhttp_transport_redirect_allowlist_header_hygiene_limit_and_size_cap(tmp_path: Path) -> None:
    # 1. Valid cross-host redirect strips If-None-Match/Accept and preserves User-Agent
    fake_dll = _FakeWinHttpDll(
        [
            (
                302,
                {"Location": "https://objects.githubusercontent.com/dl/checksums.txt"},
                b"",
            ),
            (200, {"Content-Length": "12"}, b"hello-update"),
        ]
    )
    transport = WinHttpTransport()
    transport._winhttp = fake_dll

    resp = transport.get_bytes(
        "https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/checksums.txt",
        headers={
            "User-Agent": "QuickCap/0.1.4",
            "If-None-Match": '"abc"',
            "Accept": "application/vnd.github+json",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert resp.body == b"hello-update"
    assert resp.final_url == "https://objects.githubusercontent.com/dl/checksums.txt"
    assert len(fake_dll.recorded_requests) == 2
    assert fake_dll.recorded_requests[1][0] == "objects.githubusercontent.com"
    assert fake_dll.recorded_requests[1][2] == {"User-Agent": "QuickCap/0.1.4"}

    # Calling abort_active_request() after completion must never double-close any handle
    transport.abort_active_request()

    # 2. Redirect to evil host fails closed with host_blocked
    evil_dll = _FakeWinHttpDll(
        [(302, {"Location": "https://evil.example.com/malicious.msi"}, b"")]
    )
    transport._winhttp = evil_dll
    with pytest.raises(UpdateTransportError) as exc_evil:
        transport.get_bytes("https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/latest")
    assert exc_evil.value.code == "host_blocked"

    # 3. Redirect to http:// downgrade fails closed with host_blocked
    http_dll = _FakeWinHttpDll(
        [(302, {"Location": "http://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/tag/v0.1.5"}, b"")]
    )
    transport._winhttp = http_dll
    with pytest.raises(UpdateTransportError) as exc_http:
        transport.get_bytes("https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/latest")
    assert exc_http.value.code == "host_blocked"

    # 4. Too many redirects fails with redirect_limit
    loop_dll = _FakeWinHttpDll(
        [(302, {"Location": f"https://github.com/hop/{i}"}, b"") for i in range(10)]
    )
    transport._winhttp = loop_dll
    with pytest.raises(UpdateTransportError) as exc_loop:
        transport.get_bytes("https://github.com/hop/0")
    assert exc_loop.value.code == "redirect_limit"

    # 5. Streaming download exceeding max_bytes fails with size_exceeded and deletes .part file
    part_path = tmp_path / "0.1.5" / "quickcap-0.1.5-windows-x64.msi.part"
    oversize_dll = _FakeWinHttpDll([(200, {}, b"X" * 500)])
    transport._winhttp = oversize_dll
    with pytest.raises(UpdateTransportError) as exc_size:
        transport.download_to_file(
            "https://objects.githubusercontent.com/dl/app.msi",
            part_path,
            max_bytes=128,
        )
    assert exc_size.value.code == "size_exceeded"
    assert not part_path.exists()

    # 6. Pre-cancelled event aborts immediately before network I/O
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UpdateTransportError) as exc_cancel:
        transport.get_bytes(
            "https://api.github.com/repos/tamnguyendinh/Cheap_App_quickcap_release/releases/latest",
            cancel_event=cancel,
        )
    assert exc_cancel.value.code == "cancelled"


def test_update_state_store_atomic_persistence_corrupt_recovery_cleanup_and_msi_logs(
    tmp_path: Path,
) -> None:
    store = UpdateStateStore(tmp_path / "updates")

    # 1. Corrupt state.json recovers safely to {}
    store.updates_dir.mkdir(parents=True, exist_ok=True)
    store.state_path.write_text("{corrupt truncated", encoding="utf-8")
    assert store.load_state() == {}
    assert not store.state_path.exists()

    # 2. Save and reload StagedUpdate + cached ReleaseInfo + ETag atomically
    release = ReleaseInfo(
        version="0.1.5",
        tag_name="v0.1.5",
        release_notes="- Improved updater",
        msi_url="https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/quickcap-0.1.5-windows-x64.msi",
        checksums_url="https://github.com/tamnguyendinh/Cheap_App_quickcap_release/releases/download/v0.1.5/checksums.txt",
        msi_size_bytes=1024,
        etag='"W/etag-v015"',
    )
    msi_path, part_path = store.get_msi_paths("0.1.5")
    msi_path.parent.mkdir(parents=True, exist_ok=True)
    msi_path.write_bytes(b"msi-bytes")
    part_path.write_bytes(b"stale-part")

    staged = StagedUpdate(
        version="0.1.5",
        msi_path=msi_path,
        sha256="b" * 64,
        size_bytes=9,
        release_notes="- Improved updater",
    )
    store.save_staged_update(staged, etag=release.etag, cached_release=release)
    store.mark_notified_version("0.1.5")

    assert list(store.updates_dir.glob("*.tmp")) == []
    assert store.get_etag() == '"W/etag-v015"'
    assert store.get_notified_version() == "0.1.5"
    assert store.load_staged_update() == staged
    assert store.load_cached_release() == release

    # 3. PendingApplyRecord atomic roundtrip & corrupt recovery
    log_path = store.get_msi_log_path("0.1.5")
    pending = PendingApplyRecord(
        from_version="0.1.4",
        target_version="0.1.5",
        msi_path=msi_path,
        msi_log_path=log_path,
        started_utc="2026-12-14T15:00:00Z",
    )
    store.save_pending_apply(pending)
    assert store.load_pending_apply() == pending

    store.pending_apply_path.write_text(json.dumps({"from_version": "0.1.4"}), encoding="utf-8")
    assert store.load_pending_apply() is None
    assert not store.pending_apply_path.exists()

    # 4. Path traversal rejected by strict SemVer99 validation
    with pytest.raises(ValueError):
        store.get_version_dir("../outside")
    with pytest.raises(ValueError):
        store.get_msi_log_path("..\\evil")

    # 5. cleanup_stale_files keeps target version + JSON + logs, deletes old versions & *.part
    old_dir = store.get_version_dir("0.1.3")
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "old.msi").write_bytes(b"old")
    (store.updates_dir / "stray.part").write_bytes(b"stray")
    log_path.write_bytes(b"\xff\xfe" + "MainEngineThread is returning 1603\r\n".encode("utf-16-le"))

    store.cleanup_stale_files(keep_version="0.1.5")
    assert not old_dir.exists()
    assert not (store.updates_dir / "stray.part").exists()
    assert not part_path.exists()
    assert msi_path.is_file()
    assert store.state_path.is_file()
    assert log_path.is_file()

    # 6. MSI log error summary parses UTF-16LE (Windows Installer native) and UTF-8
    utf16_log = store.updates_dir / "utf16.log"
    utf16_text = (
        "MSI (s) (10:20): Error 1925. You do not have sufficient privileges.\r\n"
        "MSI (s) (10:20): MainEngineThread is returning 1603\r\n"
    )
    utf16_log.write_bytes(b"\xff\xfe" + utf16_text.encode("utf-16-le"))
    summary16 = store.extract_msi_log_error_summary(utf16_log)
    assert "1603" in summary16
    assert "Error 1925" in summary16

    utf8_log = store.updates_dir / "utf8.log"
    utf8_log.write_text("MSI (c): MainEngineThread is returning 1618\n", encoding="utf-8")
    assert "1618" in store.extract_msi_log_error_summary(utf8_log)

    assert "unavailable" in store.extract_msi_log_error_summary(store.updates_dir / "missing.log").lower()


def test_build_msiexec_args_handles_paths_with_spaces_safely() -> None:
    msi = Path(r"C:\Users\TAM NGUYEN\AppData\Local\QuickCap\updates\0.1.5\quickcap-0.1.5-windows-x64.msi")
    log = Path(r"C:\Users\TAM NGUYEN\AppData\Local\QuickCap\updates\msi_install_0.1.5.log")
    args = build_msiexec_args(msi, log)

    assert args[0].lower().endswith("msiexec.exe")
    assert args[1:] == [
        "/i",
        str(msi),
        MSI_UI_FLAG,
        "/norestart",
        "/l*v",
        str(log),
        MSI_RELAUNCH_PROPERTY,
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 OpenMutexW check")
def test_is_msi_execute_mutex_busy_detects_live_named_mutex() -> None:
    test_mutex_name = r"Local\QuickCap_Test_MsiExecute_Probe_v1"
    assert is_msi_execute_mutex_busy(test_mutex_name) is False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, test_mutex_name)
    assert handle
    try:
        assert is_msi_execute_mutex_busy(test_mutex_name) is True
    finally:
        kernel32.CloseHandle(handle)

    assert is_msi_execute_mutex_busy(test_mutex_name) is False
