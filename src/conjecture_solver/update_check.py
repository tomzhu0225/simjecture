"""Local update detection and cryptographically verified CLI upgrade helpers."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from . import __version__

GITHUB_REPO = "tomzhu0225/simjecture"
LATEST_RELEASE_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RECENT_RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=10"
RELEASE_TAG_URL_TEMPLATE = f"https://github.com/{GITHUB_REPO}/releases/tag/v{{version}}"
RELEASE_DOWNLOAD_URL_TEMPLATE = (
    f"https://github.com/{GITHUB_REPO}/releases/download/v{{version}}/{{asset}}"
)
INSTALLER_LATEST_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/install.sh"
_NUMBER = r"(0|[1-9][0-9]{0,8})"
_VERSION_RE = re.compile(rf"v?{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:rc([1-9][0-9]{{0,8}}))?")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?([A-Za-z0-9._-]+)$")
_MAX_API_BYTES = 65_536
_MAX_RELEASES_BYTES = 1_048_576
_MAX_ASSET_BYTES = 1_048_576
_CACHE_TTL_SECONDS = 6 * 3600.0
_DEFAULT_TIMEOUT_SECONDS = 3.0

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Any, str]] = {}

_UPGRADE_LOCK = threading.Lock()
_UPGRADE_STATE: dict[str, Any] = {
    "state": "idle",
    "current_version": None,
    "target_version": None,
    "install_method": None,
    "started_at": None,
    "finished_at": None,
    "error": None,
    "restart_required": False,
    "restarting": False,
}


class _VersionKey(NamedTuple):
    major: int
    minor: int
    patch: int
    final: bool
    candidate: int


def _version_key(raw: str | None) -> _VersionKey | None:
    """Order rc2 before rc10, then the final release of the same version."""
    if not isinstance(raw, str):
        return None
    match = _VERSION_RE.fullmatch(raw)
    if not match:
        return None
    major, minor, patch, rc = match.groups()
    return _VersionKey(int(major), int(minor), int(patch), rc is None, int(rc or 0))


def parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    """Parse a strict stable X.Y.Z release version (with optional leading 'v')."""
    key = _version_key(raw.strip() if isinstance(raw, str) else raw)
    return key[:3] if key and key.final else None


def is_preview_version(version: Any) -> bool:
    """An explicit preview selection must be the exact published X.Y.ZrcN version."""
    key = _version_key(version)
    return bool(key and not key.final and not version.startswith("v"))


def is_newer_version(
    latest: str | None, current: str | None, *, include_preview: bool = False
) -> bool:
    """Keep prereleases out of stable checks, including for people already on an RC."""
    candidate, installed = _version_key(latest), _version_key(current)
    return bool(
        candidate and installed and (candidate.final or include_preview) and candidate > installed
    )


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
                "simjecture update",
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
    """Forget stable and preview metadata after a successful upgrade."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _release_metadata(
    url: str,
    *,
    force: bool,
    timeout: float,
    fetcher: Callable[[str, float, int, str], bytes] | None,
) -> tuple[Any, str]:
    # Cache only upstream data. The selection and upgrade method depend on the
    # local installation, and a stable lookup must never inherit a preview.
    if not force and fetcher is None:
        with _CACHE_LOCK:
            cached = _CACHE.get(url)
            if cached and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
                return cached[1], cached[2]
    checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    limit = _MAX_RELEASES_BYTES if url == RECENT_RELEASES_API_URL else _MAX_API_BYTES
    accept = "application/vnd.github+json"
    try:
        payload = (
            fetcher(url, timeout, limit, accept)
            if fetcher
            else _default_fetch_bytes(url, timeout=timeout, max_bytes=limit, accept=accept)
        )
        data = json.loads(payload.decode("utf-8"))
    except (OSError, ValueError, RecursionError, urllib.error.URLError):
        return None, checked_at
    if fetcher is None:
        with _CACHE_LOCK:
            _CACHE[url] = (time.monotonic(), data, checked_at)
    return data, checked_at


def _preview_offer(releases: Any, *, current: str, stable: str, method: str) -> dict[str, Any]:
    """Find the highest published RC newer than both installed and stable versions."""
    if not isinstance(releases, list):
        return {"status": "unavailable"}
    candidates = {}
    for item in releases:
        if (
            not isinstance(item, dict)
            or item.get("draft") is not False
            or not item.get("published_at")
        ):
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        version = tag[1:]
        if item.get("prerelease") is False and is_newer_version(version, stable):
            # A stable release may have landed between the two requests.
            stable = version
        elif item.get("prerelease") is True and is_preview_version(version):
            candidates[version] = item
    version = max(candidates, key=_version_key, default=None)
    if not version or not all(
        is_newer_version(version, installed, include_preview=True)
        for installed in (current, stable)
    ):
        return {"status": "no_preview"}
    status = "update_available"
    if method == "workspace-installer":
        # GitHub publishes release metadata before the packaging job attaches files.
        assets = candidates[version].get("assets")
        uploaded = {
            asset["name"]
            for asset in (assets if isinstance(assets, list) else [])
            if isinstance(asset, dict)
            and isinstance(asset.get("name"), str)
            and asset.get("state") == "uploaded"
        }
        required = {"SHA256SUMS", "install.sh", f"simjecture-{version}-workspace.tar.gz"}
        if not required <= uploaded:
            status = "preparing"
    return {
        "status": status,
        "version": version,
        "release_url": RELEASE_TAG_URL_TEMPLATE.format(version=version),
    }


def check_for_update(
    *,
    force: bool = False,
    current_version: str | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    fetcher: Callable[[str, float, int, str], bytes] | None = None,
    package_file: Path | None = None,
    include_preview: bool = False,
) -> dict[str, Any]:
    """Always report the stable update separately from any optional experimental offer."""
    current = (current_version or __version__).strip()
    install_method, install_root, upgrade_cmd = detect_install_info(package_file)
    result: dict[str, Any] = {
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
        return result

    data, result["checked_at"] = _release_metadata(
        LATEST_RELEASE_API_URL, force=force, timeout=timeout, fetcher=fetcher
    )
    result["status"] = "unavailable"
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return result
    parsed = parse_semver(data.get("tag_name"))
    if parsed is None:
        return result
    latest = ".".join(map(str, parsed))
    newer = is_newer_version(latest, current)
    result.update(
        latest_version=latest,
        update_available=newer,
        status="update_available" if newer else "up_to_date",
        release_url=RELEASE_TAG_URL_TEMPLATE.format(version=latest),
    )
    if include_preview:
        releases, _ = _release_metadata(
            RECENT_RELEASES_API_URL, force=force, timeout=timeout, fetcher=fetcher
        )
        result["preview"] = _preview_offer(
            releases, current=current, stable=latest, method=install_method
        )
    return result


def _confirmed_preview(info: dict[str, Any], version: str) -> dict[str, Any]:
    """Never substitute a different RC or a stable release for the one selected."""
    offer = info.get("preview") or {}
    if not (
        is_preview_version(version)
        and offer.get("status") == "update_available"
        and offer.get("version") == version
        and is_newer_version(version, info.get("current_version"), include_preview=True)
        and is_newer_version(version, info.get("latest_version"), include_preview=True)
    ):
        raise ValueError("The experimental release changed or is unavailable. Check again.")
    return {
        **info,
        "status": "update_available",
        "update_available": True,
        "latest_version": version,
        "release_url": RELEASE_TAG_URL_TEMPLATE.format(version=version),
        "cli_command": "simjecture update --preview",
        "upgrade_command": "simjecture update --preview",
    }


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


def _extract_error_tail(completed: subprocess.CompletedProcess[Any]) -> str:
    raw = getattr(completed, "stderr", None) or getattr(completed, "stdout", None) or ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    lines = [line.strip() for line in str(raw).splitlines() if line.strip()]
    if not lines:
        return f"Upgrade command exited with status {completed.returncode}"
    return re.sub(r"://[^@\s]+@", "://***@", lines[-1])[:240]


def apply_upgrade(
    info: dict[str, Any],
    *,
    confirmed_preview: str | None = None,
    timeout: float = 30.0,
    fetcher: Callable[[str, float, int, str], bytes] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    capture_output: bool = False,
) -> int:
    """Execute a verified upgrade matching the detected local installation method."""
    latest = info.get("latest_version")
    if confirmed_preview is not None:
        if not is_preview_version(confirmed_preview) or latest != confirmed_preview:
            raise ValueError("Confirm the exact experimental release before installing.")
        target = confirmed_preview
    else:
        parsed = parse_semver(latest)
        if parsed is None:
            raise ValueError("Cannot upgrade without a validated X.Y.Z target version")
        target = ".".join(map(str, parsed))
    method = str(info.get("install_method") or "pip")
    root_raw = info.get("install_root")
    run_kwargs: dict[str, Any] = {"check": False}
    if capture_output:
        run_kwargs.update({"capture_output": True, "text": True})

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
        # The release packager embeds the version used to download the workspace archive.
        pins = [
            line for line in script_bytes.splitlines() if line.startswith(b"SIMJECTURE_VERSION=")
        ]
        if pins != [f"SIMJECTURE_VERSION={target}".encode("ascii")]:
            raise ValueError("The verified installer does not match the selected version.")
        env = {**os.environ, "SIMJECTURE_INSTALL_DIR": str(install_root)}
        # A development checkout or release mirror must not override the selected build.
        env.pop("SIMJECTURE_SOURCE_DIR", None)
        env.pop("SIMJECTURE_RELEASE_BASE", None)
        with tempfile.TemporaryDirectory(prefix="simjecture-update-") as tmpdir:
            # install.sh otherwise discovers a source tree in its parent directory.
            script_path = Path(tmpdir) / "bootstrap" / "install.sh"
            script_path.parent.mkdir()
            script_path.write_bytes(script_bytes)
            os.chmod(script_path, 0o700)
            completed = runner(
                ["bash", str(script_path), "--no-start", "--no-system-packages"],
                env=env,
                **run_kwargs,
            )
        if completed.returncode != 0 and capture_output:
            raise RuntimeError(_extract_error_tail(completed))
        return int(completed.returncode)

    if method == "git":
        if not root_raw:
            raise ValueError("Git checkout root directory could not be resolved")
        repo_root = Path(str(root_raw)).resolve()
        # The tip of main can already contain a different candidate. Fast-forward
        # to the chosen release tag only, without switching branches or resetting.
        completed = runner(
            [
                "git",
                "-C",
                str(repo_root),
                "pull",
                "--ff-only",
                "--no-tags",
                "origin",
                f"refs/tags/v{target}",
            ],
            **run_kwargs,
        )
        if completed.returncode != 0:
            if capture_output:
                raise RuntimeError(_extract_error_tail(completed))
            return int(completed.returncode)
        with (repo_root / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
        if project.get("name") != "simjecture" or project.get("version") != target:
            raise RuntimeError(
                f"The current Git branch does not contain Simjecture v{target}. "
                "Check its upstream branch before updating."
            )
        uv_bin = shutil.which("uv")
        if uv_bin and (repo_root / "uv.lock").is_file():
            synced = runner(
                [uv_bin, "sync", "--project", str(repo_root), "--frozen", "--extra", "workspace"],
                **run_kwargs,
            )
            if synced.returncode != 0 and capture_output:
                raise RuntimeError(_extract_error_tail(synced))
            return int(synced.returncode)
        return 0

    uv_bin = shutil.which("uv")
    if importlib.util.find_spec("pip") is None and uv_bin:
        cmd = [
            uv_bin,
            "pip",
            "install",
            "--python",
            sys.executable,
            "--upgrade",
            f"simjecture=={target}",
        ]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", f"simjecture=={target}"]
    completed = runner(cmd, **run_kwargs)
    if completed.returncode != 0 and capture_output:
        raise RuntimeError(_extract_error_tail(completed))
    return int(completed.returncode)


def build_restart_argv(
    info: dict[str, Any],
    *,
    host: str,
    port: int,
    runs_root: Path,
    run_directory: Path | None = None,
    scan_roots: tuple[Path, ...] = (),
    engine: str = "native",
    verbose: bool = False,
) -> list[str] | None:
    """Build a safe argv to re-exec the local Simjecture web server after an upgrade."""
    if not isinstance(port, int) or not (1 <= port <= 65_535):
        return None
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    method = str(info.get("install_method") or "pip")
    root_raw = info.get("install_root")
    command = [sys.executable, "-m", "conjecture_solver.cli", "web"]
    if method == "workspace-installer" and root_raw:
        install_root = Path(str(root_raw)).resolve()
        launcher = install_root / "start-workspace"
        if (
            launcher.is_relative_to(install_root)
            and launcher.is_file()
            and not launcher.is_symlink()
            and os.access(launcher, os.X_OK)
        ):
            command = [str(launcher)]
    argv = [
        *command,
        "--runs-root",
        str(Path(runs_root).resolve()),
        "--host",
        host,
        "--port",
        str(port),
        "--no-open",
    ]
    if run_directory is not None:
        # The web CLI accepts this as a positional argument. argparse treats
        # "--run" as an abbreviation for "--runs-root" and changes workspaces.
        argv.append(str(Path(run_directory).resolve()))
    for scan_root in scan_roots:
        argv.extend(["--scan-root", str(Path(scan_root).resolve())])
    if engine and engine != "native":
        argv.extend(["--engine", engine])
    if verbose:
        argv.append("--verbose")
    return argv


def reset_update_job_state() -> None:
    """Reset the in-memory background upgrade state (used in tests)."""
    with _UPGRADE_LOCK:
        _UPGRADE_STATE.update(
            {
                "state": "idle",
                "current_version": None,
                "target_version": None,
                "install_method": None,
                "started_at": None,
                "finished_at": None,
                "error": None,
                "restart_required": False,
                "restarting": False,
            }
        )


def get_update_job_status() -> dict[str, Any]:
    """Return a snapshot of the current in-process background upgrade job."""
    with _UPGRADE_LOCK:
        snapshot = dict(_UPGRADE_STATE)
    if snapshot["current_version"] is None:
        snapshot["current_version"] = __version__
    return snapshot


def start_background_upgrade(
    *,
    confirmed_preview: str | None = None,
    on_success: Callable[[dict[str, Any]], bool] | None = None,
    checker: Callable[..., dict[str, Any]] | None = None,
    upgrader: Callable[..., int] | None = None,
) -> dict[str, Any]:
    """Start a verified in-place upgrade in a background thread (single-flight)."""
    if confirmed_preview is not None and not is_preview_version(confirmed_preview):
        raise ValueError("Confirm the exact X.Y.ZrcN release candidate.")
    with _UPGRADE_LOCK:
        if _UPGRADE_STATE["state"] in {"running", "restarting"}:
            active = _UPGRADE_STATE["target_version"]
            if (active if is_preview_version(active) else None) != confirmed_preview:
                raise ValueError("A different update is already in progress.")
            return dict(_UPGRADE_STATE)
        _UPGRADE_STATE.update(
            {
                "state": "running",
                "current_version": __version__,
                "target_version": confirmed_preview,
                "install_method": None,
                "started_at": time.time(),
                "finished_at": None,
                "error": None,
                "restart_required": False,
                "restarting": False,
            }
        )
    check_fn = checker or check_for_update
    upgrade_fn = upgrader or (
        lambda info: apply_upgrade(info, capture_output=True, confirmed_preview=confirmed_preview)
    )

    def _worker() -> None:
        try:
            info = (
                check_fn(force=True, include_preview=True)
                if confirmed_preview
                else check_fn(force=True)
            )
            if info.get("status") == "disabled":
                raise RuntimeError("Update checks are disabled on this machine.")
            if info.get("status") == "unavailable" or not parse_semver(info.get("latest_version")):
                raise RuntimeError("Could not verify the latest Simjecture release. Try again.")
            if confirmed_preview:
                info = _confirmed_preview(info, confirmed_preview)
            if not info.get("update_available"):
                if info.get("status") != "up_to_date":
                    raise RuntimeError("Could not determine the update status. Try again.")
                with _UPGRADE_LOCK:
                    _UPGRADE_STATE.update(
                        {
                            "state": "up_to_date",
                            "current_version": info.get("current_version") or __version__,
                            "target_version": info.get("latest_version"),
                            "install_method": info.get("install_method"),
                            "finished_at": time.time(),
                            "error": None,
                        }
                    )
                return
            with _UPGRADE_LOCK:
                _UPGRADE_STATE.update(
                    {
                        "current_version": info.get("current_version") or __version__,
                        "target_version": info.get("latest_version"),
                        "install_method": info.get("install_method"),
                    }
                )
            rc = int(upgrade_fn(info))
            if rc != 0:
                raise RuntimeError(f"Upgrade exited with status {rc}")
            clear_update_cache()
            restarting = bool(on_success(info)) if on_success is not None else False
            with _UPGRADE_LOCK:
                _UPGRADE_STATE.update(
                    {
                        "state": "restarting" if restarting else "succeeded",
                        "finished_at": time.time(),
                        "error": None,
                        "restart_required": not restarting,
                        "restarting": restarting,
                    }
                )
        except Exception as exc:
            msg = " ".join(str(exc).splitlines()).strip()[:240] or "Upgrade failed."
            with _UPGRADE_LOCK:
                _UPGRADE_STATE.update(
                    {
                        "state": "failed",
                        "finished_at": time.time(),
                        "error": msg,
                        "restart_required": False,
                        "restarting": False,
                    }
                )

    threading.Thread(target=_worker, name="simjecture-self-update", daemon=True).start()
    return get_update_job_status()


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
        "--preview",
        action="store_true",
        help="Opt in to an experimental release candidate for this command only",
    )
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
    try:
        return _run_update_cli(args)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Update failed. {error}", file=sys.stderr)
        return 1


def _run_update_cli(args: Any) -> int:
    preview = bool(getattr(args, "preview", False))
    info = check_for_update(force=True, include_preview=preview)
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
    if preview:
        offer = info.get("preview") or {}
        if offer.get("status") == "no_preview":
            print("No newer experimental release candidate is available.")
            if info.get("update_available"):
                print(f"Stable v{latest} is available. Run 'simjecture update' to install it.")
            return 0
        if offer.get("status") == "preparing":
            print("The experimental installer is still being prepared. Check again later.")
            return 1
        if offer.get("status") != "update_available":
            print("Could not check experimental releases. No changes made.")
            return 1
        latest = offer["version"]
        info = _confirmed_preview(info, latest)
        print("Experimental release candidate. Save your work and back up important projects.")
    elif not info.get("update_available"):
        if is_preview_version(current):
            print(f"Using experimental v{current}. The latest stable release is v{latest}.")
        else:
            print(f"Simjecture v{current} is up to date (latest: v{latest}).")
        return 0
    print(f"Simjecture v{latest} is available (currently v{current}).")
    print(f"Release notes: {info['release_url']}")
    if getattr(args, "check", False):
        print(f"Upgrade command: {info['upgrade_command']}")
        return 0
    if not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            print(f"Non-interactive terminal. To proceed, run '{info['cli_command']} --yes'.")
            return 2
        target_label = f"experimental v{latest}" if preview else f"v{latest}"
        reply = (
            input(f"Upgrade Simjecture v{current} to {target_label} now? [y/N] ").strip().lower()
        )
        if reply not in {"y", "yes"}:
            print("Upgrade cancelled.")
            return 0
        if preview:
            info = _confirmed_preview(check_for_update(force=True, include_preview=True), latest)
    rc = apply_upgrade(info, confirmed_preview=latest if preview else None)
    if rc == 0 and info.get("install_method") == "workspace-installer":
        print(f"Upgraded to Simjecture v{latest}. Restart start-workspace to load the new version.")
    return rc
