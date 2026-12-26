"""Tests for local update detection, SHA-256 verified upgrades, CLI, and workspace endpoint."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver import __version__, cli, update_check


def test_semver_parse_and_compare() -> None:
    assert update_check.parse_semver("v0.9.3") == (0, 9, 3)
    assert update_check.parse_semver("1.2.10") == (1, 2, 10)
    assert update_check.parse_semver("v1.0.0-rc1") is None
    assert update_check.parse_semver("javascript:alert(1)") is None
    assert update_check.is_newer_version("0.9.4", "0.9.3") is True
    assert update_check.is_newer_version("1.0.0", "0.9.3") is True
    assert update_check.is_newer_version("0.9.3", "0.9.3") is False
    assert update_check.is_newer_version("0.9.2", "0.9.3") is False
    assert update_check.is_newer_version("0.9.5", "0.9.5rc1") is True
    assert update_check.is_newer_version("0.9.4", "0.9.5rc1") is False
    assert update_check.is_newer_version("0.9.5rc1", "0.9.4") is False


def test_check_for_update_validates_tag_and_ignores_untrusted_html_url() -> None:
    def _fake_fetch(url: str, timeout: float, max_bytes: int, accept: str) -> bytes:
        assert url == update_check.LATEST_RELEASE_API_URL
        return json.dumps(
            {
                "tag_name": "v9.9.9",
                "draft": False,
                "prerelease": False,
                "html_url": "https://evil.example/phish",
            }
        ).encode("utf-8")

    info = update_check.check_for_update(current_version="0.9.3", fetcher=_fake_fetch)
    assert info["status"] == "update_available"
    assert info["update_available"] is True
    assert info["latest_version"] == "9.9.9"
    assert info["release_url"] == "https://github.com/tomzhu0225/simjecture/releases/tag/v9.9.9"


def test_check_for_update_disabled_in_pytest_and_fail_open_on_network_error() -> None:
    # Under pytest, default fetcher is disabled so CI never makes external network calls.
    disabled = update_check.check_for_update(current_version="0.9.3")
    assert disabled["status"] == "disabled"
    assert disabled["update_available"] is False

    def _failing_fetch(url: str, timeout: float, max_bytes: int, accept: str) -> bytes:
        raise OSError("offline")

    offline = update_check.check_for_update(current_version="0.9.3", fetcher=_failing_fetch)
    assert offline["status"] == "unavailable"
    assert offline["update_available"] is False


def test_detect_install_info_workspace_git_and_pip(tmp_path: Path) -> None:
    ws_root = tmp_path / "simjecture"
    pkg_file = ws_root / "app" / "0.9.3" / ".venv" / "lib" / "conjecture_solver" / "update_check.py"
    pkg_file.parent.mkdir(parents=True)
    pkg_file.write_text("", encoding="utf-8")
    (ws_root / ".current-version").write_text("0.9.3\n", encoding="utf-8")
    method, root, cmd = update_check.detect_install_info(pkg_file)
    assert method == "workspace-installer"
    assert root == ws_root.resolve()
    assert "install.sh" in cmd

    git_root = tmp_path / "repo"
    git_pkg = git_root / "src" / "conjecture_solver" / "update_check.py"
    git_pkg.parent.mkdir(parents=True)
    git_pkg.write_text("", encoding="utf-8")
    (git_root / ".git").mkdir()
    (git_root / "pyproject.toml").write_text('[project]\nname="simjecture"\n', encoding="utf-8")
    method2, root2, _ = update_check.detect_install_info(git_pkg)
    assert method2 == "git"
    assert root2 == git_root.resolve()


def test_apply_upgrade_verifies_sha256_and_fails_closed_on_tamper(tmp_path: Path) -> None:
    ws_root = tmp_path / "simjecture"
    ws_root.mkdir()
    script_bytes = b"#!/usr/bin/env bash\nSIMJECTURE_VERSION=0.9.4\necho ok\n"
    good_hash = hashlib.sha256(script_bytes).hexdigest()
    bad_hash = "0" * 64
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), dict(kwargs)))
        return subprocess.CompletedProcess(argv, 0)

    def _bad_fetch(url: str, timeout: float, max_bytes: int, accept: str) -> bytes:
        return f"{bad_hash}  install.sh\n".encode() if url.endswith("SHA256SUMS") else script_bytes

    info = {
        "latest_version": "0.9.4",
        "install_method": "workspace-installer",
        "install_root": str(ws_root),
    }
    with pytest.raises(ValueError, match="checksum mismatch"):
        update_check.apply_upgrade(info, fetcher=_bad_fetch, runner=_runner)
    assert calls == []

    def _good_fetch(url: str, timeout: float, max_bytes: int, accept: str) -> bytes:
        return f"{good_hash}  install.sh\n".encode() if url.endswith("SHA256SUMS") else script_bytes

    rc = update_check.apply_upgrade(info, fetcher=_good_fetch, runner=_runner)
    assert rc == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[0] == "bash"
    assert "--no-start" in argv
    assert "--no-system-packages" in argv
    assert "--install-dir" not in argv
    assert kwargs["env"]["SIMJECTURE_INSTALL_DIR"] == str(ws_root.resolve())


def test_cli_update_check_json_and_workspace_endpoint(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc = cli.main(["update", "--check", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["current_version"] == __version__
    assert payload["status"] == "disabled"


def test_workspace_http_update_check_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import urllib.request

    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.server import create_server

    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda *, force=False, **kw: {
            "current_version": __version__,
            "latest_version": "9.9.9",
            "update_available": True,
            "status": "update_available",
            "release_url": "https://github.com/tomzhu0225/simjecture/releases/tag/v9.9.9",
            "install_method": "workspace-installer",
            "upgrade_command": (
                "curl -fsSL "
                "https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh"
                " | bash"
            ),
            "cli_command": "simjecture update",
            "checked_at": "2026-12-14T13:00:00Z",
        },
    )
    app = SimjectureWebApplication(runs_root=tmp_path, allow_mutations=False)
    server = create_server(app, host="127.0.0.1", port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        boot_url = f"http://127.0.0.1:{port}/api/workspace/bootstrap"
        with urllib.request.urlopen(boot_url, timeout=5) as resp:
            boot = json.loads(resp.read().decode("utf-8"))
        assert boot["version"] == __version__
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/workspace/update-check?force=1", timeout=5
        ) as resp:
            upd = json.loads(resp.read().decode("utf-8"))
        assert upd["update_available"] is True
        assert upd["latest_version"] == "9.9.9"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)



def test_apply_upgrade_git_and_restart_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname="simjecture"\nversion="0.9.5"\n')
    calls: list[list[str]] = []

    def _runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(
        update_check.shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    rc = update_check.apply_upgrade(
        {"latest_version": "0.9.5", "install_method": "git", "install_root": str(repo)},
        runner=_runner,
    )
    assert rc == 0
    assert calls[0] == [
        "git", "-C", str(repo.resolve()), "pull", "--ff-only", "--no-tags", "origin",
        "refs/tags/v0.9.5",
    ]
    assert calls[1][:4] == ["/usr/bin/uv", "sync", "--project", str(repo.resolve())]

    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    launcher = ws_root / "start-workspace"
    launcher.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    launcher.chmod(0o755)
    argv = update_check.build_restart_argv(
        {"install_method": "workspace-installer", "install_root": str(ws_root)},
        host="127.0.0.1",
        port=8765,
        runs_root=tmp_path / "runs",
        run_directory=tmp_path / "first",
        scan_roots=(tmp_path / "extra", tmp_path / "more"),
        verbose=True,
    )
    assert argv == [
        str(launcher.resolve()), "--runs-root", str(tmp_path / "runs"),
        "--host", "127.0.0.1", "--port", "8765", "--no-open",
        str(tmp_path / "first"),
        "--scan-root", str(tmp_path / "extra"), "--scan-root", str(tmp_path / "more"),
        "--verbose",
    ]
    # start-workspace supplies its default before passing through the remaining arguments.
    parsed = cli.build_parser(_command="web").parse_args(
        ["web", "--runs-root", str(ws_root / "artifacts"), *argv[1:]]
    )
    assert parsed.runs_root == str(tmp_path / "runs")
    assert parsed.run_directory == str(tmp_path / "first")
    assert parsed.scan_root == [str(tmp_path / "extra"), str(tmp_path / "more")]
    assert parsed.verbose and parsed.no_open
    assert (
        update_check.build_restart_argv(
            {"install_method": "pip"}, host="0.0.0.0", port=8765, runs_root=tmp_path
        )
        is None
    )


def test_workspace_http_one_click_update_apply_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time
    import urllib.error
    import urllib.request

    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.server import create_server

    update_check.reset_update_job_state()
    upgraded: list[dict[str, Any]] = []
    restarted: list[dict[str, Any]] = []

    monkeypatch.setattr(
        update_check,
        "check_for_update",
        lambda *, force=False, **kw: {
            "current_version": "0.9.4",
            "latest_version": "9.9.9",
            "update_available": True,
            "status": "update_available",
            "release_url": "https://github.com/tomzhu0225/simjecture/releases/tag/v9.9.9",
            "install_method": "workspace-installer",
            "install_root": str(tmp_path),
            "checked_at": "2026-12-24T12:00:00Z",
        },
    )
    monkeypatch.setattr(
        update_check,
        "apply_upgrade",
        lambda info, **kw: (upgraded.append(dict(info)), 0)[1],
    )

    app = SimjectureWebApplication(runs_root=tmp_path, allow_mutations=True)
    server = create_server(app, host="127.0.0.1", port=0, background_maintenance=False)
    server._restart_handler = lambda info: (restarted.append(dict(info)), True)[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}/api/workspace"
        # Missing control token must be rejected (403).
        req_unauth = urllib.request.Request(
            f"{base}/update-apply",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_unauth, timeout=5)
        assert exc_info.value.code == 403

        # Valid control token triggers server-side upgrade (ignoring untrusted payload).
        req_ok = urllib.request.Request(
            f"{base}/update-apply",
            data=json.dumps({"latest_version": "0.0.1", "install_root": "/tmp/evil"}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Simjecture-Token": server.control_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            started = json.loads(resp.read().decode("utf-8"))
        assert started["state"] in {"running", "restarting"}

        deadline = time.monotonic() + 5.0
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            with urllib.request.urlopen(f"{base}/update-status", timeout=5) as resp:
                status = json.loads(resp.read().decode("utf-8"))
            if status.get("state") == "restarting":
                break
            time.sleep(0.05)
        assert status["state"] == "restarting"
        assert status["target_version"] == "9.9.9"
        assert status["restarting"] is True
        assert len(upgraded) == 1 and upgraded[0]["latest_version"] == "9.9.9"
        assert len(restarted) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        update_check.reset_update_job_state()


def test_git_update_does_not_claim_success_on_an_older_branch(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="simjecture"\nversion="0.9.5"\n')
    commands = []

    def unchanged(argv, **kwargs):
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    with pytest.raises(RuntimeError, match="current Git branch"):
        update_check.apply_upgrade(
            {"latest_version": "0.9.6", "install_method": "git", "install_root": str(tmp_path)},
            runner=unchanged,
        )
    assert commands == [[
        "git", "-C", str(tmp_path), "pull", "--ff-only", "--no-tags", "origin",
        "refs/tags/v0.9.6",
    ]]


@pytest.mark.parametrize("reason", ["unavailable", "disabled"])
def test_failed_fresh_check_does_not_report_up_to_date(reason):
    import threading

    update_check.reset_update_job_state()
    try:
        calls = []
        update_check.start_background_upgrade(
            checker=lambda **kw: {"status": reason, "update_available": False},
            upgrader=lambda info: calls.append(info) or 0,
            on_success=lambda info: calls.append(info) or True,
        )
        wait = threading.Event()
        for _ in range(100):
            status = update_check.get_update_job_status()
            if status["state"] != "running":
                break
            wait.wait(0.01)
        assert status["state"] == "failed"
        assert status["error"] and not calls
    finally:
        update_check.reset_update_job_state()
