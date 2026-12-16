"""0-OpenSSL Windows native HTTPS transport backed by winhttp.dll via ctypes."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import sys
import threading
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from quickcap import APP_NAME, APP_VERSION
from quickcap.updater.models import (
    ALLOWED_UPDATE_HOSTS,
    DOWNLOAD_CHUNK_BYTES,
    MAX_METADATA_BYTES,
    MAX_MSI_DOWNLOAD_BYTES,
    MAX_REDIRECTS,
)

# WinHTTP constants
_WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
_WINHTTP_FLAG_SECURE = 0x00800000
_WINHTTP_FLAG_REFRESH = 0x00000100

_WINHTTP_OPTION_SECURE_PROTOCOLS = 84
_WINHTTP_OPTION_REDIRECT_POLICY = 88
_WINHTTP_OPTION_REDIRECT_POLICY_NEVER = 0

_WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_2 = 0x00000800
_WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_3 = 0x00002000

_WINHTTP_QUERY_STATUS_CODE = 19
_WINHTTP_QUERY_RAW_HEADERS_CRLF = 22
_WINHTTP_QUERY_FLAG_NUMBER = 0x20000000

_WINHTTP_ADDREQ_FLAG_ADD = 0x20000000
_WINHTTP_ADDREQ_FLAG_REPLACE = 0x80000000

_ERROR_INVALID_PARAMETER = 87
_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_WINHTTP_TIMEOUT = 12002
_ERROR_WINHTTP_OPERATION_CANCELLED = 12017

_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_DEFAULT_USER_AGENT = f"{APP_NAME}/{APP_VERSION}"

_DEFAULT_RESOLVE_TIMEOUT_MS = 10_000
_DEFAULT_CONNECT_TIMEOUT_MS = 15_000
_DEFAULT_SEND_TIMEOUT_MS = 15_000
_DEFAULT_RECEIVE_TIMEOUT_MS = 30_000


@dataclass(frozen=True)
class HttpResponse:
    """Normalized HTTP response returned by UpdateTransport."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    final_url: str


class UpdateTransportError(RuntimeError):
    """Structured transport failure raised by UpdateTransport implementations."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "network",
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class UpdateTransport(Protocol):
    """Transport protocol enabling 100% offline dependency injection in tests."""

    def get_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int = MAX_METADATA_BYTES,
        follow_redirects: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> HttpResponse: ...

    def head(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> HttpResponse: ...

    def download_to_file(
        self,
        url: str,
        dest_part_path: Path,
        *,
        max_bytes: int = MAX_MSI_DOWNLOAD_BYTES,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str]: ...

    def abort_active_request(self) -> None: ...


def validate_allowed_https_url(
    url: str,
    allowed_hosts: frozenset[str] = ALLOWED_UPDATE_HOSTS,
) -> tuple[str, int, str]:
    """Validate that `url` uses https://, has no userinfo, and targets an allowlisted host."""
    if not isinstance(url, str):
        raise UpdateTransportError("URL must be a string", code="host_blocked")

    cleaned = url.strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise UpdateTransportError("URL is empty or contains control characters", code="host_blocked")

    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise UpdateTransportError(f"Malformed URL: {exc}", code="host_blocked") from exc

    if parsed.scheme.lower() != "https":
        raise UpdateTransportError(
            f"Non-HTTPS URL scheme rejected: '{parsed.scheme}'",
            code="host_blocked",
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise UpdateTransportError("URL userinfo is not allowed", code="host_blocked")

    host = (parsed.hostname or "").strip().lower()
    if not host or host not in {h.lower() for h in allowed_hosts}:
        raise UpdateTransportError(
            f"Host '{host or '<empty>'}' is not in ALLOWED_UPDATE_HOSTS",
            code="host_blocked",
        )

    try:
        port = parsed.port if parsed.port is not None else 443
    except ValueError as exc:
        raise UpdateTransportError(f"Invalid URL port: {exc}", code="host_blocked") from exc
    if port < 1 or port > 65535:
        raise UpdateTransportError(f"Out-of-range URL port: {port}", code="host_blocked")

    path = parsed.path or "/"
    path_and_query = f"{path}?{parsed.query}" if parsed.query else path
    return (host, port, path_and_query)


def _load_winhttp_dll():
    """Load winhttp.dll with explicit x64-safe ctypes argtypes/restypes (c_void_p for HINTERNET)."""
    if sys.platform != "win32":
        raise OSError("winhttp.dll is only available on Windows")

    winhttp = ctypes.WinDLL("winhttp", use_last_error=True)

    hinternet = ctypes.c_void_p
    dword = wintypes.DWORD
    lpdword = ctypes.POINTER(wintypes.DWORD)
    lpcwstr = wintypes.LPCWSTR
    lpvoid = ctypes.c_void_p

    winhttp.WinHttpOpen.argtypes = [lpcwstr, dword, lpcwstr, lpcwstr, dword]
    winhttp.WinHttpOpen.restype = hinternet

    winhttp.WinHttpSetTimeouts.argtypes = [
        hinternet,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL

    winhttp.WinHttpSetOption.argtypes = [hinternet, dword, lpvoid, dword]
    winhttp.WinHttpSetOption.restype = wintypes.BOOL

    winhttp.WinHttpConnect.argtypes = [hinternet, lpcwstr, wintypes.WORD, dword]
    winhttp.WinHttpConnect.restype = hinternet

    winhttp.WinHttpOpenRequest.argtypes = [
        hinternet,
        lpcwstr,
        lpcwstr,
        lpcwstr,
        lpcwstr,
        lpvoid,
        dword,
    ]
    winhttp.WinHttpOpenRequest.restype = hinternet

    winhttp.WinHttpAddRequestHeaders.argtypes = [hinternet, lpcwstr, dword, dword]
    winhttp.WinHttpAddRequestHeaders.restype = wintypes.BOOL

    winhttp.WinHttpSendRequest.argtypes = [
        hinternet,
        lpcwstr,
        dword,
        lpvoid,
        dword,
        dword,
        ctypes.c_size_t,
    ]
    winhttp.WinHttpSendRequest.restype = wintypes.BOOL

    winhttp.WinHttpReceiveResponse.argtypes = [hinternet, lpvoid]
    winhttp.WinHttpReceiveResponse.restype = wintypes.BOOL

    winhttp.WinHttpQueryHeaders.argtypes = [
        hinternet,
        dword,
        lpcwstr,
        lpvoid,
        lpdword,
        lpdword,
    ]
    winhttp.WinHttpQueryHeaders.restype = wintypes.BOOL

    winhttp.WinHttpQueryDataAvailable.argtypes = [hinternet, lpdword]
    winhttp.WinHttpQueryDataAvailable.restype = wintypes.BOOL

    winhttp.WinHttpReadData.argtypes = [hinternet, lpvoid, dword, lpdword]
    winhttp.WinHttpReadData.restype = wintypes.BOOL

    winhttp.WinHttpCloseHandle.argtypes = [hinternet]
    winhttp.WinHttpCloseHandle.restype = wintypes.BOOL

    return winhttp


def probe_winhttp_available() -> tuple[bool, str]:
    """Offline WinHTTP readiness probe for --self-check (zero network traffic)."""
    if sys.platform != "win32":
        return (False, "winhttp.dll is only supported on Windows")
    try:
        winhttp = _load_winhttp_dll()
        ctypes.set_last_error(0)
        h_session = winhttp.WinHttpOpen(
            _DEFAULT_USER_AGENT,
            _WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            None,
            None,
            0,
        )
        if not h_session:
            err = ctypes.get_last_error()
            return (False, f"WinHttpOpen failed (Win32 error {err})")
        try:
            return (True, "winhttp.dll OK")
        finally:
            winhttp.WinHttpCloseHandle(ctypes.c_void_p(h_session))
    except Exception as exc:
        return (False, f"winhttp.dll probe error: {exc}")


def _parse_raw_headers(raw_crlf: str) -> dict[str, str]:
    """Parse HTTP raw headers into a lowercase-key dict (skipping status line)."""
    headers: dict[str, str] = {}
    lines = raw_crlf.split("\r\n")
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        name, value = line.split(":", 1)
        key = name.strip().lower()
        if key:
            headers[key] = value.strip()
    return headers


def _sanitize_redirect_headers(
    original_headers: dict[str, str],
    prev_host: str,
    next_host: str,
    user_agent: str,
) -> dict[str, str]:
    """Strip sensitive/API headers when redirecting across hosts, preserving only User-Agent."""
    if prev_host.lower() == next_host.lower():
        return dict(original_headers)
    ua_value = user_agent
    for k, v in original_headers.items():
        if k.lower() == "user-agent" and v.strip():
            ua_value = v.strip()
            break
    return {"User-Agent": ua_value}


def _classify_winhttp_error(
    win_err: int,
    *,
    cancel_event: threading.Event | None,
    operation: str,
) -> UpdateTransportError:
    if (cancel_event is not None and cancel_event.is_set()) or (
        win_err == _ERROR_WINHTTP_OPERATION_CANCELLED
    ):
        return UpdateTransportError(
            f"WinHTTP {operation} cancelled (error {win_err})",
            code="cancelled",
        )
    if win_err == _ERROR_WINHTTP_TIMEOUT:
        return UpdateTransportError(
            f"WinHTTP {operation} timed out (error {win_err})",
            code="timeout",
        )
    return UpdateTransportError(
        f"WinHTTP {operation} failed (Win32 error {win_err})",
        code="network",
    )


class WinHttpTransport:
    """Windows native HTTPS client using winhttp.dll with AutoProxy, TLS 1.2/1.3, and strict allowlist."""

    def __init__(
        self,
        *,
        user_agent: str = _DEFAULT_USER_AGENT,
        allowed_hosts: frozenset[str] = ALLOWED_UPDATE_HOSTS,
        resolve_timeout_ms: int = _DEFAULT_RESOLVE_TIMEOUT_MS,
        connect_timeout_ms: int = _DEFAULT_CONNECT_TIMEOUT_MS,
        send_timeout_ms: int = _DEFAULT_SEND_TIMEOUT_MS,
        receive_timeout_ms: int = _DEFAULT_RECEIVE_TIMEOUT_MS,
    ) -> None:
        self._user_agent = user_agent
        self._allowed_hosts = frozenset(h.lower() for h in allowed_hosts)
        self._resolve_timeout_ms = resolve_timeout_ms
        self._connect_timeout_ms = connect_timeout_ms
        self._send_timeout_ms = send_timeout_ms
        self._receive_timeout_ms = receive_timeout_ms

        self._active_lock = threading.Lock()
        self._active_request_handle: int | None = None
        self._winhttp = None

    def _get_winhttp(self):
        if self._winhttp is None:
            self._winhttp = _load_winhttp_dll()
        return self._winhttp

    def _register_active_request(
        self,
        h_req: int,
        cancel_event: threading.Event | None,
    ) -> None:
        winhttp = self._get_winhttp()
        with self._active_lock:
            if cancel_event is not None and cancel_event.is_set():
                winhttp.WinHttpCloseHandle(ctypes.c_void_p(h_req))
                raise UpdateTransportError("Request cancelled before dispatch", code="cancelled")
            self._active_request_handle = h_req

    def _pop_and_close_active_request(self) -> None:
        with self._active_lock:
            handle = self._active_request_handle
            self._active_request_handle = None
        if handle is not None:
            try:
                self._get_winhttp().WinHttpCloseHandle(ctypes.c_void_p(handle))
            except Exception:
                pass

    def abort_active_request(self) -> None:
        """Atomically close the currently active WinHTTP request handle (zero double-close)."""
        self._pop_and_close_active_request()

    def _open_session(self) -> int:
        winhttp = self._get_winhttp()
        ctypes.set_last_error(0)
        h_session = winhttp.WinHttpOpen(
            self._user_agent,
            _WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            None,
            None,
            0,
        )
        if not h_session:
            err = ctypes.get_last_error()
            raise UpdateTransportError(
                f"WinHttpOpen failed (Win32 error {err})",
                code="network",
            )

        session_ptr = ctypes.c_void_p(h_session)
        try:
            winhttp.WinHttpSetTimeouts(
                session_ptr,
                self._resolve_timeout_ms,
                self._connect_timeout_ms,
                self._send_timeout_ms,
                self._receive_timeout_ms,
            )

            # Enforce TLS 1.2 + TLS 1.3; gracefully fall back to TLS 1.2 on older Win10 builds
            # that reject the TLS 1.3 flag with ERROR_INVALID_PARAMETER (87).
            tls_flags = wintypes.DWORD(
                _WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_2 | _WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_3
            )
            ctypes.set_last_error(0)
            ok = winhttp.WinHttpSetOption(
                session_ptr,
                _WINHTTP_OPTION_SECURE_PROTOCOLS,
                ctypes.byref(tls_flags),
                ctypes.sizeof(tls_flags),
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == _ERROR_INVALID_PARAMETER:
                    tls12_only = wintypes.DWORD(_WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_2)
                    ctypes.set_last_error(0)
                    ok12 = winhttp.WinHttpSetOption(
                        session_ptr,
                        _WINHTTP_OPTION_SECURE_PROTOCOLS,
                        ctypes.byref(tls12_only),
                        ctypes.sizeof(tls12_only),
                    )
                    if not ok12:
                        err12 = ctypes.get_last_error()
                        raise UpdateTransportError(
                            f"WinHttpSetOption(TLS1.2) failed (Win32 error {err12})",
                            code="network",
                        )
                else:
                    raise UpdateTransportError(
                        f"WinHttpSetOption(TLS1.2|1.3) failed (Win32 error {err})",
                        code="network",
                    )
            return int(h_session)
        except Exception:
            winhttp.WinHttpCloseHandle(session_ptr)
            raise

    def _query_status_and_headers(
        self,
        h_req: int,
        cancel_event: threading.Event | None,
    ) -> tuple[int, dict[str, str]]:
        winhttp = self._get_winhttp()
        req_ptr = ctypes.c_void_p(h_req)

        status_code = wintypes.DWORD(0)
        status_size = wintypes.DWORD(ctypes.sizeof(status_code))
        ctypes.set_last_error(0)
        ok_status = winhttp.WinHttpQueryHeaders(
            req_ptr,
            _WINHTTP_QUERY_STATUS_CODE | _WINHTTP_QUERY_FLAG_NUMBER,
            None,
            ctypes.byref(status_code),
            ctypes.byref(status_size),
            None,
        )
        if not ok_status:
            raise _classify_winhttp_error(
                ctypes.get_last_error(),
                cancel_event=cancel_event,
                operation="WinHttpQueryHeaders(status)",
            )

        raw_size = wintypes.DWORD(0)
        ctypes.set_last_error(0)
        winhttp.WinHttpQueryHeaders(
            req_ptr,
            _WINHTTP_QUERY_RAW_HEADERS_CRLF,
            None,
            None,
            ctypes.byref(raw_size),
            None,
        )
        err = ctypes.get_last_error()
        headers: dict[str, str] = {}
        if err == _ERROR_INSUFFICIENT_BUFFER and raw_size.value > 0:
            char_count = (raw_size.value // ctypes.sizeof(ctypes.c_wchar)) + 2
            buf = ctypes.create_unicode_buffer(char_count)
            buf_bytes = wintypes.DWORD(ctypes.sizeof(buf))
            ctypes.set_last_error(0)
            ok_raw = winhttp.WinHttpQueryHeaders(
                req_ptr,
                _WINHTTP_QUERY_RAW_HEADERS_CRLF,
                None,
                buf,
                ctypes.byref(buf_bytes),
                None,
            )
            if ok_raw:
                headers = _parse_raw_headers(buf.value)

        return (int(status_code.value), headers)

    def _execute_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = True,
        max_bytes: int = MAX_METADATA_BYTES,
        dest_part_path: Path | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[HttpResponse, tuple[int, str] | None]:
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateTransportError("Request cancelled", code="cancelled")

        current_url = url
        current_headers = dict(headers) if headers else {}
        winhttp = self._get_winhttp()
        h_session = self._open_session()

        try:
            for hop in range(MAX_REDIRECTS + 1):
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateTransportError("Request cancelled", code="cancelled")

                host, port, path_and_query = validate_allowed_https_url(
                    current_url,
                    allowed_hosts=self._allowed_hosts,
                )

                ctypes.set_last_error(0)
                h_connect = winhttp.WinHttpConnect(
                    ctypes.c_void_p(h_session),
                    host,
                    wintypes.WORD(port),
                    0,
                )
                if not h_connect:
                    raise _classify_winhttp_error(
                        ctypes.get_last_error(),
                        cancel_event=cancel_event,
                        operation="WinHttpConnect",
                    )

                try:
                    ctypes.set_last_error(0)
                    h_req = winhttp.WinHttpOpenRequest(
                        ctypes.c_void_p(h_connect),
                        method,
                        path_and_query,
                        None,
                        None,
                        None,
                        _WINHTTP_FLAG_SECURE | _WINHTTP_FLAG_REFRESH,
                    )
                    if not h_req:
                        raise _classify_winhttp_error(
                            ctypes.get_last_error(),
                            cancel_event=cancel_event,
                            operation="WinHttpOpenRequest",
                        )

                    self._register_active_request(int(h_req), cancel_event)
                    try:
                        req_ptr = ctypes.c_void_p(h_req)
                        # Disable automatic redirects so every hop passes validate_allowed_https_url
                        redir_policy = wintypes.DWORD(_WINHTTP_OPTION_REDIRECT_POLICY_NEVER)
                        ctypes.set_last_error(0)
                        if not winhttp.WinHttpSetOption(
                            req_ptr,
                            _WINHTTP_OPTION_REDIRECT_POLICY,
                            ctypes.byref(redir_policy),
                            ctypes.sizeof(redir_policy),
                        ):
                            raise _classify_winhttp_error(
                                ctypes.get_last_error(),
                                cancel_event=cancel_event,
                                operation="WinHttpSetOption(REDIRECT_POLICY)",
                            )

                        for hdr_name, hdr_value in current_headers.items():
                            if any(c in hdr_name or c in hdr_value for c in ("\r", "\n", "\x00")):
                                continue
                            hdr_line = f"{hdr_name}: {hdr_value}\r\n"
                            winhttp.WinHttpAddRequestHeaders(
                                req_ptr,
                                hdr_line,
                                wintypes.DWORD(len(hdr_line)),
                                _WINHTTP_ADDREQ_FLAG_ADD | _WINHTTP_ADDREQ_FLAG_REPLACE,
                            )

                        ctypes.set_last_error(0)
                        if not winhttp.WinHttpSendRequest(req_ptr, None, 0, None, 0, 0, 0):
                            raise _classify_winhttp_error(
                                ctypes.get_last_error(),
                                cancel_event=cancel_event,
                                operation="WinHttpSendRequest",
                            )

                        ctypes.set_last_error(0)
                        if not winhttp.WinHttpReceiveResponse(req_ptr, None):
                            raise _classify_winhttp_error(
                                ctypes.get_last_error(),
                                cancel_event=cancel_event,
                                operation="WinHttpReceiveResponse",
                            )

                        status_code, resp_headers = self._query_status_and_headers(
                            int(h_req),
                            cancel_event,
                        )

                        if follow_redirects and status_code in _REDIRECT_STATUS_CODES:
                            location = resp_headers.get("location", "").strip()
                            if not location:
                                raise UpdateTransportError(
                                    f"Redirect HTTP {status_code} missing Location header",
                                    code="http_status",
                                    status_code=status_code,
                                )
                            if hop >= MAX_REDIRECTS:
                                raise UpdateTransportError(
                                    f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                                    code="redirect_limit",
                                    status_code=status_code,
                                )
                            next_url = urljoin(current_url, location)
                            next_host, _next_port, _next_path = validate_allowed_https_url(
                                next_url,
                                allowed_hosts=self._allowed_hosts,
                            )
                            current_headers = _sanitize_redirect_headers(
                                current_headers,
                                prev_host=host,
                                next_host=next_host,
                                user_agent=self._user_agent,
                            )
                            current_url = next_url
                            continue

                        if method == "HEAD" or status_code == 304:
                            return (
                                HttpResponse(
                                    status_code=status_code,
                                    headers=resp_headers,
                                    body=b"",
                                    final_url=current_url,
                                ),
                                None,
                            )

                        # Enforce Content-Length pre-check when present
                        raw_content_len = resp_headers.get("content-length")
                        if raw_content_len is not None:
                            try:
                                declared_len = int(raw_content_len)
                            except ValueError:
                                declared_len = -1
                            if declared_len > max_bytes:
                                raise UpdateTransportError(
                                    f"Content-Length {declared_len} exceeds limit {max_bytes}",
                                    code="size_exceeded",
                                    status_code=status_code,
                                )

                        if dest_part_path is not None:
                            if status_code != 200:
                                raise UpdateTransportError(
                                    f"Download failed with HTTP {status_code}",
                                    code="http_status",
                                    status_code=status_code,
                                )
                            written, digest = self._stream_to_file(
                                req_ptr,
                                dest_part_path,
                                max_bytes=max_bytes,
                                cancel_event=cancel_event,
                            )
                            return (
                                HttpResponse(
                                    status_code=status_code,
                                    headers=resp_headers,
                                    body=b"",
                                    final_url=current_url,
                                ),
                                (written, digest),
                            )

                        body = self._read_to_bytes(
                            req_ptr,
                            max_bytes=max_bytes,
                            cancel_event=cancel_event,
                        )
                        return (
                            HttpResponse(
                                status_code=status_code,
                                headers=resp_headers,
                                body=body,
                                final_url=current_url,
                            ),
                            None,
                        )
                    finally:
                        self._pop_and_close_active_request()
                finally:
                    winhttp.WinHttpCloseHandle(ctypes.c_void_p(h_connect))

            raise UpdateTransportError(
                f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                code="redirect_limit",
            )
        finally:
            winhttp.WinHttpCloseHandle(ctypes.c_void_p(h_session))

    def _read_to_bytes(
        self,
        req_ptr: ctypes.c_void_p,
        *,
        max_bytes: int,
        cancel_event: threading.Event | None,
    ) -> bytes:
        winhttp = self._get_winhttp()
        chunks: list[bytes] = []
        total = 0
        chunk_buf = ctypes.create_string_buffer(DOWNLOAD_CHUNK_BYTES)

        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise UpdateTransportError("Read cancelled", code="cancelled")

            avail = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            if not winhttp.WinHttpQueryDataAvailable(req_ptr, ctypes.byref(avail)):
                raise _classify_winhttp_error(
                    ctypes.get_last_error(),
                    cancel_event=cancel_event,
                    operation="WinHttpQueryDataAvailable",
                )
            if avail.value == 0:
                break

            to_read = min(int(avail.value), DOWNLOAD_CHUNK_BYTES)
            bytes_read = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            if not winhttp.WinHttpReadData(
                req_ptr,
                chunk_buf,
                wintypes.DWORD(to_read),
                ctypes.byref(bytes_read),
            ):
                raise _classify_winhttp_error(
                    ctypes.get_last_error(),
                    cancel_event=cancel_event,
                    operation="WinHttpReadData",
                )
            if bytes_read.value == 0:
                break

            total += int(bytes_read.value)
            if total > max_bytes:
                raise UpdateTransportError(
                    f"Response body exceeded maximum {max_bytes} bytes",
                    code="size_exceeded",
                )
            chunks.append(chunk_buf.raw[: bytes_read.value])

        return b"".join(chunks)

    def _stream_to_file(
        self,
        req_ptr: ctypes.c_void_p,
        dest_part_path: Path,
        *,
        max_bytes: int,
        cancel_event: threading.Event | None,
    ) -> tuple[int, str]:
        winhttp = self._get_winhttp()
        dest_part_path.parent.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        total = 0
        chunk_buf = ctypes.create_string_buffer(DOWNLOAD_CHUNK_BYTES)

        try:
            with open(dest_part_path, "wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateTransportError("Download cancelled", code="cancelled")

                    avail = wintypes.DWORD(0)
                    ctypes.set_last_error(0)
                    if not winhttp.WinHttpQueryDataAvailable(req_ptr, ctypes.byref(avail)):
                        raise _classify_winhttp_error(
                            ctypes.get_last_error(),
                            cancel_event=cancel_event,
                            operation="WinHttpQueryDataAvailable",
                        )
                    if avail.value == 0:
                        break

                    to_read = min(int(avail.value), DOWNLOAD_CHUNK_BYTES)
                    bytes_read = wintypes.DWORD(0)
                    ctypes.set_last_error(0)
                    if not winhttp.WinHttpReadData(
                        req_ptr,
                        chunk_buf,
                        wintypes.DWORD(to_read),
                        ctypes.byref(bytes_read),
                    ):
                        raise _classify_winhttp_error(
                            ctypes.get_last_error(),
                            cancel_event=cancel_event,
                            operation="WinHttpReadData",
                        )
                    if bytes_read.value == 0:
                        break

                    total += int(bytes_read.value)
                    if total > max_bytes:
                        raise UpdateTransportError(
                            f"Download exceeded maximum {max_bytes} bytes",
                            code="size_exceeded",
                        )

                    data = chunk_buf.raw[: bytes_read.value]
                    fh.write(data)
                    hasher.update(data)

                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            try:
                if dest_part_path.exists():
                    dest_part_path.unlink()
            except OSError:
                pass
            raise

        return (total, hasher.hexdigest())

    def get_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int = MAX_METADATA_BYTES,
        follow_redirects: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> HttpResponse:
        resp, _stream = self._execute_request(
            "GET",
            url,
            headers=headers,
            follow_redirects=follow_redirects,
            max_bytes=max_bytes,
            dest_part_path=None,
            cancel_event=cancel_event,
        )
        return resp

    def head(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> HttpResponse:
        resp, _stream = self._execute_request(
            "HEAD",
            url,
            headers=headers,
            follow_redirects=follow_redirects,
            max_bytes=0,
            dest_part_path=None,
            cancel_event=cancel_event,
        )
        return resp

    def download_to_file(
        self,
        url: str,
        dest_part_path: Path,
        *,
        max_bytes: int = MAX_MSI_DOWNLOAD_BYTES,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str]:
        _resp, stream_result = self._execute_request(
            "GET",
            url,
            headers={"User-Agent": self._user_agent},
            follow_redirects=True,
            max_bytes=max_bytes,
            dest_part_path=dest_part_path,
            cancel_event=cancel_event,
        )
        if stream_result is None:
            raise UpdateTransportError("Download returned no file stream", code="network")
        return stream_result
