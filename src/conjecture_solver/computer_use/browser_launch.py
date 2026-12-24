"""Cross-platform browser discovery, safe launch, and WSL2 -> Windows bridge."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .cdp_client import CDPError, http_get_loopback_json

_MANAGED_STATE_FILENAME = "managed_browser.json"
_ALLOWED_NAV_SCHEMES = frozenset({"http", "https"})

# Strict allow-list of browser binary locations (no shell execution, no arbitrary binaries).
_WINDOWS_CHROME_CANDIDATES = (
    "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
    "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe",
)
_WINDOWS_EDGE_CANDIDATES = (
    "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe",
)
_MACOS_CANDIDATES = (
    ("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ("edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    ("chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
)
_LINUX_BINARIES = (
    ("chrome", "google-chrome"),
    ("chrome", "google-chrome-stable"),
    ("edge", "microsoft-edge"),
    ("edge", "microsoft-edge-stable"),
    ("chromium", "chromium"),
    ("chromium", "chromium-browser"),
)


def is_wsl() -> bool:
    if sys.platform != "linux":
        return False
    try:
        version = Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
    return "microsoft" in version or "wsl" in version


def validate_navigation_url(raw: str) -> str:
    """Only allow http://, https://, or about:blank for agent browser navigation."""
    url = str(raw or "").strip()
    if not url:
        raise ValueError("URL must not be empty")
    if len(url) > 4096:
        raise ValueError("URL is too long")
    if url == "about:blank":
        return url
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in _ALLOWED_NAV_SCHEMES or not parsed.netloc:
        raise ValueError(
            "Only http:// and https:// URLs are allowed (file://, javascript:, chrome:// blocked)"
        )
    return url


def _windows_localappdata_wsl() -> Path | None:
    """Resolve Windows %LOCALAPPDATA% as a WSL path without invoking a shell."""
    ps = shutil.which("powershell.exe")
    wslpath = shutil.which("wslpath")
    if ps and wslpath:
        with suppress(OSError, subprocess.SubprocessError):
            res = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", "Write-Output $env:LOCALAPPDATA"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            win_path = res.stdout.strip().splitlines()[-1].strip() if res.stdout.strip() else ""
            if win_path:
                conv = subprocess.run(
                    [wslpath, "-u", win_path],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if conv.returncode == 0 and conv.stdout.strip():
                    return Path(conv.stdout.strip())
    return None


def detect_browsers() -> list[dict[str, Any]]:
    """Detect installed Chromium-based browsers (WSL2 -> Windows, native Win/macOS/Linux)."""
    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _add(kind: str, path: str, *, via_wsl: bool = False, label: str = "") -> None:
        if path in seen_paths:
            return
        seen_paths.add(path)
        found.append(
            {
                "id": kind,
                "name": label or kind.title(),
                "path": path,
                "via_wsl": via_wsl,
            }
        )

    if is_wsl():
        win_chrome = list(_WINDOWS_CHROME_CANDIDATES)
        win_edge = list(_WINDOWS_EDGE_CANDIDATES)
        for p in win_chrome:
            if Path(p).is_file():
                _add("chrome", p, via_wsl=True, label="Google Chrome (Windows)")
        for p in win_edge:
            if Path(p).is_file():
                _add("edge", p, via_wsl=True, label="Microsoft Edge (Windows)")
        if not found:
            local_app = _windows_localappdata_wsl()
            if local_app is not None:
                for kind, label, rel in (
                    ("chrome", "Google Chrome (Windows)", "Google/Chrome/Application/chrome.exe"),
                    ("edge", "Microsoft Edge (Windows)", "Microsoft/Edge/Application/msedge.exe"),
                ):
                    cand = local_app / rel
                    if cand.is_file():
                        _add(kind, str(cand), via_wsl=True, label=label)
    elif sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or "")
        pf = Path(os.environ.get("PROGRAMFILES") or r"C:\Program Files")
        pf86 = Path(os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)")
        for kind, label, candidates in (
            (
                "chrome",
                "Google Chrome",
                (
                    pf / "Google/Chrome/Application/chrome.exe",
                    pf86 / "Google/Chrome/Application/chrome.exe",
                    local_app / "Google/Chrome/Application/chrome.exe",
                ),
            ),
            (
                "edge",
                "Microsoft Edge",
                (
                    pf86 / "Microsoft/Edge/Application/msedge.exe",
                    pf / "Microsoft/Edge/Application/msedge.exe",
                    local_app / "Microsoft/Edge/Application/msedge.exe",
                ),
            ),
        ):
            for c in candidates:
                if c.is_file():
                    _add(kind, str(c), via_wsl=False, label=label)
    elif sys.platform == "darwin":
        for kind, p in _MACOS_CANDIDATES:
            if Path(p).is_file():
                _add(kind, p, via_wsl=False, label=kind.title())

    # Always also check native Linux binaries as fallback (or primary on pure Linux).
    if sys.platform == "linux":
        for kind, binary in _LINUX_BINARIES:
            resolved = shutil.which(binary)
            if resolved:
                _add(kind, resolved, via_wsl=False, label=f"{kind.title()} (Linux)")

    return found


def select_browser(
    preferred: str = "auto", detected: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    browsers = detected if detected is not None else detect_browsers()
    if not browsers:
        return None
    pref = (preferred or "auto").strip().lower()
    if pref != "auto":
        # Prefer host Windows browser on WSL when matching kind.
        matches = [b for b in browsers if b["id"] == pref]
        if matches:
            return matches[0]
    # In auto mode on WSL, prefer Windows browsers first (Chrome or Edge).
    wsl_browsers = [b for b in browsers if b.get("via_wsl")]
    if wsl_browsers:
        return wsl_browsers[0]
    return browsers[0]


def _profile_dir_for(state_dir: Path, *, via_wsl: bool) -> tuple[str, Path]:
    """Return (cli_user_data_dir_arg, host_path) for Simjecture's isolated profile."""
    if via_wsl:
        local_app = _windows_localappdata_wsl()
        if local_app is not None:
            slug = hashlib.sha256(str(state_dir.resolve()).encode("utf-8")).hexdigest()[:12]
            host_dir = local_app / "Simjecture" / "profiles" / f"profile-{slug}"
        else:
            host_dir = state_dir / "browser-profile"
        host_dir.mkdir(parents=True, exist_ok=True)
        wslpath = shutil.which("wslpath")
        if wslpath:
            res = subprocess.run(
                [wslpath, "-w", str(host_dir)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip(), host_dir
        return str(host_dir), host_dir
    host_dir = state_dir / "browser-profile"
    host_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return str(host_dir), host_dir


def _read_managed_state(state_dir: Path) -> dict[str, Any]:
    path = state_dir / _MANAGED_STATE_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_managed_state(state_dir: Path, payload: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state_dir / _MANAGED_STATE_FILENAME
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _probe_cdp_endpoint(http_base: str, *, use_wsl_relay: bool) -> dict[str, Any] | None:
    try:
        info = http_get_loopback_json(
            f"{http_base.rstrip('/')}/json/version",
            use_wsl_relay=use_wsl_relay,
            timeout=2.5,
        )
        return info if isinstance(info, dict) and info.get("webSocketDebuggerUrl") else None
    except (OSError, CDPError, ValueError):
        return None


def browser_runtime_status(
    state_dir: Path,
    *,
    preferred_browser: str = "auto",
    cdp_url: str = "",
) -> dict[str, Any]:
    """Non-mutating status check of detected browsers and any active managed session."""
    browsers = detect_browsers()
    selected = select_browser(preferred_browser, browsers)
    managed = _read_managed_state(state_dir)
    active_info: dict[str, Any] | None = None
    via_wsl = bool(managed.get("via_wsl")) if managed else is_wsl()
    if cdp_url:
        http_base = cdp_url.replace("ws://", "http://", 1)
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=is_wsl())
        if info:
            active_info = {
                "mode": "attached",
                "cdp_url": http_base,
                "browser": info.get("Browser", ""),
                "via_wsl": is_wsl(),
            }
    elif managed.get("port"):
        http_base = f"http://127.0.0.1:{int(managed['port'])}"
        use_relay = bool(managed.get("use_wsl_relay"))
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=use_relay)
        if info:
            active_info = {
                "mode": "managed",
                "cdp_url": http_base,
                "browser": info.get("Browser") or managed.get("browser", ""),
                "pid": managed.get("pid"),
                "port": int(managed["port"]),
                "via_wsl": via_wsl,
                "profile_dir": managed.get("profile_dir", ""),
            }
    return {
        "platform": "wsl" if is_wsl() else sys.platform,
        "detected_browsers": browsers,
        "selected_browser": selected,
        "active": active_info,
        "ready": bool(active_info or selected or cdp_url),
    }


def ensure_browser_cdp(
    state_dir: Path,
    *,
    preferred_browser: str = "auto",
    cdp_url: str = "",
    headless: bool = False,
    startup_timeout: float = 15.0,
) -> dict[str, Any]:
    """Return a live CDP endpoint dict, launching a managed browser window if needed."""
    if cdp_url:
        if cdp_url.startswith("ws://"):
            return {
                "mode": "attached",
                "cdp_url": cdp_url,
                "ws_url": cdp_url,
                "via_wsl": is_wsl(),
            }
        info = _probe_cdp_endpoint(cdp_url, use_wsl_relay=is_wsl())
        if not info:
            raise CDPError(
                f"Configured CDP endpoint {cdp_url} is unreachable. "
                "Start Chrome/Edge with remote debugging or clear cdp_url to auto-launch."
            )
        return {
            "mode": "attached",
            "cdp_url": cdp_url.rstrip("/"),
            "ws_url": str(info["webSocketDebuggerUrl"]),
            "browser": str(info.get("Browser") or ""),
            "via_wsl": is_wsl(),
        }

    managed = _read_managed_state(state_dir)
    if managed.get("port"):
        http_base = f"http://127.0.0.1:{int(managed['port'])}"
        via_wsl = bool(managed.get("via_wsl"))
        use_relay = bool(managed.get("use_wsl_relay"))
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=use_relay)
        if info:
            return {
                "mode": "managed",
                "cdp_url": http_base,
                "ws_url": str(info["webSocketDebuggerUrl"]),
                "browser": str(info.get("Browser") or managed.get("browser") or ""),
                "pid": managed.get("pid"),
                "port": int(managed["port"]),
                "via_wsl": via_wsl,
                "use_wsl_relay": use_relay,
                "profile_dir": str(managed.get("profile_dir") or ""),
            }

    selected = select_browser(preferred_browser)
    if selected is None:
        raise CDPError(
            "No Chromium-based browser (Edge, Chrome, or Chromium) was detected. "
            "Install Chrome/Edge or configure a loopback CDP URL in Settings."
        )
    via_wsl = bool(selected.get("via_wsl"))
    profile_arg, host_profile_dir = _profile_dir_for(state_dir, via_wsl=via_wsl)
    dap_path = host_profile_dir / "DevToolsActivePort"
    with suppress(OSError):
        dap_path.unlink(missing_ok=True)
    # Strict safe Chromium flags only (never disable web security or cert checks).
    # Port 0 lets the host OS assign a guaranteed-free port without WSL2 mirrored-bind races.
    cmd = [
        str(selected["path"]),
        "--remote-debugging-port=0",
        f"--user-data-dir={profile_arg}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if headless:
        cmd.append("--headless=new")
    cmd.append("about:blank")

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    started_mono = time.monotonic()
    deadline = started_mono + max(3.0, startup_timeout)
    last_relay_probe = 0.0
    port: int | None = None
    info = None
    used_relay = False
    while time.monotonic() < deadline:
        if port is None and dap_path.is_file():
            with suppress(OSError, ValueError):
                lines = dap_path.read_text(encoding="utf-8", errors="ignore").splitlines()
                if lines and lines[0].strip().isdigit():
                    port = int(lines[0].strip())
        if port is not None:
            http_base = f"http://127.0.0.1:{port}"
            info = _probe_cdp_endpoint(http_base, use_wsl_relay=False)
            if info is not None:
                break
            now = time.monotonic()
            if via_wsl and (now - started_mono) >= 1.5 and (now - last_relay_probe) >= 1.5:
                last_relay_probe = now
                info = _probe_cdp_endpoint(http_base, use_wsl_relay=True)
                if info is not None:
                    used_relay = True
                    break
        time.sleep(0.15)
    if info is None or port is None:
        with suppress(OSError):
            proc.terminate()
        raise CDPError(
            f"Launched {selected['name']} but CDP did not respond within {startup_timeout:.0f}s."
        )
    http_base = f"http://127.0.0.1:{port}"
    state = {
        "mode": "managed",
        "browser": str(info.get("Browser") or selected["name"]),
        "browser_id": str(selected["id"]),
        "path": str(selected["path"]),
        "pid": proc.pid,
        "port": port,
        "via_wsl": via_wsl,
        "use_wsl_relay": used_relay,
        "profile_dir": profile_arg,
        "started_at": time.time(),
    }
    _write_managed_state(state_dir, state)
    return {
        **state,
        "cdp_url": http_base,
        "ws_url": str(info["webSocketDebuggerUrl"]),
    }


def stop_managed_browser(state_dir: Path) -> bool:
    """Gracefully close only a Simjecture-managed browser instance (never external ones)."""
    managed = _read_managed_state(state_dir)
    if not managed or managed.get("mode") != "managed":
        return False
    closed = False
    port = managed.get("port")
    via_wsl = bool(managed.get("via_wsl"))
    use_relay = bool(managed.get("use_wsl_relay"))
    if port:
        http_base = f"http://127.0.0.1:{int(port)}"
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=use_relay)
        if info and info.get("webSocketDebuggerUrl"):
            from .cdp_client import CDPClient

            with suppress(Exception):
                client = CDPClient(str(info["webSocketDebuggerUrl"]), use_wsl_relay=use_relay)
                try:
                    client.call("Browser.close", timeout=5.0)
                    closed = True
                finally:
                    client.close()
    pid = managed.get("pid")
    if not closed and isinstance(pid, int) and pid > 1 and not via_wsl:
        with suppress(OSError):
            os.kill(pid, 15)
            closed = True
    with suppress(OSError):
        (state_dir / _MANAGED_STATE_FILENAME).unlink(missing_ok=True)
    return closed
