"""Experimental Tier 2 Desktop Control over a zero-install persistent .NET 4.8 worker.

Supports WSL2 -> Windows and native Windows hosts with:
- Per-Monitor-V2 DPI awareness (real physical pixels + normalized [0..1000] coords)
- Semantic Windows UI Automation (UIA) element inspection & invocation
- Bounded DPI-accurate screenshots (CopyFromScreen)
- Win32 SendInput mouse/keyboard with top-left corner kill-switch & window allowlist
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from PIL import Image

from .browser_launch import _windows_localappdata_wsl, is_wsl

_WORKER_PID_FILENAME = "desktop_worker.json"
_MAX_SCREENSHOT_WIDTH = 1600
_NORM_MAX = 1000.0


class DesktopError(RuntimeError):
    """Raised when Tier 2 desktop worker communication or an action fails."""


class DesktopFailsafeError(DesktopError):
    """Raised when the user moves the physical cursor to the top-left kill-switch corner."""


def desktop_host_supported() -> tuple[bool, str]:
    """Return (supported, reason) for Tier 2 Windows desktop control."""
    if sys.platform == "win32":
        ps = shutil.which("powershell.exe") or shutil.which("powershell")
        return (
            (True, "Native Windows (.NET 4.8 + UI Automation)")
            if ps
            else (False, "Windows PowerShell is unavailable")
        )
    if is_wsl():
        ps = shutil.which("powershell.exe")
        return (
            (True, "WSL2 -> Windows host (.NET 4.8 + UI Automation, zero extra installs)")
            if ps
            else (False, "powershell.exe is not reachable from WSL2")
        )
    return (
        False,
        f"Experimental Tier 2 Desktop control currently supports Windows and WSL2 hosts "
        f"(detected {sys.platform}). Tier 1 Browser control works on this platform.",
    )


def _clamp_norm(value: float, name: str) -> float:
    val = float(value)
    if not (0.0 <= val <= _NORM_MAX):
        raise ValueError(f"{name} must be normalized between 0 and 1000, got {val}")
    return val


def _parse_allowed_windows(raw: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in str(raw or "").split(",") if part.strip())


def _window_title_allowed(title: str, allowlist: tuple[str, ...]) -> bool:
    if not allowlist:
        return True
    low = (title or "").lower()
    return any(tok in low for tok in allowlist)


_WIN32_VK: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "meta": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "arrowup": 0x26,
    "down": 0x28,
    "arrowdown": 0x28,
    "left": 0x25,
    "arrowleft": 0x25,
    "right": 0x27,
    "arrowright": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


def parse_hotkey_vks(combo: str) -> list[int]:
    """Parse a human hotkey string like 'Ctrl+Shift+s' into Win32 virtual-key codes."""
    parts = [p.strip() for p in str(combo or "").split("+") if p.strip()]
    if not parts or len(parts) > 5:
        raise ValueError("Specify 1 to 5 keys (e.g. Enter, Alt+Tab, Ctrl+s)")
    vks: list[int] = []
    for token in parts:
        low = token.lower()
        if low in _WIN32_VK:
            vks.append(_WIN32_VK[low])
        elif len(token) == 1 and token.isascii() and token.isalnum():
            vks.append(ord(token.upper()))
        else:
            raise ValueError(f"Unsupported desktop hotkey token: {token!r}")
    return vks


class DesktopSession:
    """Warm persistent Tier 2 Windows desktop worker (UIA + Vision + SendInput)."""

    def __init__(
        self,
        state_dir: Path,
        *,
        failsafe_corner: bool = True,
        allowed_windows: str = "",
        worker_cmd_override: list[str] | None = None,
    ) -> None:
        self._state_dir = Path(state_dir).resolve()
        self._failsafe_corner = bool(failsafe_corner)
        self._allowlist = _parse_allowed_windows(allowed_windows)
        self._worker_cmd_override = worker_cmd_override
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.RLock()
        self._req_id = 0
        self._screen: tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._uia_refs: dict[str, dict[str, Any]] = {}

    def _stage_windows_worker_script(self) -> str:
        script_src = Path(__file__).resolve().with_name("windows_desktop_worker.ps1")
        if sys.platform == "win32":
            return str(script_src)
        local_app = _windows_localappdata_wsl()
        dest_dir = (
            (local_app / "Simjecture" / "runtime")
            if local_app is not None
            else (self._state_dir / "runtime")
        )
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "windows_desktop_worker.ps1"
        src_bytes = script_src.read_bytes()
        if not dest.is_file() or dest.read_bytes() != src_bytes:
            dest.write_bytes(src_bytes)
        wslpath = shutil.which("wslpath")
        if wslpath:
            res = subprocess.run(
                [wslpath, "-w", str(dest)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        return str(dest)

    def _build_worker_cmd(self) -> list[str]:
        if self._worker_cmd_override is not None:
            return list(self._worker_cmd_override)
        supported, reason = desktop_host_supported()
        if not supported:
            raise DesktopError(reason)
        ps = shutil.which("powershell.exe") or shutil.which("powershell")
        if not ps:
            raise DesktopError("powershell.exe is unavailable")
        win_script = self._stage_windows_worker_script()
        return [
            ps,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            win_script,
        ]

    def _ensure_worker(self) -> subprocess.Popen[str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            cmd = self._build_worker_cmd()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
            assert proc.stdout is not None and proc.stdin is not None
            ready_line = proc.stdout.readline()
            if not ready_line:
                err = proc.stderr.read()[:600] if proc.stderr else ""
                proc.terminate()
                raise DesktopError(f"Desktop worker failed to start: {err.strip()}")
            ready = json.loads(ready_line)
            if not isinstance(ready, dict) or not ready.get("ready"):
                proc.terminate()
                raise DesktopError(f"Unexpected desktop worker handshake: {ready_line[:200]}")
            scr = ready.get("screen")
            if isinstance(scr, list) and len(scr) == 4:
                self._screen = (int(scr[0]), int(scr[1]), max(1, int(scr[2])), max(1, int(scr[3])))
            self._proc = proc
            self._write_worker_record(proc.pid, ready.get("pid"))
            return proc


    def _write_worker_record(self, local_pid: int, win_pid: Any) -> None:
        with suppress(OSError):
            self._state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            (self._state_dir / _WORKER_PID_FILENAME).write_text(
                json.dumps(
                    {"pid": local_pid, "win_pid": win_pid, "started_at": time.time()},
                    sort_keys=True,
                ),
                encoding="utf-8",
            )

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_worker()
            assert proc.stdin is not None and proc.stdout is not None
            self._req_id += 1
            payload = {
                "id": self._req_id,
                "method": method,
                "params": {"failsafe": self._failsafe_corner, **(params or {})},
            }
            try:
                proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
                proc.stdin.flush()
                raw = proc.stdout.readline()
            except OSError as exc:
                self.close()
                raise DesktopError(f"Desktop worker pipe failed during {method}: {exc}") from exc
            if not raw:
                self.close()
                raise DesktopError(f"Desktop worker exited unexpectedly during {method}")
            reply = json.loads(raw)
            if not isinstance(reply, dict) or not reply.get("ok"):
                msg = str((reply or {}).get("error") or f"Desktop action {method} failed")
                if "FAILSAFE_TRIGGERED" in msg:
                    raise DesktopFailsafeError(msg)
                raise DesktopError(msg)
            result = reply.get("result")
            if isinstance(result, dict):
                scr = result.get("screen")
                if isinstance(scr, list) and len(scr) == 4:
                    self._screen = (
                        int(scr[0]),
                        int(scr[1]),
                        max(1, int(scr[2])),
                        max(1, int(scr[3])),
                    )
                return result
            return {}

    def _norm_to_px(self, x: float, y: float) -> tuple[int, int]:
        nx = _clamp_norm(x, "x")
        ny = _clamp_norm(y, "y")
        vx, vy, vw, vh = self._screen
        px = int(round(vx + (nx / _NORM_MAX) * vw))
        py = int(round(vy + (ny / _NORM_MAX) * vh))
        return px, py

    def _check_foreground_allowlist(self) -> None:
        if not self._allowlist:
            return
        wins = self._rpc("windows").get("windows") or []
        active = next((w for w in wins if isinstance(w, dict) and w.get("active")), None)
        title = str(active.get("title") or "") if isinstance(active, dict) else ""
        if not _window_title_allowed(title, self._allowlist):
            raise DesktopError(
                f"Active window {title!r} is outside desktop_allowed_windows allowlist. "
                "Focus an allowed window first or update Settings."
            )

    def status(self) -> dict[str, Any]:
        supported, reason = desktop_host_supported()
        info: dict[str, Any] = {
            "supported": supported or self._worker_cmd_override is not None,
            "host_info": reason,
            "running": bool(self._proc is not None and self._proc.poll() is None),
            "failsafe_corner": self._failsafe_corner,
            "allowed_windows": list(self._allowlist),
        }
        if info["running"]:
            ping = self._rpc("ping")
            info["screen"] = {
                "left": self._screen[0],
                "top": self._screen[1],
                "width": self._screen[2],
                "height": self._screen[3],
            }
            info["cursor"] = ping.get("cursor")
        return info

    def windows(self) -> dict[str, Any]:
        res = self._rpc("windows")
        raw = res.get("windows") or []
        items = [w for w in raw if isinstance(w, dict)]
        if self._allowlist:
            for w in items:
                w["allowed"] = _window_title_allowed(str(w.get("title") or ""), self._allowlist)
        return {
            "screen": {
                "left": self._screen[0],
                "top": self._screen[1],
                "width": self._screen[2],
                "height": self._screen[3],
            },
            "windows": items,
        }

    def focus_window(
        self, *, title_substring: str | None = None, hwnd: int | None = None
    ) -> dict[str, Any]:
        wins = self.windows()["windows"]
        chosen = None
        if hwnd is not None:
            chosen = next((w for w in wins if int(w.get("hwnd") or 0) == int(hwnd)), None)
        elif title_substring:
            needle = title_substring.strip().lower()
            chosen = next(
                (w for w in wins if needle in str(w.get("title") or "").lower()), None
            )
        else:
            raise ValueError("Specify title_substring or hwnd to focus a window")
        if chosen is None:
            raise ValueError("No matching visible window found")
        title = str(chosen.get("title") or "")
        if not _window_title_allowed(title, self._allowlist):
            raise DesktopError(f"Window {title!r} is not permitted by desktop_allowed_windows")
        res = self._rpc("focus_window", {"hwnd": int(chosen["hwnd"])})
        return {"ok": bool(res.get("ok")), "window": chosen}


    def ui_tree(
        self,
        *,
        title_substring: str | None = None,
        hwnd: int | None = None,
        max_elements: int = 120,
    ) -> dict[str, Any]:
        """Inspect Windows UI Automation tree and assign semantic refs (u1, u2...)."""
        cap = max(10, min(int(max_elements), 300))
        target_hwnd = int(hwnd) if hwnd is not None else 0
        if title_substring and not target_hwnd:
            wins = self.windows()["windows"]
            needle = title_substring.strip().lower()
            match = next((w for w in wins if needle in str(w.get("title") or "").lower()), None)
            if match is None:
                raise ValueError(f"No window matching {title_substring!r}")
            target_hwnd = int(match["hwnd"])
        res = self._rpc("ui_tree", {"hwnd": target_hwnd, "max_elements": cap})
        raw_elements = res.get("elements") or []
        self._uia_refs.clear()
        elements: list[dict[str, Any]] = []
        lines: list[str] = []
        for idx, item in enumerate(raw_elements, start=1):
            if not isinstance(item, dict):
                continue
            ref = f"u{idx}"
            entry = {
                "ref": ref,
                "control_type": str(item.get("control_type") or ""),
                "name": str(item.get("name") or ""),
                "automation_id": str(item.get("automation_id") or ""),
                "enabled": bool(item.get("enabled", True)),
                "x": float(item.get("x", 0.0)),
                "y": float(item.get("y", 0.0)),
            }
            self._uia_refs[ref] = entry
            elements.append(entry)
            label = f' "{entry["name"]}"' if entry["name"] else ""
            aid = f" id={entry['automation_id']!r}" if entry["automation_id"] else ""
            lines.append(
                f"[{ref}] {entry['control_type']}{label}{aid} @({entry['x']},{entry['y']})"
            )
        return {
            "screen": {
                "width": self._screen[2],
                "height": self._screen[3],
            },
            "coordinate_space": "normalized_0_1000",
            "element_count": len(elements),
            "tree": "\n".join(lines),
            "elements": elements,
        }

    def invoke(self, ref: str, *, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        """Click a Windows UI Automation element returned by desktop_ui_tree (e.g. 'u1')."""
        entry = self._uia_refs.get(str(ref or "").strip())
        if entry is None:
            raise ValueError(f"Unknown UI element ref {ref!r}. Call desktop_ui_tree first.")
        result = self.click(entry["x"], entry["y"], button=button, clicks=clicks)
        return {**result, "ref": entry["ref"], "name": entry["name"]}

    def screenshot(
        self,
        output_dir: Path,
        *,
        filename: str | None = None,
        window_only: bool = False,
        include_base64: bool = False,
    ) -> dict[str, Any]:
        out_root = Path(output_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename).name if filename else f"desktop-{int(time.time() * 1000)}.png"
        if not safe_name.lower().endswith(".png"):
            safe_name += ".png"
        if safe_name.startswith(".") or "/" in safe_name or "\\" in safe_name:
            raise ValueError("Invalid screenshot filename")
        dest = (out_root / safe_name).resolve()
        if not dest.is_relative_to(out_root):
            raise ValueError("Screenshot path escapes output directory")
        params: dict[str, Any] = {}
        if window_only:
            wins = self.windows()["windows"]
            active = next((w for w in wins if w.get("active")), None)
            if active:
                params["rect"] = {
                    "left": active["left"],
                    "top": active["top"],
                    "width": active["width"],
                    "height": active["height"],
                }
        res = self._rpc("screenshot", params)
        raw = base64.b64decode(str(res.get("data") or ""))
        with Image.open(io.BytesIO(raw)) as img:
            orig_w, orig_h = img.size
            if orig_w > _MAX_SCREENSHOT_WIDTH:
                ratio = _MAX_SCREENSHOT_WIDTH / float(orig_w)
                resized = img.resize(
                    (_MAX_SCREENSHOT_WIDTH, max(1, int(round(orig_h * ratio)))),
                    Image.Resampling.LANCZOS,
                )
                buf = io.BytesIO()
                resized.save(buf, format="PNG", optimize=True)
                raw = buf.getvalue()
                out_w, out_h = resized.size
            else:
                out_w, out_h = orig_w, orig_h
        dest.write_bytes(raw)
        payload: dict[str, Any] = {
            "ok": True,
            "path": str(dest),
            "bytes": len(raw),
            "mime_type": "image/png",
            "image_width": out_w,
            "image_height": out_h,
            "physical_screen": {"width": self._screen[2], "height": self._screen[3]},
            "coordinate_space": "normalized_0_1000",
        }
        if include_base64:
            payload["data"] = base64.b64encode(raw).decode("ascii")
        return payload

    def click(
        self, x: float, y: float, *, button: str = "left", clicks: int = 1
    ) -> dict[str, Any]:
        btn = str(button or "left").strip().lower()
        if btn not in {"left", "right", "middle"}:
            raise ValueError("button must be left, right, or middle")
        self._check_foreground_allowlist()
        px, py = self._norm_to_px(x, y)
        res = self._rpc("click", {"px": px, "py": py, "button": btn, "clicks": int(clicks)})
        return {"ok": bool(res.get("ok")), "x": float(x), "y": float(y), "px": px, "py": py}

    def drag(self, x1: float, y1: float, x2: float, y2: float) -> dict[str, Any]:
        self._check_foreground_allowlist()
        px1, py1 = self._norm_to_px(x1, y1)
        px2, py2 = self._norm_to_px(x2, y2)
        res = self._rpc("drag", {"px1": px1, "py1": py1, "px2": px2, "py2": py2})
        return {"ok": bool(res.get("ok"))}

    def scroll(self, x: float, y: float, *, delta: int = -360) -> dict[str, Any]:
        self._check_foreground_allowlist()
        px, py = self._norm_to_px(x, y)
        clamped = max(-2400, min(int(delta), 2400))
        res = self._rpc("scroll", {"px": px, "py": py, "delta": clamped})
        return {"ok": bool(res.get("ok")), "delta": clamped}

    def type_text(self, text: str, *, submit: bool = False) -> dict[str, Any]:
        self._check_foreground_allowlist()
        value = str(text or "")
        if len(value) > 4000:
            raise ValueError("Desktop typing is bounded to 4000 characters per call")
        res = self._rpc("type", {"text": value})
        if submit:
            self.hotkey("Enter")
        return {
            "ok": bool(res.get("ok")),
            "typed_chars": len(value),
            "submitted": bool(submit),
        }

    def hotkey(self, keys: str) -> dict[str, Any]:
        self._check_foreground_allowlist()
        vks = parse_hotkey_vks(keys)
        res = self._rpc("hotkey", {"vks": vks})
        return {"ok": bool(res.get("ok")), "keys": keys}

    def close(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._uia_refs.clear()
        if proc is not None and proc.poll() is None:
            with suppress(OSError):
                if proc.stdin:
                    proc.stdin.write('{"id":0,"method":"shutdown","params":{}}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=2)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.terminate()
                with suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=2)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.kill()
        with suppress(OSError):
            (self._state_dir / _WORKER_PID_FILENAME).unlink(missing_ok=True)
        return {"ok": True}


def stop_desktop_worker(state_dir: Path) -> bool:
    """Terminate any recorded persistent desktop worker for this workspace."""
    path = Path(state_dir).resolve() / _WORKER_PID_FILENAME
    stopped = False
    try:
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = data.get("pid") if isinstance(data, dict) else None
            if isinstance(pid, int) and pid > 1 and pid != os.getpid():
                with suppress(OSError):
                    os.kill(pid, 15)
                    stopped = True
    except (OSError, ValueError):
        pass
    with suppress(OSError):
        path.unlink(missing_ok=True)
    return stopped
