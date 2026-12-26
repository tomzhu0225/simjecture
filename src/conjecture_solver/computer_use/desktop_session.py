"""Standardized Tier 2 Desktop Control powered by MIT-licensed ``windows-mcp``.

Uses Microsoft/CursorTouch's official ``windows-mcp`` PyPI package on native
Windows or over WSL2 -> Windows stdio interop (zero custom Win32/PowerShell
scripts). Built-in ``windows-mcp`` features include UI Automation snapshots,
DPI-aware screenshots, real mouse/keyboard input, a glowing blue active-control
screen border + cursor ring + click ripple, and instant user mouse/keyboard
takeover protection.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..fs_atomic import atomic_write_json, atomic_write_text, read_json_safe
from ..path_safety import resolve_contained_path
from .browser_launch import _windows_localappdata_wsl, is_wsl
from .captures import save_screenshot, screenshot_path


def _win_path_to_wsl(win_path: str) -> Path | None:
    cleaned = win_path.strip().strip('"')
    if not cleaned:
        return None
    if shutil.which("wslpath"):
        with suppress(OSError, subprocess.SubprocessError):
            proc = subprocess.run(
                ["wslpath", "-u", cleaned],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            out = proc.stdout.strip()
            if proc.returncode == 0 and out:
                return Path(out)
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", cleaned)
    if match:
        drive, rest = match.group(1).lower(), match.group(2).replace("\\", "/")
        return Path(f"/mnt/{drive}/{rest}")
    return None


def _wsl_path_to_win(path: Path) -> str | None:
    resolved = str(path)
    if shutil.which("wslpath"):
        with suppress(OSError, subprocess.SubprocessError):
            proc = subprocess.run(
                ["wslpath", "-w", resolved],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            out = proc.stdout.strip()
            if proc.returncode == 0 and out:
                return out
    match = re.match(r"^/mnt/([a-z])/(.*)$", resolved)
    if match:
        drive = match.group(1).upper()
        rest = match.group(2).replace("/", "\\")
        return f"{drive}:\\{rest}"
    return None

_UV_VERSION = "0.14.0"
_UV_RELEASES: dict[str, tuple[str, str]] = {
    "x86_64": (
        f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-x86_64-pc-windows-msvc.zip",
        "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f",
    ),
    "aarch64": (
        f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-aarch64-pc-windows-msvc.zip",
        "8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404",
    ),
}
_UV_ALLOWED_MEMBERS = frozenset({"uv.exe", "uvx.exe"})
_WINDOWS_MCP_PYTHON = "3.14"
# Both the attached server and the built-in wrapper expose the same GUI tools.
# New upstream tools must not expand what a desktop approval authorizes.
_WINDOWS_MCP_GUI_TOOLS = (
    "App", "Click", "Clipboard", "ControlStatus", "DisplayInventory", "Move", "MultiEdit",
    "MultiSelect", "Notification", "Screenshot", "Scroll", "Shortcut", "Snapshot", "Type",
    "Wait", "WaitFor",
)
_RPC_TIMEOUT_SECONDS = 60.0
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_CONFIG_TOML_CONTENT = (
    "# Managed by Simjecture for standardized Windows Desktop Control.\n"
    "[control]\n"
    "enabled = true\n"
    'policy = "relaxed"\n'
    "idle_timeout_seconds = 2.0\n"
    "consent_countdown_seconds = 0\n"
)

_INSTALL_LOCK = threading.Lock()
_PREWARM_LOCK = threading.Lock()
_PREWARM_STARTED = False
_LOCAL_APPDATA_CACHE: Path | None = None


class DesktopError(RuntimeError):
    """Raised when desktop control fails or is unavailable."""


def desktop_host_supported() -> tuple[bool, str]:
    """Return ``(supported, host_info)`` for Windows / WSL2 -> Windows desktop control."""
    if sys.platform == "win32":
        return True, "Windows native"
    if sys.platform.startswith("linux") and is_wsl():
        if shutil.which("cmd.exe") or shutil.which("powershell.exe"):
            return True, "WSL2 -> Windows host"
        return False, "WSL2 detected but Windows interop (cmd.exe) is unavailable"
    return (
        False,
        f"Desktop control currently requires Windows or WSL2 (detected {sys.platform})",
    )


def _windows_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        return "aarch64"
    return "x86_64"


def _windows_local_appdata() -> Path | None:
    """Resolve the Windows ``%LOCALAPPDATA%`` directory as a host-accessible Path."""
    global _LOCAL_APPDATA_CACHE
    if _LOCAL_APPDATA_CACHE is not None and _LOCAL_APPDATA_CACHE.exists():
        return _LOCAL_APPDATA_CACHE
    if sys.platform == "win32":
        raw = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(raw)
        _LOCAL_APPDATA_CACHE = path
        return path
    if not (sys.platform.startswith("linux") and is_wsl()):
        return None
    cmd_exe = shutil.which("cmd.exe")
    if cmd_exe:
        with suppress(OSError, subprocess.SubprocessError):
            proc = subprocess.run(
                [cmd_exe, "/d", "/u", "/c", "echo %LOCALAPPDATA%"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                check=False,
            )
            win_dir = proc.stdout.decode("utf-16-le", errors="replace").strip()
            if proc.returncode == 0 and win_dir and "%" not in win_dir:
                wsl_dir = _win_path_to_wsl(win_dir)
                if wsl_dir is not None:
                    _LOCAL_APPDATA_CACHE = wsl_dir
                    return wsl_dir
    # Resolve the signed-in Windows account only. A different user's profile
    # must never supply a helper executable or receive the installation.
    return _windows_localappdata_wsl()


def _simjecture_windows_root() -> Path | None:
    local_app = _windows_local_appdata()
    return (local_app / "Simjecture") if local_app is not None else None


def _ensure_config_file(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    cfg = resolve_contained_path(root, "windows-mcp-config.toml")
    existing = cfg.read_text(encoding="utf-8", errors="replace") if cfg.is_file() else ""
    if existing != _CONFIG_TOML_CONTENT:
        atomic_write_text(cfg, _CONFIG_TOML_CONTENT, mode=0o600)
    return cfg


def _windows_mcp_env() -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = [("ANONYMIZED_TELEMETRY", "false")]
    if sys.platform.startswith("linux") and is_wsl():
        existing = [p for p in os.environ.get("WSLENV", "").split(":") if p]
        if "ANONYMIZED_TELEMETRY" not in existing:
            existing.append("ANONYMIZED_TELEMETRY")
        pairs.append(("WSLENV", ":".join(existing)))
    return tuple(pairs)


def _windows_mcp_args(config_path: Path | None) -> tuple[str, ...]:
    args: list[str] = [
        "serve",
        "--transport",
        "stdio",
        "--language",
        "auto",
        "--tools",
        ",".join(_WINDOWS_MCP_GUI_TOOLS),
    ]
    if config_path is not None:
        win_cfg = _wsl_path_to_win(config_path) if is_wsl() else str(config_path)
        if win_cfg:
            args.extend(["--config", win_cfg])
    return tuple(args)


def detect_windows_mcp(*, prepare: bool = False) -> dict[str, Any]:
    """Detect whether standardized ``windows-mcp`` is installed on the Windows host."""
    supported, host_info = desktop_host_supported()
    if not supported:
        return {
            "supported": False,
            "host_info": host_info,
            "installed": False,
            "executable": None,
            "config_path": None,
            "args": (),
            "env": (),
        }
    root = _simjecture_windows_root()
    exe: Path | None = None
    if root is not None:
        managed = root / "windows-mcp-venv" / "Scripts" / "windows-mcp.exe"
        if managed.is_file():
            exe = managed
    if exe is None:
        for candidate in ("windows-mcp.exe", "windows-mcp"):
            found = shutil.which(candidate)
            if found:
                exe = Path(found)
                break
    cfg_path: Path | None = None
    if exe is not None and root is not None:
        if prepare:
            cfg_path = _ensure_config_file(root)
        elif (root / "windows-mcp-config.toml").is_file():
            cfg_path = root / "windows-mcp-config.toml"
    return {
        "supported": True,
        "host_info": host_info,
        "installed": exe is not None,
        "executable": str(exe) if exe is not None else None,
        "config_path": str(cfg_path) if cfg_path is not None else None,
        "args": _windows_mcp_args(cfg_path) if exe is not None else (),
        "env": _windows_mcp_env() if exe is not None else (),
    }


def _extract_verified_uv_zip(zip_bytes: bytes, expected_sha256: str, bin_dir: Path) -> Path:
    """Verify SHA-256 of Astral uv zip and safely extract ONLY uv.exe / uvx.exe."""
    actual = hashlib.sha256(zip_bytes).hexdigest().lower()
    if not hmac.compare_digest(actual, expected_sha256.lower()):
        raise DesktopError(
            "SHA-256 verification failed for Windows uv binary "
            f"(expected {expected_sha256[:16]}..., got {actual[:16]}...)"
        )
    bin_dir.mkdir(parents=True, exist_ok=True)
    resolved_bin = bin_dir.resolve()
    extracted_uv: Path | None = None
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        tmp.write(zip_bytes)
        tmp_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(tmp_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                raw_name = info.filename.replace("\\", "/")
                if raw_name.startswith("/") or ".." in raw_name.split("/"):
                    raise DesktopError(f"Rejected unsafe archive member path: {info.filename!r}")
                base = Path(raw_name).name
                if base.lower() not in _UV_ALLOWED_MEMBERS:
                    continue
                dest = (resolved_bin / base).resolve()
                if not dest.is_relative_to(resolved_bin):
                    raise DesktopError(f"Rejected archive member outside target dir: {base!r}")
                with zf.open(info) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                with suppress(OSError):
                    dest.chmod(0o755)
                if base.lower() == "uv.exe":
                    extracted_uv = dest
    finally:
        tmp_path.unlink(missing_ok=True)
    if extracted_uv is None or not extracted_uv.is_file():
        raise DesktopError("uv.exe not found inside verified Astral uv archive")
    return extracted_uv


def _ensure_windows_uv(root: Path) -> Path:
    bin_dir = root / "bin"
    local_uv = bin_dir / "uv.exe"
    if local_uv.is_file():
        return local_uv
    on_path = shutil.which("uv.exe")
    if on_path:
        return Path(on_path)
    arch = _windows_arch()
    url, expected_sha = _UV_RELEASES[arch]
    req = urllib.request.Request(url, headers={"User-Agent": "Simjecture/0.9.6rc1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            zip_bytes = resp.read()
    except OSError as exc:
        raise DesktopError(f"Failed to download Windows uv ({arch}): {exc}") from exc
    return _extract_verified_uv_zip(zip_bytes, expected_sha, bin_dir)


def ensure_windows_mcp_installed(state_dir: Path | None = None) -> dict[str, Any]:
    """Ensure MIT ``windows-mcp`` is installed in ``%LOCALAPPDATA%\\Simjecture``."""
    info = detect_windows_mcp(prepare=True)
    if not info["supported"]:
        raise DesktopError(str(info["host_info"]))
    if info["installed"]:
        return info
    root = _simjecture_windows_root()
    if root is None:
        raise DesktopError("Unable to resolve Windows %LOCALAPPDATA% for windows-mcp installation")

    with _INSTALL_LOCK:
        # Cross-process file lock so concurrent CLI / web callers share one install.
        lock_file = None
        if state_dir is not None:
            with suppress(OSError):
                state_dir.mkdir(parents=True, exist_ok=True)
                lock_file = (state_dir / "windows-mcp-install.lock").open("w")
                if sys.platform != "win32":
                    import fcntl

                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            again = detect_windows_mcp(prepare=True)
            if again["installed"]:
                return again
            uv_exe = _ensure_windows_uv(root)
            venv_dir = root / "windows-mcp-venv"
            win_venv = _wsl_path_to_win(venv_dir) if is_wsl() else str(venv_dir)
            if not win_venv:
                raise DesktopError("Unable to translate windows-mcp venv path for Windows host")
            if not (venv_dir / "Scripts" / "python.exe").is_file():
                proc = subprocess.run(
                    [str(uv_exe), "venv", "--python", _WINDOWS_MCP_PYTHON, win_venv],
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or "").strip()[-400:]
                    raise DesktopError(f"Failed to create Windows Python 3.14 venv: {err}")
            win_py = (
                _wsl_path_to_win(venv_dir / "Scripts" / "python.exe")
                if is_wsl()
                else str(venv_dir / "Scripts" / "python.exe")
            )
            proc = subprocess.run(
                [str(uv_exe), "pip", "install", "--python", str(win_py), "windows-mcp"],
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip()[-400:]
                raise DesktopError(f"Failed to install windows-mcp: {err}")
            final = detect_windows_mcp(prepare=True)
            if not final["installed"]:
                raise DesktopError("windows-mcp installed but windows-mcp.exe was not found")
            return final
        finally:
            if lock_file is not None:
                with suppress(OSError):
                    lock_file.close()


def prewarm_windows_mcp(state_dir: Path | None = None) -> None:
    """Kick off a non-blocking background install of ``windows-mcp`` if not yet present."""
    global _PREWARM_STARTED
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    info = detect_windows_mcp()
    if not info["supported"] or info["installed"]:
        return
    with _PREWARM_LOCK:
        if _PREWARM_STARTED:
            return
        _PREWARM_STARTED = True

    def _run() -> None:
        global _PREWARM_STARTED
        try:
            ensure_windows_mcp_installed(state_dir=state_dir)
        except Exception:
            with _PREWARM_LOCK:
                _PREWARM_STARTED = False

    threading.Thread(target=_run, daemon=True, name="simjecture-windows-mcp-install").start()


def windows_mcp_server_spec() -> Any:
    """Return an ``MCPServerSpec`` for ``windows-mcp`` when installed, else ``None``."""
    from ..session_pool.types import MCPServerSpec

    info = detect_windows_mcp(prepare=True)
    if not info.get("installed") or not info.get("executable"):
        return None
    return MCPServerSpec(
        name="windows-mcp",
        command=str(info["executable"]),
        args=tuple(info.get("args") or ()),
        env=tuple(info.get("env") or ()),
    )


def stop_desktop_worker(state_dir: Path | str) -> bool:
    """Clean up any stale legacy desktop worker pidfile (windows-mcp exits with its MCP pipe)."""
    pid_path = Path(state_dir) / "desktop_worker.json"
    if not pid_path.is_file():
        return False
    pid_path.unlink(missing_ok=True)
    return True


def _validate_output_filename(filename: str | None) -> str:
    if not filename:
        return f"desktop-{int(time.time() * 1000)}.png"
    cleaned = filename.strip()
    if (
        "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or not _SAFE_FILENAME_RE.fullmatch(cleaned)
    ):
        raise ValueError(
            "Screenshot filename must be a simple name (letters, digits, '.', '-', '_')"
        )
    if not cleaned.lower().endswith((".png", ".jpg", ".jpeg")):
        cleaned += ".png"
    return cleaned


def _desktop_image(data: str, destination: Path | None) -> tuple[bytes, str]:
    """Keep lossless captures unchanged and encode requested JPEGs as JPEGs."""
    from PIL import Image

    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG")) as image:
            target = image.format
            if destination is not None:
                target = "PNG" if destination.suffix.lower() == ".png" else "JPEG"
            if target == image.format:
                image.verify()
            else:
                converted = io.BytesIO()
                image.convert("RGB").save(converted, format=target)
                raw = converted.getvalue()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise DesktopError("Windows returned an invalid screenshot image.") from error
    return raw, "image/png" if target == "PNG" else "image/jpeg"


def _label_signatures(text: str) -> dict[str, str]:
    """Bind a Windows-MCP label to its window, coordinates and UI description."""
    result = {}
    window = ""
    for line in text.splitlines():
        row = line.lstrip(" \t│├└─")
        if row.startswith('window "'):
            window = row
        match = re.match(r"\[#(\d+)\] \(-?\d+,\s*-?\d+\) ", row)
        if match:
            result[match[1]] = hashlib.sha256(f"{window}\n{row}".encode()).hexdigest()
    return result


class DesktopSession:
    """Thin stdio JSON-RPC 2.0 MCP client wrapping standard ``windows-mcp``."""

    def __init__(
        self,
        state_dir: Path | str,
        *,
        command_override: list[str] | None = None,
        env_override: dict[str, str] | None = None,
        cli_scope: str | None = None,
    ) -> None:
        self._state_dir = Path(state_dir)
        self._label_path: Path | None = None
        if cli_scope is not None:
            key = hashlib.sha256(cli_scope.encode()).hexdigest()[:24]
            self._label_path = resolve_contained_path(self._state_dir, f"desktop-cli-{key}.json")
        self._command_override = list(command_override) if command_override else None
        self._env_override = dict(env_override) if env_override else None
        self._proc: subprocess.Popen[bytes] | None = None
        self._replies: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._req_id = 0
        # A failed initialize closes the child while call_tool still holds this lock.
        self._lock = threading.RLock()
        self._server_info: dict[str, Any] = {}

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is not None:
            self.close()
        if self._command_override is not None:
            cmd = list(self._command_override)
            env = dict(os.environ)
            if self._env_override:
                env.update(self._env_override)
        else:
            info = ensure_windows_mcp_installed(self._state_dir)
            cmd = [str(info["executable"]), *tuple(info.get("args") or ())]
            env = dict(os.environ)
            for k, v in tuple(info.get("env") or ()):
                env[k] = v
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
            )
        except OSError as exc:
            raise DesktopError(f"Failed to start windows-mcp: {exc}") from exc
        self._proc = proc
        self._req_id = 0
        self._replies = queue.Queue()
        threading.Thread(
            target=self._read_replies,
            args=(proc, self._replies),
            daemon=True,
            name="simjecture-desktop-stdio",
        ).start()
        try:
            init_res = self._rpc_unlocked(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "simjecture-desktop", "version": "0.9.6rc1"},
                },
            )
            self._server_info = dict(init_res.get("serverInfo") or {})
            self._notify_unlocked("notifications/initialized", {})
        except Exception:
            self.close()
            raise

    @staticmethod
    def _read_replies(
        proc: subprocess.Popen[bytes], replies: queue.Queue[dict[str, Any] | None]
    ) -> None:
        """Use a pipe reader on both Windows and WSL so a silent server cannot hang a turn."""
        assert proc.stdout is not None
        try:
            with proc.stdout:
                for line in proc.stdout:
                    with suppress(ValueError):
                        msg = json.loads(line)
                        if isinstance(msg, dict) and "id" in msg:
                            replies.put(msg)
        finally:
            replies.put(None)

    def _notify_unlocked(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise DesktopError("windows-mcp process is not running")
        line = (json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n").encode(
            "utf-8"
        )
        self._proc.stdin.write(line)
        self._proc.stdin.flush()

    def _rpc_unlocked(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise DesktopError("windows-mcp process is not running")
        self._req_id += 1
        req_id = self._req_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        try:
            self._proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            self._proc.stdin.flush()
        except OSError as exc:
            raise DesktopError(f"Failed writing to windows-mcp stdio: {exc}") from exc
        deadline = time.monotonic() + _RPC_TIMEOUT_SECONDS
        while True:
            try:
                msg = self._replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                self.close()
                raise DesktopError(f"windows-mcp timed out during {method}") from exc
            if msg is None:
                self.close()
                raise DesktopError(f"windows-mcp exited unexpectedly during {method}")
            if msg.get("id") != req_id:
                continue
            if "error" in msg and msg["error"]:
                err_obj = msg["error"]
                detail = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                raise DesktopError(str(detail or "windows-mcp RPC error"))
            result = msg.get("result")
            return result if isinstance(result, dict) else {"value": result}


    def _restore_cli_label(self, label: int) -> None:
        # Label IDs belong to one windows-mcp process. A new CLI command must
        # populate that process's UI tree and verify the target before using it.
        assert self._label_path is not None
        state = read_json_safe(self._label_path, max_bytes=1_048_576)
        labels = state.get("labels") if isinstance(state, dict) else None
        expected = labels.get(str(label)) if isinstance(labels, dict) else None
        if not expected:
            raise DesktopError("Unknown desktop label. Run desktop snapshot first.")
        fresh = self.call_tool(
            "Snapshot", {"use_vision": False, "use_dom": bool(state.get("use_dom"))}
        )
        if _label_signatures(fresh.get("text", "")).get(str(label)) != expected:
            raise DesktopError("Desktop target changed. Run desktop snapshot again.")

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        output_dir: Path | None = None,
        filename: str | None = None,
        include_base64: bool = False,
    ) -> dict[str, Any]:
        """Invoke a standard ``windows-mcp`` tool over stdio and return structured JSON."""
        clean_name = str(tool_name or "").strip()
        if not clean_name or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", clean_name):
            raise ValueError(f"Invalid windows-mcp tool name: {tool_name!r}")
        if clean_name not in _WINDOWS_MCP_GUI_TOOLS:
            raise ValueError(f"Tool {clean_name!r} is disabled in Simjecture Desktop Control")
        clean_args = {k: v for k, v in (arguments or {}).items() if v is not None}
        if "save_path" in clean_args:
            raise ValueError("Use desktop_screenshot to save images to conversation files")
        with self._lock:
            if self._label_path is not None and "label" in clean_args:
                self._restore_cli_label(clean_args["label"])
            self._ensure_started()
            raw = self._rpc_unlocked("tools/call", {"name": clean_name, "arguments": clean_args})
        texts: list[str] = []
        image_data: str | None = None
        for item in raw.get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                texts.append(item["text"])
            elif item.get("type") == "image" and isinstance(item.get("data"), str):
                image_data = item["data"]
        is_error = bool(raw.get("isError"))
        combined_text = "\n".join(texts).strip()
        if is_error:
            raise DesktopError(combined_text or f"windows-mcp tool {clean_name} failed")
        requires_image = clean_name == "Screenshot" or (
            clean_name == "Snapshot" and clean_args.get("use_vision")
        )
        if not image_data and (
            requires_image or (
                clean_name == "Snapshot" and combined_text.startswith("Error capturing desktop")
            )
        ):
            raise DesktopError(combined_text or "Windows returned no screenshot image.")
        out: dict[str, Any] = {"ok": True, "tool": clean_name}
        if combined_text:
            out["text"] = combined_text
        if raw.get("structuredContent") is not None:
            out["structured"] = raw["structuredContent"]
        if image_data is not None:
            dest = None
            if output_dir is not None:
                dest = screenshot_path(output_dir, _validate_output_filename(filename))
            image, mime_type = _desktop_image(image_data, dest)
            if dest is not None:
                save_screenshot(dest, image)
                out["path"] = str(dest)
                out["bytes"] = len(image)
            out["mime_type"] = mime_type
            if include_base64:
                out["data"] = base64.b64encode(image).decode("ascii")
        return out

    def status(self) -> dict[str, Any]:
        info = detect_windows_mcp()
        running = self._proc is not None and self._proc.poll() is None
        return {
            "provider": "windows-mcp",
            "supported": bool(info.get("supported")),
            "host_info": info.get("host_info"),
            "installed": bool(info.get("installed")),
            "executable": info.get("executable"),
            "running": running,
            "server_info": dict(self._server_info),
        }

    def snapshot(
        self,
        *,
        use_vision: bool = False,
        use_dom: bool = False,
        output_dir: Path | None = None,
        include_base64: bool = False,
    ) -> dict[str, Any]:
        result = self.call_tool(
            "Snapshot",
            {"use_vision": use_vision, "use_dom": use_dom},
            output_dir=output_dir if use_vision else None,
            include_base64=use_vision and (include_base64 or output_dir is None),
        )
        if self._label_path is not None:
            self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write_json(
                self._label_path,
                {"labels": _label_signatures(result.get("text", "")), "use_dom": use_dom},
                mode=0o600,
            )
        return result

    def screenshot(
        self,
        output_dir: Path,
        *,
        filename: str | None = None,
        use_annotation: bool = False,
        include_base64: bool = False,
    ) -> dict[str, Any]:
        _validate_output_filename(filename)
        return self.call_tool(
            "Screenshot",
            {"use_annotation": use_annotation},
            output_dir=output_dir,
            filename=filename,
            include_base64=include_base64,
        )

    def click(
        self,
        *,
        loc: list[int] | None = None,
        label: int | None = None,
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        if loc is None and label is None:
            raise ValueError("Provide either loc=[x, y] or label=<element id>")
        return self.call_tool(
            "Click",
            {"loc": loc, "label": label, "button": button, "clicks": int(clicks)},
        )

    def move(
        self,
        *,
        loc: list[int] | None = None,
        label: int | None = None,
        drag: bool = False,
        from_loc: list[int] | None = None,
    ) -> dict[str, Any]:
        return self.call_tool(
            "Move",
            {"loc": loc, "label": label, "drag": drag, "from_loc": from_loc},
        )

    def scroll(
        self,
        *,
        loc: list[int] | None = None,
        label: int | None = None,
        direction: str = "down",
        wheel_times: int = 3,
    ) -> dict[str, Any]:
        return self.call_tool(
            "Scroll",
            {
                "loc": loc,
                "label": label,
                "type": "vertical",
                "direction": direction,
                "wheel_times": int(wheel_times),
            },
        )

    def type_text(
        self,
        text: str,
        *,
        loc: list[int] | None = None,
        label: int | None = None,
        clear: bool = False,
        press_enter: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(text, str) or len(text) > 4000:
            raise ValueError("text must be a string up to 4000 characters")
        return self.call_tool(
            "Type",
            {
                "text": text,
                "loc": loc,
                "label": label,
                "clear": clear,
                "press_enter": press_enter,
            },
        )

    def hotkey(self, shortcut: str) -> dict[str, Any]:
        cleaned = str(shortcut or "").strip()
        if not cleaned or len(cleaned) > 120:
            raise ValueError("Provide a non-empty keyboard shortcut such as 'win' or 'ctrl+s'")
        return self.call_tool("Shortcut", {"shortcut": cleaned})

    def app(self, *, mode: str = "launch", name: str | None = None) -> dict[str, Any]:
        return self.call_tool("App", {"mode": mode, "name": name})

    def control_status(self, *, release: bool = False) -> dict[str, Any]:
        return self.call_tool("ControlStatus", {"release": release})

    def close(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            if proc.stdin is not None:
                with suppress(OSError):
                    proc.stdin.close()
            with suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=4)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.kill()
                with suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=2)
        return {"closed": True}
