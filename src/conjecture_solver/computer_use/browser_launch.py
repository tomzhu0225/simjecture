"""Cross-platform browser discovery, safe launch, and WSL2 -> Windows bridge."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from ..fs_atomic import atomic_write_json, read_json_safe
from .cdp_client import CDPError, http_get_loopback_json, probe_loopback_port

_MANAGED_STATE_FILENAME = "managed_browser.json"
_CLIENT_BROWSER_FILENAME = "client_browser.json"
PLAYWRIGHT_EXTENSION_ID = "mmlmfjhmonkocbjadbfplnigmagldckm"
PLAYWRIGHT_EXTENSION_INSTALL_URL = (
    f"https://chromewebstore.google.com/detail/playwright-extension/{PLAYWRIGHT_EXTENSION_ID}"
)
_ALLOWED_NAV_SCHEMES = frozenset({"http", "https"})
_DEFAULT_BROWSER_CACHE: tuple[float, str | None] | None = None
_DEFAULT_BROWSER_TTL_SECONDS = 300.0
_LOCALAPPDATA_CACHE: tuple[float, Path | None] | None = None

# Strict allow-list of browser binary locations (no shell execution, no arbitrary binaries).
_WINDOWS_CHROME_CANDIDATES = (
    "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
    "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe",
)
_WINDOWS_EDGE_CANDIDATES = (
    "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe",
)
_WINDOWS_EDGE_BETA_CANDIDATES = (
    "/mnt/c/Program Files (x86)/Microsoft/Edge Beta/Application/msedge.exe",
    "/mnt/c/Program Files/Microsoft/Edge Beta/Application/msedge.exe",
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
    """Resolve Windows %LOCALAPPDATA% as a WSL path without invoking a shell (cached)."""
    global _LOCALAPPDATA_CACHE
    now = time.monotonic()
    if _LOCALAPPDATA_CACHE is not None and (now - _LOCALAPPDATA_CACHE[0]) < 300.0:
        return _LOCALAPPDATA_CACHE[1]
    ps = shutil.which("powershell.exe")
    wslpath = shutil.which("wslpath")
    result: Path | None = None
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
                    result = Path(conv.stdout.strip())
    _LOCALAPPDATA_CACHE = (now, result)
    return result


def parse_browser_from_user_agent(user_agent: str | None) -> str | None:
    """Identify Chromium browser family from an HTTP User-Agent string."""
    ua = str(user_agent or "").lower()
    if not ua:
        return None
    if "edg/" in ua or "edga/" in ua or "edgios/" in ua or "edge/" in ua:
        return "edge"
    if "chromium/" in ua:
        return "chromium"
    if "chrome/" in ua and "opr/" not in ua and "opera" not in ua:
        return "chrome"
    return None


def record_client_browser(
    state_dir: Path, user_agent: str | None, host_header: str | None = None
) -> dict[str, Any] | None:
    """Record which browser the user opened Simjecture in (so Computer Use matches it)."""
    kind = parse_browser_from_user_agent(user_agent)
    if not kind:
        return None
    host = str(host_header or "").strip()
    origin = f"http://{host}" if host and "://" not in host and "/" not in host else ""
    existing = load_client_browser(state_dir)
    if existing and existing.get("browser") == kind and existing.get("origin") == origin:
        return existing
    payload = {"browser": kind, "origin": origin, "updated_at": time.time()}
    with suppress(OSError):
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write_json(state_dir / _CLIENT_BROWSER_FILENAME, payload, mode=0o600)
    return payload


def load_client_browser(state_dir: Path | None) -> dict[str, Any]:
    if state_dir is None:
        return {}
    path = state_dir / _CLIENT_BROWSER_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def detect_default_browser() -> str | None:
    """Detect the OS default Chromium browser (Edge/Chrome/Chromium), cached for 5 min."""
    global _DEFAULT_BROWSER_CACHE
    now = time.monotonic()
    if (
        _DEFAULT_BROWSER_CACHE is not None
        and (now - _DEFAULT_BROWSER_CACHE[0]) < _DEFAULT_BROWSER_TTL_SECONDS
    ):
        return _DEFAULT_BROWSER_CACHE[1]
    detected: str | None = None
    if is_wsl() or sys.platform == "win32":
        ps = shutil.which("powershell.exe")
        if ps:
            with suppress(OSError, subprocess.SubprocessError):
                res = subprocess.run(
                    [
                        ps,
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "(Get-ItemProperty "
                        "'HKCU:\\Software\\Microsoft\\Windows\\Shell\\Associations\\"
                        "UrlAssociations\\https\\UserChoice' -EA SilentlyContinue).ProgId",
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                prog = (res.stdout or "").strip().lower()
                if "edge" in prog:
                    detected = "edge"
                elif "chrome" in prog:
                    detected = "chrome"
                elif "chromium" in prog:
                    detected = "chromium"
    elif sys.platform == "linux":
        xdg = shutil.which("xdg-settings")
        if xdg:
            with suppress(OSError, subprocess.SubprocessError):
                res = subprocess.run(
                    [xdg, "get", "default-web-browser"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                desktop = (res.stdout or "").strip().lower()
                if "edge" in desktop:
                    detected = "edge"
                elif "chrome" in desktop:
                    detected = "chrome"
                elif "chromium" in desktop:
                    detected = "chromium"
    _DEFAULT_BROWSER_CACHE = (now, detected)
    return detected


def detect_browsers() -> list[dict[str, Any]]:
    """Detect installed Chromium-based browsers (WSL2 -> Windows, native Win/macOS/Linux)."""
    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _add(
        kind: str, path: str, *, via_wsl: bool = False, label: str = "", channel: str = ""
    ) -> None:
        if path in seen_paths:
            return
        seen_paths.add(path)
        found.append(
            {
                "id": kind,
                "name": label or kind.title(),
                "path": path,
                "via_wsl": via_wsl,
                **({"channel": channel} if channel else {}),
            }
        )

    if is_wsl():
        local_app = _windows_localappdata_wsl()
        for kind, label, channel, system, relative in (
            (
                "chrome",
                "Google Chrome",
                "chrome",
                _WINDOWS_CHROME_CANDIDATES,
                "Google/Chrome/Application/chrome.exe",
            ),
            (
                "edge",
                "Microsoft Edge",
                "msedge",
                _WINDOWS_EDGE_CANDIDATES,
                "Microsoft/Edge/Application/msedge.exe",
            ),
            (
                "edge",
                "Microsoft Edge Beta",
                "msedge-beta",
                _WINDOWS_EDGE_BETA_CANDIDATES,
                "Microsoft/Edge Beta/Application/msedge.exe",
            ),
        ):
            paths = [Path(p) for p in system]
            if local_app is not None:
                paths.append(local_app / relative)
            for path in paths:
                if path.is_file():
                    _add(kind, str(path), via_wsl=True, label=f"{label} (Windows)", channel=channel)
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


def _browser_priority_order(
    preferred: str = "auto", state_dir: Path | None = None
) -> list[str]:
    """Return ordered browser family preference: explicit > active Simjecture UI > OS default."""
    order: list[str] = []
    pref = (preferred or "auto").strip().lower()
    if pref and pref != "auto":
        order.append(pref)
    client = str(load_client_browser(state_dir).get("browser") or "").strip().lower()
    if client and client not in order:
        order.append(client)
    default = detect_default_browser()
    if default and default not in order:
        order.append(default)
    for fallback in ("edge", "chrome", "chromium"):
        if fallback not in order:
            order.append(fallback)
    return order


def select_browser(
    preferred: str = "auto",
    detected: list[dict[str, Any]] | None = None,
    *,
    state_dir: Path | None = None,
) -> dict[str, Any] | None:
    browsers = detected if detected is not None else detect_browsers()
    if not browsers:
        return None
    for kind in _browser_priority_order(preferred, state_dir):
        matches = [b for b in browsers if b["id"] == kind]
        if matches:
            wsl_matches = [b for b in matches if b.get("via_wsl")]
            return wsl_matches[0] if wsl_matches else matches[0]
    wsl_browsers = [b for b in browsers if b.get("via_wsl")]
    return wsl_browsers[0] if wsl_browsers else browsers[0]


def _parse_devtools_active_port(path: Path) -> tuple[int, str] | None:
    """Parse Chromium's DevToolsActivePort file -> (port, ws_path) if valid."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_text(encoding="utf-8", errors="ignore")
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
    except OSError:
        return None
    if len(lines) < 2 or not lines[0].isdigit():
        return None
    port = int(lines[0])
    ws_path = lines[1]
    if not (1 <= port <= 65535) or not ws_path.startswith("/devtools/browser/"):
        return None
    return port, ws_path


def _user_data_dirs_for_browsers(
    preferred: str = "auto", state_dir: Path | None = None
) -> list[tuple[str, str, Path, bool]]:
    """Return candidate (browser_id, label, user_data_dir, via_wsl) in priority order."""
    order = _browser_priority_order(preferred, state_dir)
    out: list[tuple[str, str, Path, bool]] = []
    if is_wsl():
        local_app = _windows_localappdata_wsl()
        if local_app is not None:
            win_map = {
                "edge": (
                    ("Microsoft Edge (Windows)", local_app / "Microsoft/Edge/User Data"),
                    ("Microsoft Edge Beta (Windows)", local_app / "Microsoft/Edge Beta/User Data"),
                ),
                "chrome": (("Google Chrome (Windows)", local_app / "Google/Chrome/User Data"),),
                "chromium": (("Chromium (Windows)", local_app / "Chromium/User Data"),),
            }
            for kind in order:
                for label, p in win_map.get(kind, ()):
                    out.append((kind, label, p, True))
    elif sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or "")
        win_map = {
            "edge": (("Microsoft Edge", local_app / "Microsoft/Edge/User Data"),),
            "chrome": (("Google Chrome", local_app / "Google/Chrome/User Data"),),
            "chromium": (("Chromium", local_app / "Chromium/User Data"),),
        }
        for kind in order:
            for label, p in win_map.get(kind, ()):
                out.append((kind, label, p, False))
    elif sys.platform == "darwin":
        app_sup = Path.home() / "Library/Application Support"
        mac_map = {
            "edge": (("Microsoft Edge", app_sup / "Microsoft Edge"),),
            "chrome": (("Google Chrome", app_sup / "Google/Chrome"),),
            "chromium": (("Chromium", app_sup / "Chromium"),),
        }
        for kind in order:
            for label, p in mac_map.get(kind, ()):
                out.append((kind, label, p, False))
    if sys.platform == "linux":
        cfg = Path.home() / ".config"
        lin_map = {
            "edge": (("Microsoft Edge (Linux)", cfg / "microsoft-edge"),),
            "chrome": (("Google Chrome (Linux)", cfg / "google-chrome"),),
            "chromium": (("Chromium (Linux)", cfg / "chromium"),),
        }
        for kind in order:
            for label, p in lin_map.get(kind, ()):
                out.append((kind, label, p, False))
    return out


def _profile_extension_state(profile_dir: Path) -> str | None:
    if profile_dir.is_symlink() or not profile_dir.is_dir():
        return None
    installed = (profile_dir / "Extensions" / PLAYWRIGHT_EXTENSION_ID).is_dir()
    for fname in ("Preferences", "Secure Preferences"):
        data = read_json_safe(profile_dir / fname, default={}, max_bytes=32 * 1024**2)
        with suppress(AttributeError):
            rec = ((data.get("extensions") or {}).get("settings") or {}).get(
                PLAYWRIGHT_EXTENSION_ID
            )
            if isinstance(rec, dict) and rec:
                installed = True
                if rec.get("state") in (0, "0") or rec.get("disable_reasons"):
                    return "disabled"
    return "enabled" if installed else None


def _profile_names(user_data_dir: Path) -> list[str]:
    names = ["Default"]
    with suppress(OSError):
        names.extend(
            sorted(p.name for p in user_data_dir.iterdir() if p.name.startswith("Profile "))
        )
    state = read_json_safe(user_data_dir / "Local State", default={}, max_bytes=8 * 1024**2)
    profile = state.get("profile") if isinstance(state, dict) else None
    recent = profile.get("last_used") if isinstance(profile, dict) else None
    # Use preferences to order discovered directories, never as a path.
    if recent in names:
        names.remove(recent)
        names.insert(0, recent)
    return names


def _resolve_playwright_mcp_command() -> tuple[str, tuple[str, ...]] | None:
    """Resolve fastest command to start @playwright/mcp (cached node cli.js -> ~0.2s vs npx ~7s)."""
    direct = shutil.which("playwright-mcp")
    if direct:
        return direct, ()
    node_bin = shutil.which("node")
    if node_bin:
        npx_cache = Path.home() / ".npm" / "_npx"
        if npx_cache.is_dir():
            candidates: list[tuple[float, Path]] = []
            with suppress(OSError):
                for cli_js in npx_cache.glob("*/node_modules/@playwright/mcp/cli.js"):
                    if cli_js.is_file() and not cli_js.is_symlink():
                        candidates.append((cli_js.stat().st_mtime, cli_js))
            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                return node_bin, (str(candidates[0][1]),)
    npx_path = shutil.which("npx")
    if npx_path:
        return npx_path, ("-y", "@playwright/mcp@latest")
    return None


def detect_playwright_extension(
    state_dir: Path | None = None,
    *,
    preferred_browser: str = "auto",
    detected_browsers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect Microsoft's official Playwright Extension in the user's real Edge/Chrome profile."""
    resolved_cmd = _resolve_playwright_mcp_command()
    npx_path = shutil.which("npx")
    browsers = detected_browsers if detected_browsers is not None else detect_browsers()
    channel_map = {"edge": "msedge", "chrome": "chrome", "chromium": "chromium"}
    unavailable: dict[str, Any] | None = None
    for kind, label, user_data_dir, via_wsl in _user_data_dirs_for_browsers(
        preferred_browser, state_dir
    ):
        if not user_data_dir.is_dir():
            continue
        channel = channel_map.get(kind, "chromium")
        if kind == "edge" and user_data_dir.parent.name == "Edge Beta":
            channel = "msedge-beta"
        for prof in _profile_names(user_data_dir):
            state = _profile_extension_state(user_data_dir / prof)
            if not state:
                continue
            exe_match = next(
                (
                    b
                    for b in browsers
                    if b["id"] == kind
                    and bool(b.get("via_wsl")) == via_wsl
                    and b.get("channel", channel_map.get(kind)) == channel
                ),
                None,
            )
            exe_path = str(exe_match["path"]) if exe_match else ""
            base_url = f"extension://{channel}/{quote(prof, safe='')}"
            cdp_endpoint = (
                f"{base_url}?executablePath={quote(exe_path, safe='')}"
                if (via_wsl and exe_path)
                else base_url
            )
            candidate = {
                "installed": True,
                "disabled": state == "disabled",
                "ready": bool(
                    resolved_cmd
                    and state == "enabled"
                    and (not via_wsl or exe_path)
                    and importlib.util.find_spec("mcp") is not None
                ),
                "extension_id": PLAYWRIGHT_EXTENSION_ID,
                "install_url": PLAYWRIGHT_EXTENSION_INSTALL_URL,
                "browser_id": kind,
                "browser_name": label,
                "channel": channel,
                "profile_directory": prof,
                "executable_path": exe_path,
                "cdp_endpoint": cdp_endpoint,
                "mcp_command": resolved_cmd[0] if resolved_cmd else None,
                "mcp_base_args": list(resolved_cmd[1]) if resolved_cmd else [],
                "npx_path": npx_path,
                "via_wsl": via_wsl,
            }
            if candidate["ready"]:
                return candidate
            if unavailable is None or (unavailable["disabled"] and not candidate["disabled"]):
                unavailable = candidate
    if unavailable is not None:
        return unavailable
    return {
        "installed": False,
        "ready": False,
        "extension_id": PLAYWRIGHT_EXTENSION_ID,
        "install_url": PLAYWRIGHT_EXTENSION_INSTALL_URL,
        "mcp_command": resolved_cmd[0] if resolved_cmd else None,
        "npx_path": npx_path,
    }


def workspace_playwright_extension(
    state_dir: Path, policy: dict[str, Any]
) -> dict[str, Any]:
    """Prefer an installed extension unless a different connection was requested."""
    if policy.get("cdp_url") or policy.get("browser_headless"):
        return {}
    extension = detect_playwright_extension(
        state_dir, preferred_browser=str(policy.get("preferred_browser") or "auto")
    )
    return extension if extension.get("installed") else {}


def playwright_connection_help(extension: dict[str, Any]) -> str:
    """Explain how to recover without opening a different profile."""
    if extension.get("disabled"):
        return (
            "The Playwright Extension is disabled. Enable it in the intended signed-in "
            "browser profile and refresh Simjecture."
        )
    if not extension.get("ready"):
        return (
            "Playwright Extension detected. Check Node.js, the matching browser installation "
            "and the Simjecture workspace dependencies before connecting."
        )
    return (
        "Signed-in tabs require the playwright MCP tools. If they are missing from this turn, "
        "restart Simjecture with SIMJECTURE_PERSISTENT_SESSIONS=1 for external agents, "
        "or select the built-in API agent. No separate browser was opened."
    )


def _live_profile_dap_candidates(
    preferred: str = "auto", state_dir: Path | None = None
) -> list[tuple[str, str, Path, bool]]:
    """Return candidate (browser_id, label, DevToolsActivePort_path, via_wsl) in priority order."""
    return [
        (kind, f"{label} (live profile)", user_data_dir / "DevToolsActivePort", via_wsl)
        for kind, label, user_data_dir, via_wsl in _user_data_dirs_for_browsers(
            preferred, state_dir
        )
    ]


def discover_live_profile_cdp(
    state_dir: Path | None = None, *, preferred_browser: str = "auto"
) -> dict[str, Any] | None:
    """Attach automatically to the user's already-open Edge/Chrome live profile if debug-enabled."""
    for kind, label, dap_path, via_wsl in _live_profile_dap_candidates(
        preferred_browser, state_dir
    ):
        parsed = _parse_devtools_active_port(dap_path)
        if parsed is None:
            continue
        port, ws_path = parsed
        reachable, used_relay = probe_loopback_port(port, use_wsl_relay=via_wsl, timeout=1.0)
        if not reachable:
            continue
        http_base = f"http://127.0.0.1:{port}"
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=used_relay)
        ws_url = str(info["webSocketDebuggerUrl"]) if info else f"ws://127.0.0.1:{port}{ws_path}"
        return {
            "mode": "live_profile",
            "browser_id": kind,
            "browser": str(info.get("Browser") or label) if info else label,
            "port": port,
            "cdp_url": ws_url,
            "ws_url": ws_url,
            "via_wsl": via_wsl,
            "use_wsl_relay": used_relay,
            "is_user_profile": True,
        }
    return None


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
        if not isinstance(data, dict) or data.get("mode") != "managed":
            return {}
        port = data.get("port")
        if type(port) is not int or not 1 <= port <= 65535:
            return {}
        return data
    except (OSError, ValueError):
        return {}


def _write_managed_state(state_dir: Path, payload: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_json(state_dir / _MANAGED_STATE_FILENAME, payload, mode=0o600)


def _probe_cdp_endpoint(http_base: str, *, use_wsl_relay: bool) -> dict[str, Any] | None:
    try:
        info = http_get_loopback_json(
            f"{http_base.rstrip('/')}/json/version",
            use_wsl_relay=use_wsl_relay,
            timeout=2.5,
        )
        return info if isinstance(info, dict) and info.get("webSocketDebuggerUrl") else None
    except (OSError, EOFError, CDPError, ValueError):
        return None


def _probe_managed_browser(state_dir: Path, managed: dict[str, Any]) -> dict[str, Any] | None:
    """A port or PID can be reused after the original browser exits."""
    port = managed["port"]
    info = _probe_cdp_endpoint(
        f"http://127.0.0.1:{port}", use_wsl_relay=bool(managed.get("use_wsl_relay"))
    )
    if not info:
        return None
    ws_url = str(info["webSocketDebuggerUrl"])
    if managed.get("endpoint_id"):
        identity = hashlib.sha256(ws_url.encode()).hexdigest()
        return info if identity == managed["endpoint_id"] else None
    # Older releases saved only the port. Check the isolated profile's own
    # DevToolsActivePort before adopting or closing a pre-upgrade browser.
    profile = state_dir / "browser-profile"
    if managed.get("via_wsl") and (local_app := _windows_localappdata_wsl()):
        slug = hashlib.sha256(str(state_dir.resolve()).encode()).hexdigest()[:12]
        profile = local_app / "Simjecture" / "profiles" / f"profile-{slug}"
    expected = _parse_devtools_active_port(profile / "DevToolsActivePort")
    return info if expected == (port, urlsplit(ws_url).path) else None


def browser_runtime_status(
    state_dir: Path,
    *,
    preferred_browser: str = "auto",
    cdp_url: str = "",
    headless: bool = False,
) -> dict[str, Any]:
    """Non-mutating status check of detected browsers and any active session."""
    browsers = detect_browsers()
    client_info = load_client_browser(state_dir)
    client_browser = str(client_info.get("browser") or "") or None
    default_browser = detect_default_browser()
    selected = select_browser(preferred_browser, browsers, state_dir=state_dir)
    pw_ext = detect_playwright_extension(
        state_dir, preferred_browser=preferred_browser, detected_browsers=browsers
    )
    use_playwright = bool(pw_ext.get("installed") and not cdp_url and not headless)
    live_profile = (
        None
        if cdp_url or use_playwright
        else discover_live_profile_cdp(state_dir, preferred_browser=preferred_browser)
    )
    # A managed window from an earlier turn is unrelated to the extension.
    managed = {} if use_playwright else _read_managed_state(state_dir)
    active_info: dict[str, Any] | None = None
    via_wsl = bool(managed.get("via_wsl")) if managed else is_wsl()
    if cdp_url:
        http_base = (
            f"http://{urlsplit(cdp_url).netloc}" if cdp_url.startswith("ws://") else cdp_url
        )
        info = _probe_cdp_endpoint(http_base, use_wsl_relay=is_wsl())
        if info:
            active_info = {
                "mode": "attached",
                "cdp_url": http_base,
                "browser": info.get("Browser", ""),
                "via_wsl": is_wsl(),
            }
    elif live_profile is not None:
        active_info = live_profile
    elif managed.get("port"):
        http_base = f"http://127.0.0.1:{int(managed['port'])}"
        info = _probe_managed_browser(state_dir, managed)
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
    ready = bool(active_info) if cdp_url else bool(active_info or selected)
    if use_playwright:
        ready = bool(pw_ext.get("ready"))
        selected = next(
            (b for b in browsers if b.get("path") == pw_ext.get("executable_path")), None
        )
    return {
        "platform": "wsl" if is_wsl() else sys.platform,
        "client_browser": client_browser,
        "default_browser": default_browser,
        "detected_browsers": browsers,
        "selected_browser": selected,
        "provider": "playwright" if use_playwright else "cdp",
        "playwright_extension": pw_ext,
        "live_profile_available": bool(pw_ext.get("ready") or live_profile is not None),
        "live_profile_setup_url": PLAYWRIGHT_EXTENSION_INSTALL_URL,
        "active": active_info,
        "ready": ready,
    }


def ensure_browser_cdp(
    state_dir: Path,
    *,
    preferred_browser: str = "auto",
    cdp_url: str = "",
    headless: bool = False,
    startup_timeout: float = 15.0,
) -> dict[str, Any]:
    """Return a live CDP endpoint dict: explicit CDP > live user browser > managed browser."""
    if cdp_url:
        if cdp_url.startswith("ws://"):
            return {
                "mode": "attached",
                "cdp_url": cdp_url,
                "ws_url": cdp_url,
                "via_wsl": is_wsl(),
                "use_wsl_relay": is_wsl(),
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
            "use_wsl_relay": is_wsl(),
        }

    live_profile = discover_live_profile_cdp(state_dir, preferred_browser=preferred_browser)
    if live_profile is not None:
        return live_profile

    managed = _read_managed_state(state_dir)
    if managed.get("port"):
        http_base = f"http://127.0.0.1:{int(managed['port'])}"
        via_wsl = bool(managed.get("via_wsl"))
        use_relay = bool(managed.get("use_wsl_relay"))
        info = _probe_managed_browser(state_dir, managed)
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

    selected = select_browser(preferred_browser, state_dir=state_dir)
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
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.terminate()
            proc.wait(timeout=2)
        if proc.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=2)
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
        "endpoint_id": hashlib.sha256(str(info["webSocketDebuggerUrl"]).encode()).hexdigest(),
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
    if not managed:
        return False
    closed = False
    info = _probe_managed_browser(state_dir, managed)
    if info:
        from .cdp_client import CDPClient

        with suppress(OSError, EOFError, CDPError):
            client = CDPClient(
                str(info["webSocketDebuggerUrl"]),
                use_wsl_relay=bool(managed.get("use_wsl_relay")),
                timeout=3.0,
            )
            try:
                client.call("Browser.close", timeout=5.0)
                closed = True
            finally:
                client.close()
    with suppress(OSError):
        (state_dir / _MANAGED_STATE_FILENAME).unlink(missing_ok=True)
    return closed
