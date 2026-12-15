"""Local update detection and cryptographically verified CLI upgrade helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__

GITHUB_REPO = "tomzhu0225/simjecture"
LATEST_RELEASE_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASE_TAG_URL_TEMPLATE = f"https://github.com/{GITHUB_REPO}/releases/tag/v{{version}}"
RELEASE_DOWNLOAD_URL_TEMPLATE = (
    f"https://github.com/{GITHUB_REPO}/releases/download/v{{version}}/{{asset}}"
)
INSTALLER_LATEST_URL = (
    f"https://github.com/{GITHUB_REPO}/releases/latest/download/install.sh"
)
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_CURRENT_PEP440_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?$")
_SAFE_RELEASE_URL_RE = re.compile(
    rf"^https://github\.com/{re.escape(GITHUB_REPO)}/releases/tag/v\d+\.\d+\.\d+$"
)
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?([A-Za-z0-9._-]+)$")
_MAX_API_BYTES = 65_536
_MAX_ASSET_BYTES = 1_048_576
_CACHE_TTL_SECONDS = 6 * 3600.0
_DEFAULT_TIMEOUT_SECONDS = 3.0

_CACHE_LOCK = threading.Lock()
_CACHE_ENTRY: tuple[float, dict[str, Any]] | None = None


def parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    """Parse a strict X.Y.Z release version (with optional leading 'v')."""
    if not isinstance(raw, str):
        return None
    match = _SEMVER_RE.fullmatch(raw.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True when latest is a valid X.Y.Z release newer than current (including rcN)."""
    parsed_latest = parse_semver(latest)
    if parsed_latest is None or not isinstance(current, str):
        return False
    match = _CURRENT_PEP440_RE.fullmatch(current.strip())
    if not match:
        return False
    cur_base = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    cur_is_final = match.group(4) is None
    if parsed_latest != cur_base:
        return parsed_latest > cur_base
    return not cur_is_final


def _update_check_disabled() -> bool:
    flag = os.environ.get("SIMJECTURE_DISABLE_UPDATE_CHECK", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def detect_install_info(package_file: Path | None = None) -> tuple[str, Path | None, str]:
    """Detect how local Simjecture was installed and return (method, root, command)."""
    anchor = (package_file or Path(__file__)).resolve()
    # Workspace installer layout: <install_dir>/app/<ver>/.venv/lib/.../conjecture_solver/
    for parent in anchor.parents:
        if parent.name == "app" and parent.parent != parent:
            install_dir = parent.parent
            if (install_dir / ".current-version").is_file() or (
                install_dir / "start-workspace"
            ).is_file():
                return (
                    "workspace-installer",
                    install_dir,
                    f"curl -fsSL {INSTALLER_LATEST_URL} | bash",
                )
        if (parent / ".git").exists() and (parent / "pyproject.toml").is_file():
            return (
                "git",
                parent,
                "git pull --ff-only && uv sync --frozen --extra workspace",
            )
    return ("pip", None, "pip install --upgrade simjecture")


def _default_fetch_bytes(url: str, *, timeout: float, max_bytes: int, accept: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("Update requests must use HTTPS")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": f"simjecture/{__version__}",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError("Remote response exceeded size limit")
    return payload


def clear_update_cache() -> None:
    """Clear the in-memory update check cache (used in tests)."""
    global _CACHE_ENTRY
    with _CACHE_LOCK:
        _CACHE_ENTRY = None


def check_for_update(
    *,
    force: bool = False,
    current_version: str | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    fetcher: Callable[[str, float, int, str], bytes] | None = None,
    package_file: Path | None = None,
) -> dict[str, Any]:
    """Check GitHub Releases for a newer stable Simjecture version (fail-open, cached)."""
    global _CACHE_ENTRY
    current = (current_version or __version__).strip()
    install_method, install_root, upgrade_cmd = detect_install_info(package_file)
    base: dict[str, Any] = {
        "current_version": current,
        "latest_version": None,
        "update_available": False,
        "status": "disabled",
        "release_url": None,
        "install_method": install_method,
        "install_root": str(install_root) if install_root is not None else None,
        "upgrade_command": upgrade_cmd,
        "cli_command": "simjecture update",
        "checked_at": None,
    }
    if fetcher is None and _update_check_disabled():
        return base

    now = time.monotonic()
    if not force and fetcher is None:
        with _CACHE_LOCK:
            if _CACHE_ENTRY is not None and (now - _CACHE_ENTRY[0]) < _CACHE_TTL_SECONDS:
                cached = dict(_CACHE_ENTRY[1])
                cached["current_version"] = current
                return cached

    fetch_fn = fetcher or (
        lambda url, t, limit, acc: _default_fetch_bytes(
            url, timeout=t, max_bytes=limit, accept=acc
        )
    )
    checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        raw = fetch_fn(
            LATEST_RELEASE_API_URL,
            timeout,
            _MAX_API_BYTES,
            "application/vnd.github+json",
        )
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
            result = {**base, "status": "unavailable", "checked_at": checked_at}
        else:
            parsed = parse_semver(data.get("tag_name"))
            if parsed is None:
                result = {**base, "status": "unavailable", "checked_at": checked_at}
            else:
                latest = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
                release_url = RELEASE_TAG_URL_TEMPLATE.format(version=latest)
                if not _SAFE_RELEASE_URL_RE.fullmatch(release_url):
                    raise ValueError("Invalid release URL")
                newer = is_newer_version(latest, current)
                result = {
                    **base,
                    "latest_version": latest,
                    "update_available": newer,
                    "status": "update_available" if newer else "up_to_date",
                    "release_url": release_url,
                    "checked_at": checked_at,
                }
    except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError, UnicodeDecodeError):
        result = {**base, "status": "unavailable", "checked_at": checked_at}

    if fetcher is None:
        with _CACHE_LOCK:
            _CACHE_ENTRY = (time.monotonic(), dict(result))
    return result


def verify_installer_checksum(script_bytes: bytes, sha256sums_text: str) -> str:
    """Verify install.sh SHA-256 against the pinned release SHA256SUMS manifest."""
    expected: str | None = None
    for line in sha256sums_text.splitlines():
        match = _SHA256_LINE_RE.fullmatch(line.strip())
        if match and match.group(2) == "install.sh":
            expected = match.group(1).lower()
            break
    if expected is None:
        raise ValueError("SHA256SUMS manifest does not contain an entry for install.sh")
    actual = hashlib.sha256(script_bytes).hexdigest().lower()
    if not hmac.compare_digest(actual, expected):
        raise ValueError("SHA-256 checksum mismatch for install.sh")
    return actual


def apply_upgrade(
    info: dict[str, Any],
    *,
    timeout: float = 30.0,
    fetcher: Callable[[str, float, int, str], bytes] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
) -> int:
    """Execute a verified upgrade matching the detected local installation method."""
    latest = info.get("latest_version")
    parsed = parse_semver(latest if isinstance(latest, str) else None)
    if parsed is None:
        raise ValueError("Cannot upgrade without a validated X.Y.Z target version")
    target = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    method = str(info.get("install_method") or "pip")
    root_raw = info.get("install_root")

    if method == "workspace-installer":
        if not root_raw:
            raise ValueError("Workspace installer root directory could not be resolved")
        install_root = Path(str(root_raw)).resolve()
        if not install_root.is_dir():
            raise ValueError(f"Workspace install directory does not exist: {install_root}")
        fetch_fn = fetcher or (
            lambda url, t, limit, acc: _default_fetch_bytes(
                url, timeout=t, max_bytes=limit, accept=acc
            )
        )
        sums_url = RELEASE_DOWNLOAD_URL_TEMPLATE.format(version=target, asset="SHA256SUMS")
        script_url = RELEASE_DOWNLOAD_URL_TEMPLATE.format(version=target, asset="install.sh")
        sums_text = fetch_fn(sums_url, timeout, _MAX_API_BYTES, "text/plain").decode("utf-8")
        script_bytes = fetch_fn(script_url, timeout, _MAX_ASSET_BYTES, "application/octet-stream")
        verify_installer_checksum(script_bytes, sums_text)
        with tempfile.TemporaryDirectory(prefix="simjecture-update-") as tmpdir:
            script_path = Path(tmpdir) / "install.sh"
            script_path.write_bytes(script_bytes)
            os.chmod(script_path, 0o700)
            completed = runner(
                ["bash", str(script_path), "--no-start", "--install-dir", str(install_root)],
                check=False,
            )
        return int(completed.returncode)

    if method == "git":
        if not root_raw:
            raise ValueError("Git checkout root directory could not be resolved")
        repo_root = Path(str(root_raw)).resolve()
        completed = runner(["git", "-C", str(repo_root), "pull", "--ff-only"], check=False)
        return int(completed.returncode)

    completed = runner(
        [sys.executable, "-m", "pip", "install", "--upgrade", f"simjecture=={target}"],
        check=False,
    )
    return int(completed.returncode)


def start_background_update_notice() -> None:
    """Non-blocking background check that prints a one-line notice if a newer release exists."""
    if _update_check_disabled():
        return

    def _worker() -> None:
        info = check_for_update(force=False)
        if info.get("update_available") and info.get("latest_version"):
            print(
                f"Update available: Simjecture v{info['current_version']} -> "
                f"v{info['latest_version']} (run 'simjecture update' to upgrade, "
                f"or visit {info['release_url']}).",
                file=sys.stderr,
                flush=True,
            )

    threading.Thread(target=_worker, name="simjecture-update-check", daemon=True).start()


def configure_update_parser(parser: Any) -> None:
    """Configure the `simjecture update` CLI subcommand."""
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether a newer release is available without modifying the installation",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Proceed with upgrading without an interactive confirmation prompt",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output for --check",
    )
    parser.set_defaults(handler=_update_cli)


def _update_cli(args: Any) -> int:
    info = check_for_update(force=True)
    if getattr(args, "as_json", False):
        print(json.dumps(info, indent=2))
        return 0
    status = info.get("status")
    current = info.get("current_version")
    latest = info.get("latest_version")
    if status == "disabled":
        print("Update checks are disabled (SIMJECTURE_DISABLE_UPDATE_CHECK=1).")
        return 0
    if status == "unavailable" or not latest:
        print(f"Simjecture v{current}: could not reach GitHub Releases to check for updates.")
        return 1
    if not info.get("update_available"):
        print(f"Simjecture v{current} is up to date (latest: v{latest}).")
        return 0
    print(f"Simjecture v{latest} is available (currently v{current}).")
    print(f"Release notes: {info['release_url']}")
    if getattr(args, "check", False):
        print(f"Upgrade command: {info['upgrade_command']}")
        return 0
    if not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            print(
                f"Non-interactive terminal: re-run with 'simjecture update --yes' or run:\n"
                f"  {info['upgrade_command']}"
            )
            return 2
        reply = input(f"Upgrade Simjecture v{current} -> v{latest} now? [y/N]: ").strip().lower()
        if reply not in {"y", "yes"}:
            print("Upgrade cancelled.")
            return 0
    rc = apply_upgrade(info)
    if rc == 0 and info.get("install_method") == "workspace-installer":
        print(f"Upgraded to Simjecture v{latest}. Restart start-workspace to load the new version.")
    return rc
