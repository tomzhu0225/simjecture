"""Zero-dependency pure-Python CDP client over loopback TCP or WSL2 stdio relay."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import select
import shutil
import socket
import struct
import subprocess
import threading
from collections.abc import Callable
from contextlib import suppress
from typing import Any
from urllib.parse import urlsplit

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_WS_PAYLOAD_BYTES = 32 * 1024 * 1024


class CDPError(RuntimeError):
    """Raised when Chrome DevTools Protocol transport or command execution fails."""


def _validate_loopback_host(host: str | None) -> str:
    clean = (host or "").strip().lower()
    if clean not in _LOOPBACK_HOSTS:
        raise CDPError(f"CDP connections are restricted to loopback hosts, got {host!r}")
    return clean


def _build_ws_frame(opcode: int, payload: bytes) -> bytes:
    """Encode one masked RFC 6455 client frame."""
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mask_key = os.urandom(4)
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


class _StreamTransport:
    """Abstract byte stream backed by a TCP socket or WSL2-to-Windows stdio relay."""

    def recv_exact(self, n: int) -> bytes:
        raise NotImplementedError

    def recv_some(self, max_bytes: int = 16384) -> bytes:
        raise NotImplementedError

    def send_all(self, data: bytes) -> None:
        raise NotImplementedError

    def set_read_timeout(self, seconds: float | None) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class _SocketTransport(_StreamTransport):
    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 15.0,
        *,
        read_timeout: float | None = None,
    ) -> None:
        _validate_loopback_host(host)
        self._sock = socket.create_connection((host, int(port)), timeout=timeout)
        self._sock.settimeout(read_timeout)
        self._lock = threading.Lock()
        self._buf = bytearray()

    def recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("CDP socket closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_some(self, max_bytes: int = 16384) -> bytes:
        if self._buf:
            out = bytes(self._buf[:max_bytes])
            del self._buf[:max_bytes]
            return out
        return self._sock.recv(max_bytes)

    def send_all(self, data: bytes) -> None:
        with self._lock:
            self._sock.sendall(data)

    def set_read_timeout(self, seconds: float | None) -> None:
        self._sock.settimeout(seconds)

    def close(self) -> None:
        with suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        with suppress(OSError):
            self._sock.close()


_PS_TCP_RELAY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$TargetHost = $env:SIMJECTURE_RELAY_HOST
$TargetPort = [int]$env:SIMJECTURE_RELAY_PORT
$client = New-Object System.Net.Sockets.TcpClient
$task = $client.ConnectAsync($TargetHost, $TargetPort)
if (-not $task.Wait(3000) -or -not $client.Connected) {
    try { $client.Close() } catch {}
    exit 1
}
$net = $client.GetStream()
$stdin = [Console]::OpenStandardInput()
$stdout = [Console]::OpenStandardOutput()
try {
    $up = $stdin.CopyToAsync($net, 16384)
    $down = $net.CopyToAsync($stdout, 16384)
    [void][System.Threading.Tasks.Task]::WaitAny($up, $down)
} finally {
    $client.Close()
}
"""


class _WindowsLoopbackRelay(_StreamTransport):
    """Bridge WSL2 NAT -> Windows 127.0.0.1:<port> over powershell.exe stdio."""

    def __init__(self, host: str, port: int, timeout: float = 15.0) -> None:
        clean_host = _validate_loopback_host(host)
        target_host = "127.0.0.1" if clean_host == "localhost" else clean_host
        env = os.environ.copy()
        env["SIMJECTURE_RELAY_HOST"] = target_host
        env["SIMJECTURE_RELAY_PORT"] = str(int(port))
        # WSL only forwards explicitly listed Linux variables to Windows binaries.
        env["WSLENV"] = ":".join(filter(None, (
            env.get("WSLENV"), "SIMJECTURE_RELAY_HOST/w", "SIMJECTURE_RELAY_PORT/w",
        )))
        encoded = base64.b64encode(_PS_TCP_RELAY_SCRIPT.encode("utf-16-le")).decode("ascii")
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            encoded,
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
        if self._proc.stdin is None or self._proc.stdout is None:
            self.close()
            raise CDPError("Failed to open stdio pipes for Windows loopback relay")
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._timeout: float | None = timeout

    def set_read_timeout(self, seconds: float | None) -> None:
        self._timeout = seconds

    def _read(self, size: int) -> bytes:
        assert self._proc.stdout is not None
        if self._timeout is not None:
            ready, _, _ = select.select([self._proc.stdout], [], [], self._timeout)
            if not ready:
                raise CDPError("Windows loopback relay timed out")
        return self._proc.stdout.read1(size)

    def recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._read(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("Windows loopback relay closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_some(self, max_bytes: int = 16384) -> bytes:
        if self._buf:
            out = bytes(self._buf[:max_bytes])
            del self._buf[:max_bytes]
            return out
        return self._read(max_bytes)

    def send_all(self, data: bytes) -> None:
        assert self._proc.stdin is not None
        with self._lock:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

    def close(self) -> None:
        with suppress(OSError):
            if self._proc.stdin:
                self._proc.stdin.close()
        with suppress(OSError):
            self._proc.terminate()
        with suppress(OSError, subprocess.TimeoutExpired):
            self._proc.wait(timeout=2)
        if self._proc.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                self._proc.kill()
                self._proc.wait(timeout=2)
        if self._proc.stdout:
            self._proc.stdout.close()


def open_loopback_transport(
    host: str,
    port: int,
    *,
    use_wsl_relay: bool = False,
    timeout: float = 15.0,
    read_timeout: float | None = None,
) -> _StreamTransport:
    """Connect to loopback host:port, falling back to WSL2->Windows relay when requested."""
    _validate_loopback_host(host)
    if not use_wsl_relay:
        return _SocketTransport(host, port, timeout=timeout, read_timeout=read_timeout)
    try:
        return _SocketTransport(host, port, timeout=min(timeout, 2.0), read_timeout=read_timeout)
    except OSError:
        return _WindowsLoopbackRelay(host, port, timeout=read_timeout or timeout)


def probe_loopback_port(
    port: int,
    *,
    host: str = "127.0.0.1",
    use_wsl_relay: bool = False,
    timeout: float = 1.2,
) -> tuple[bool, bool]:
    """Return (reachable, used_relay) for a loopback TCP port."""
    clean_host = _validate_loopback_host(host)
    if not (1 <= int(port) <= 65535):
        return False, False
    try:
        with socket.create_connection((clean_host, int(port)), timeout=timeout):
            return True, False
    except OSError:
        pass
    if not use_wsl_relay:
        return False, False
    ps = shutil.which("powershell.exe")
    if not ps:
        return False, False
    script = (
        f"$c = New-Object System.Net.Sockets.TcpClient; "
        f"$ar = $c.BeginConnect('127.0.0.1', {int(port)}, $null, $null); "
        f"$ok = $ar.AsyncWaitHandle.WaitOne({max(200, int(timeout * 1000))}, $false); "
        f"if ($ok -and $c.Connected) {{ $c.EndConnect($ar); $c.Close(); exit 0 }} "
        f"$c.Close(); exit 1"
    )
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=max(3.0, timeout + 2.0),
            check=False,
        )
        return res.returncode == 0, res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False, False


def http_get_loopback_json(
    url: str, *, use_wsl_relay: bool = False, timeout: float = 5.0
) -> Any:
    """Fetch JSON from a loopback HTTP endpoint (supports WSL2 NAT fallback)."""
    parsed = urlsplit(url)
    if parsed.scheme != "http":
        raise CDPError(f"Expected http:// loopback URL, got {url!r}")
    host = _validate_loopback_host(parsed.hostname)
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    transport = open_loopback_transport(
        host, port, use_wsl_relay=use_wsl_relay, timeout=timeout, read_timeout=timeout
    )
    try:
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        transport.send_all(req)
        raw = bytearray()
        content_length: int | None = None
        sep = -1
        while len(raw) < 4 * 1024 * 1024:
            piece = transport.recv_some(16384)
            if not piece:
                break
            raw.extend(piece)
            if sep < 0:
                sep = raw.find(b"\r\n\r\n")
                if sep >= 0:
                    hdr_text = raw[:sep].decode("latin-1", errors="replace")
                    for line in hdr_text.splitlines()[1:]:
                        if ":" in line:
                            k, v = line.split(":", 1)
                            if k.strip().lower() == "content-length":
                                with suppress(ValueError):
                                    content_length = int(v.strip())
            if sep >= 0 and content_length is not None and len(raw) - (sep + 4) >= content_length:
                break
    finally:
        transport.close()
    if sep < 0:
        raise CDPError("Malformed HTTP response from CDP endpoint")
    header_block = raw[:sep].decode("latin-1", errors="replace")
    body = bytes(raw[sep + 4 :])
    if content_length is not None:
        body = body[:content_length]
    status_line = header_block.splitlines()[0] if header_block else ""
    if " 200 " not in status_line:
        raise CDPError(f"CDP HTTP endpoint returned {status_line!r}")
    if "transfer-encoding: chunked" in header_block.lower():
        body = _decode_chunked(body)
    return json.loads(body.decode("utf-8", errors="replace"))


def _decode_chunked(data: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while pos < len(data):
        eol = data.find(b"\r\n", pos)
        if eol < 0:
            break
        size_hex = data[pos:eol].split(b";", 1)[0].strip()
        try:
            size = int(size_hex, 16)
        except ValueError:
            break
        pos = eol + 2
        if size == 0:
            break
        out.extend(data[pos : pos + size])
        pos += size + 2
    return bytes(out)


class CDPClient:
    """Thread-safe Chrome DevTools Protocol client over a loopback WebSocket."""

    def __init__(
        self,
        ws_url: str,
        *,
        use_wsl_relay: bool = False,
        timeout: float = 15.0,
    ) -> None:
        parsed = urlsplit(ws_url)
        if parsed.scheme != "ws":
            raise CDPError(f"Expected ws:// loopback URL, got {ws_url!r}")
        host = _validate_loopback_host(parsed.hostname)
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        self._ws_url = ws_url
        self._transport = open_loopback_transport(
            host, port, use_wsl_relay=use_wsl_relay, timeout=timeout, read_timeout=timeout
        )
        try:
            self._handshake(host, port, path)
            # After the upgrade, the idle reader waits indefinitely. Calls have
            # their own response deadlines and may be minutes apart.
            self._transport.set_read_timeout(None)
        except (OSError, EOFError, CDPError):
            self._transport.close()
            raise
        self._closed = False
        self._next_id = 0
        self._lock = threading.Lock()
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._events: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=512)
        self._reader = threading.Thread(
            target=self._read_loop, name="simjecture-cdp-reader", daemon=True
        )
        self._reader.start()

    def _handshake(self, host: str, port: int, path: str) -> None:
        nonce = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(
            hashlib.sha1((nonce + _WS_MAGIC).encode("ascii")).digest()
        ).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {nonce}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._transport.send_all(req)
        header = bytearray()
        while b"\r\n\r\n" not in header:
            header.extend(self._transport.recv_exact(1))
            if len(header) > 16384:
                self._transport.close()
                raise CDPError("CDP WebSocket handshake header too large")
        lines = header.decode("latin-1", errors="replace").split("\r\n")
        if not lines or "101" not in lines[0]:
            self._transport.close()
            raise CDPError(f"CDP WebSocket handshake rejected: {lines[0] if lines else ''}")
        accept = ""
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "sec-websocket-accept":
                    accept = v.strip()
        if accept != expected:
            self._transport.close()
            raise CDPError("CDP WebSocket Sec-WebSocket-Accept mismatch")

    def _read_frame(self) -> tuple[int, bytes]:
        b1, b2 = self._transport.recv_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._transport.recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._transport.recv_exact(8))[0]
        if length > _MAX_WS_PAYLOAD_BYTES:
            raise CDPError(f"CDP WebSocket frame exceeds max size ({length} bytes)")
        mask_key = self._transport.recv_exact(4) if masked else b""
        payload = self._transport.recv_exact(length) if length else b""
        if masked:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        if not fin:
            parts = [payload]
            while True:
                fb1, fb2 = self._transport.recv_exact(2)
                c_fin = bool(fb1 & 0x80)
                c_masked = bool(fb2 & 0x80)
                c_len = fb2 & 0x7F
                if c_len == 126:
                    c_len = struct.unpack("!H", self._transport.recv_exact(2))[0]
                elif c_len == 127:
                    c_len = struct.unpack("!Q", self._transport.recv_exact(8))[0]
                if sum(len(p) for p in parts) + c_len > _MAX_WS_PAYLOAD_BYTES:
                    raise CDPError("Fragmented CDP frame exceeds max size")
                c_mask = self._transport.recv_exact(4) if c_masked else b""
                chunk = self._transport.recv_exact(c_len) if c_len else b""
                if c_masked:
                    chunk = bytes(b ^ c_mask[i & 3] for i, b in enumerate(chunk))
                parts.append(chunk)
                if c_fin:
                    break
            payload = b"".join(parts)
        return opcode, payload


    def _read_loop(self) -> None:
        try:
            while not self._closed:
                opcode, payload = self._read_frame()
                if opcode == 0x8:  # Close
                    break
                if opcode == 0x9:  # Ping -> Pong
                    with suppress(OSError, EOFError):
                        self._transport.send_all(_build_ws_frame(0xA, payload))
                    continue
                if opcode not in (0x1, 0x2):
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                if isinstance(msg_id, int):
                    with self._lock:
                        waiter = self._pending.pop(msg_id, None)
                    if waiter is not None:
                        waiter.put(msg)
                else:
                    with suppress(queue.Full):
                        self._events.put_nowait(msg)
        except (OSError, EOFError, CDPError):
            pass
        finally:
            self._closed = True
            with self._lock:
                waiters = list(self._pending.values())
                self._pending.clear()
            for waiter in waiters:
                waiter.put({"__closed__": True})

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """Send one CDP JSON-RPC request and wait for its matching response."""
        if self._closed:
            raise CDPError("CDP connection is closed")
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = waiter
        body: dict[str, Any] = {"id": req_id, "method": method}
        if params:
            body["params"] = params
        if session_id:
            body["sessionId"] = session_id
        encoded = json.dumps(body, separators=(",", ":")).encode("utf-8")
        try:
            self._transport.send_all(_build_ws_frame(0x1, encoded))
        except (OSError, EOFError) as exc:
            with self._lock:
                self._pending.pop(req_id, None)
            raise CDPError(f"Failed sending CDP command {method}: {exc}") from exc
        try:
            reply = waiter.get(timeout=timeout)
        except queue.Empty as exc:
            with self._lock:
                self._pending.pop(req_id, None)
            raise CDPError(f"CDP command timed out after {timeout:.1f}s: {method}") from exc
        if reply.get("__closed__"):
            raise CDPError(f"CDP connection closed while waiting for {method}")
        if "error" in reply:
            err = reply["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            raise CDPError(f"CDP {method} failed: {detail}")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def drain_events(
        self, predicate: Callable[[dict[str, Any]], bool] | None = None
    ) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        while True:
            try:
                ev = self._events.get_nowait()
            except queue.Empty:
                break
            if predicate is None or predicate(ev):
                matched.append(ev)
        return matched

    @property
    def is_open(self) -> bool:
        return not self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with suppress(OSError, EOFError):
            self._transport.send_all(_build_ws_frame(0x8, b""))
        self._transport.close()
        if self._reader.is_alive() and threading.current_thread() is not self._reader:
            self._reader.join(timeout=1.0)
