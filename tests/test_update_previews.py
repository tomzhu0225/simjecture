"""Experimental updates are opt-in, version-specific and separate from stable updates."""

import hashlib
import json
import os
import subprocess
import threading

import pytest

from conjecture_solver import cli
from conjecture_solver import update_check as updates
from tests._runtime_guards import local_httpx_client
from tests.conftest import make_web_app, serve_http
from tests.test_workspace import wait_for


def release(version, *, preview=True, **changes):
    return {
        "tag_name": "v" + version,
        "prerelease": preview,
        "draft": False,
        "published_at": "2026-12-26T12:00:00Z",
        "html_url": "https://untrusted.invalid/release",
        "assets": [
            {"name": name, "state": "uploaded"}
            for name in ("install.sh", "SHA256SUMS", f"simjecture-{version}-workspace.tar.gz")
        ],
        **changes,
    }


def feed(items, *, stable="0.9.5", calls=None):
    def fetch(url, *args, **kwargs):
        if calls is not None:
            calls.append(url)
        if url == updates.LATEST_RELEASE_API_URL:
            return json.dumps(release(stable, preview=False)).encode()
        assert url == updates.RECENT_RELEASES_API_URL
        if isinstance(items, Exception):
            raise items
        return json.dumps(items).encode()

    return fetch


def test_preview_requires_opt_in_and_orders_release_candidates_numerically(tmp_path):
    calls = []
    fetch = feed(
        [
            release("0.9.6rc2"),
            release("0.9.6rc10"),
            release("0.9.6rc9"),
            release("0.9.7rc1", draft=True),
            release("0.9.8rc1", published_at=None),
            release("0.9.9rc1", preview=False),
            release("0.10.0-beta1"),
            release("0.10.0rc0"),
            release("0.10.0rc01"),
            release("0.10.0rc1/extra"),
            release("9.9.9"),
            None,
        ],
        calls=calls,
    )
    args = {"current_version": "0.9.4", "fetcher": fetch, "package_file": tmp_path / "pkg"}
    stable = updates.check_for_update(**args)
    assert calls == [updates.LATEST_RELEASE_API_URL]
    assert stable["latest_version"] == "0.9.5" and "preview" not in stable
    both = updates.check_for_update(**args, include_preview=True)
    assert both["update_available"] and both["latest_version"] == "0.9.5"
    assert both["preview"] == {
        "status": "update_available",
        "version": "0.9.6rc10",
        "release_url": "https://github.com/tomzhu0225/simjecture/releases/tag/v0.9.6rc10",
    }
    assert updates.is_newer_version("0.9.6rc10", "0.9.6rc2", include_preview=True)
    assert not updates.is_newer_version("0.9.6rc10", "0.9.6rc2")
    assert updates.is_newer_version("0.9.6", "0.9.6rc10")


@pytest.mark.parametrize(
    "current,stable",
    [("0.9.5", "0.9.6"), ("0.9.6rc2", "0.9.5"), ("0.9.6", "0.9.5"), ("0.9.7rc1", "0.9.5")],
)
def test_no_downgrade_or_superseded_rc(current, stable):
    result = updates.check_for_update(
        current_version=current,
        include_preview=True,
        fetcher=feed([release("0.9.6rc2")], stable=stable),
    )
    assert result["preview"] == {"status": "no_preview"}


def test_release_list_failure_and_newer_stable_do_not_affect_regular_offer():
    for items, expected in (
        (OSError("offline"), "unavailable"),
        ({"bad": "data"}, "unavailable"),
        ([release("0.9.6rc1"), release("0.9.6", preview=False)], "no_preview"),
    ):
        result = updates.check_for_update(
            current_version="0.9.4", include_preview=True, fetcher=feed(items)
        )
        assert result["update_available"] and result["latest_version"] == "0.9.5"
        assert result["preview"]["status"] == expected


def test_cache_and_disabled_checks_never_change_the_stable_channel(monkeypatch):
    calls = []
    updates.clear_update_cache()
    monkeypatch.setattr(updates, "_default_fetch_bytes", feed([release("0.9.6rc1")], calls=calls))
    try:
        assert updates.check_for_update(include_preview=True)["status"] == "disabled"
        assert calls == []
        monkeypatch.setattr(updates, "_update_check_disabled", lambda: False)
        current = updates.check_for_update(current_version="0.9.5")
        assert not current["update_available"] and len(calls) == 1
        preview = updates.check_for_update(current_version="0.9.5", include_preview=True)
        assert preview["preview"]["version"] == "0.9.6rc1"
        older = updates.check_for_update(current_version="0.9.4")
        assert len(calls) == 2 and "preview" not in older and older["update_available"]
    finally:
        updates.clear_update_cache()


def test_preview_installer_requires_ready_assets_and_verified_version(tmp_path, monkeypatch):
    package = tmp_path / "app/0.9.5/pkg"
    package.parent.mkdir(parents=True)
    (tmp_path / ".current-version").write_text("0.9.5")
    version = "0.9.6rc1"
    info = updates.check_for_update(
        package_file=package,
        current_version="0.9.5",
        include_preview=True,
        fetcher=feed([release(version, assets=[])]),
    )
    assert info["preview"]["status"] == "preparing"
    with pytest.raises(ValueError, match="unavailable"):
        updates._confirmed_preview(info, version)

    info = updates.check_for_update(
        package_file=package,
        current_version="0.9.5",
        include_preview=True,
        fetcher=feed([release(version)]),
    )
    selected = updates._confirmed_preview(info, version)
    calls = []
    script = b"#!/bin/sh\nSIMJECTURE_VERSION=0.9.6rc1\n"
    monkeypatch.setenv("SIMJECTURE_SOURCE_DIR", str(tmp_path / "local-source"))
    monkeypatch.setenv("SIMJECTURE_RELEASE_BASE", "https://untrusted.invalid")

    def assets(url, *_):
        assert url.startswith(
            "https://github.com/tomzhu0225/simjecture/releases/download/v0.9.6rc1/"
        )
        if url.endswith("SHA256SUMS"):
            return f"{hashlib.sha256(script).hexdigest()}  install.sh\n".encode()
        return script

    def runner(argv, **kwargs):
        calls.append(argv)
        assert kwargs["env"]["SIMJECTURE_INSTALL_DIR"] == str(tmp_path)
        assert "SIMJECTURE_SOURCE_DIR" not in kwargs["env"]
        assert "SIMJECTURE_RELEASE_BASE" not in kwargs["env"]
        return subprocess.CompletedProcess(argv, 0)

    with pytest.raises(ValueError, match="target version"):
        updates.apply_upgrade(selected, runner=runner, fetcher=assets)
    with pytest.raises(ValueError, match="exact"):
        updates.apply_upgrade(selected, runner=runner, fetcher=assets, confirmed_preview="0.9.6rc2")
    with pytest.raises(ValueError, match="checksum mismatch"):
        updates.apply_upgrade(
            selected,
            confirmed_preview=version,
            runner=runner,
            fetcher=lambda url, *a: b"changed" if url.endswith("install.sh") else assets(url, *a),
        )
    script = b"#!/bin/sh\nSIMJECTURE_VERSION=0.9.6rc2\n"
    with pytest.raises(ValueError, match="selected version"):
        updates.apply_upgrade(selected, confirmed_preview=version, runner=runner, fetcher=assets)
    script = b"#!/bin/sh\nSIMJECTURE_VERSION=0.9.6rc1\n"
    assert not calls
    assert (
        updates.apply_upgrade(selected, confirmed_preview=version, runner=runner, fetcher=assets)
        == 0
    )
    assert len(calls) == 1 and "--no-start" in calls[0] and "--no-system-packages" in calls[0]


def test_git_pulls_the_chosen_tag_even_when_main_has_advanced(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    remote, local = tmp_path / "upstream", tmp_path / "user"
    remote.mkdir()

    def git(*args):
        subprocess.run(
            [
                "git",
                "-C",
                str(remote),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.org",
                *args,
            ],
            capture_output=True,
            check=True,
            timeout=3,
        )

    git("init", "-b", "main")
    for version in ("0.9.4", "0.9.5", "0.9.6rc1", "0.9.6rc2"):
        (remote / "pyproject.toml").write_text(
            f'[project]\nname="simjecture"\nversion="{version}"\n'
        )
        git("add", "pyproject.toml")
        git("commit", "-m", version)
        git("tag", "-a", "v" + version, "-m", version)
        if version == "0.9.4":
            git("clone", "--no-hardlinks", str(remote), str(local))

    info = {"install_method": "git", "install_root": str(local), "latest_version": "0.9.5"}
    assert updates.apply_upgrade(info, capture_output=True) == 0
    assert "0.9.5" in (local / "pyproject.toml").read_text()
    assert (
        updates.apply_upgrade(
            dict(info, latest_version="0.9.6rc1"), confirmed_preview="0.9.6rc1", capture_output=True
        )
        == 0
    )
    assert "0.9.6rc1" in (local / "pyproject.toml").read_text()


@pytest.fixture
def local_releases(tmp_path, monkeypatch):
    items = [release("0.9.6rc1")]
    calls = []
    commands = []
    check, apply = updates.check_for_update, updates.apply_upgrade

    def local_check(**kwargs):
        return check(
            **kwargs,
            current_version="0.9.5",
            fetcher=feed(items, calls=calls),
            package_file=tmp_path / "pkg",
        )

    def runner(argv, **kwargs):
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(updates, "check_for_update", local_check)
    monkeypatch.setattr(updates, "apply_upgrade", lambda *a, **kw: apply(*a, **kw, runner=runner))
    updates.reset_update_job_state()
    try:
        yield items, calls, commands
    finally:
        updates.reset_update_job_state()


def test_cli_preview_is_per_invocation_and_pins_the_package(local_releases, capsys):
    items, calls, commands = local_releases
    assert cli.main(["update", "--yes"]) == 0
    assert calls == [updates.LATEST_RELEASE_API_URL] and not commands
    capsys.readouterr()
    assert cli.main(["update", "--preview", "--check", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert not info["update_available"] and info["preview"]["version"] == "0.9.6rc1"
    assert cli.main(["update", "--check", "--preview"]) == 0
    output = capsys.readouterr().out
    assert "Experimental" in output and "0.9.6rc1" in output and not commands
    assert cli.main(["update", "--preview", "--yes"]) == 0
    assert [cmd[-1] for cmd in commands] == ["simjecture==0.9.6rc1"]
    items.clear()
    assert cli.main(["update", "--preview", "--yes"]) == 0
    assert "No newer experimental" in capsys.readouterr().out
    assert len(commands) == 1
    assert cli.main(["update", "--yes"]) == 0
    assert calls[-1] == updates.LATEST_RELEASE_API_URL and len(commands) == 1


def test_cli_cancel_or_superseded_preview_never_installs(local_releases, monkeypatch, capsys):
    items, _, commands = local_releases
    monkeypatch.setattr(updates.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: "")
    assert cli.main(["update", "--preview"]) == 0
    assert "cancelled" in capsys.readouterr().out

    def changed(prompt):
        assert "experimental v0.9.6rc1" in prompt
        items.append(release("0.9.6rc2"))
        return "yes"

    monkeypatch.setattr("builtins.input", changed)
    assert cli.main(["update", "--preview"]) == 1
    assert "changed" in capsys.readouterr().err
    assert not commands


def test_preview_http_rechecks_exact_confirmation_and_permissions(tmp_path, local_releases):
    items, calls, commands = local_releases
    app = make_web_app(tmp_path)
    endpoint = "/api/workspace/update-apply"
    check = "/api/workspace/update-check"
    payload = {"channel": "preview", "confirm_version": "0.9.6rc1"}
    try:
        with serve_http(app) as base, local_httpx_client(base) as client:
            token = client.get("/api/workspace/bootstrap").json()["control_token"]
            headers = {"X-Simjecture-Token": token}
            assert "preview" not in client.get(check).json()
            assert "preview" not in client.get(check + "?include_preview=0").json()
            assert calls == [updates.LATEST_RELEASE_API_URL] * 2
            info = client.get(check + "?include_preview=1&force=1").json()
            assert info["preview"]["version"] == payload["confirm_version"]
            assert client.post(endpoint, json=payload).status_code == 403
            for invalid in (
                {"channel": "preview"},
                {"channel": "other"},
                {"confirm_version": "0.9.6rc1"},
                dict(payload, confirm_version="0.9.6"),
                dict(payload, confirm_version="0.9.6rc1/extra"),
                dict(payload, confirm_version=["0.9.6rc1"]),
            ):
                assert client.post(endpoint, json=invalid, headers=headers).status_code == 400
            assert updates.get_update_job_status()["state"] == "idle"
            items.append(release("0.9.6rc2"))
            assert client.post(endpoint, json=payload, headers=headers).status_code == 200
            wait_for(lambda: updates.get_update_job_status()["state"] == "failed", seconds=3)
            assert "changed" in updates.get_update_job_status()["error"] and not commands
            payload.update(confirm_version="0.9.6rc2", latest_version="9.9.9", install_method="git")
            assert client.post(endpoint, json=payload, headers=headers).status_code == 200
            wait_for(lambda: updates.get_update_job_status()["state"] == "succeeded", seconds=3)
            assert client.get("/api/workspace/update-status").json()["target_version"] == "0.9.6rc2"
            assert [cmd[-1] for cmd in commands] == ["simjecture==0.9.6rc2"]
    finally:
        app.close()


@pytest.mark.parametrize("hosted", [True, False])
def test_hosted_and_read_only_updates_stay_blocked(tmp_path, local_releases, hosted):
    _, calls, commands = local_releases
    app = make_web_app(tmp_path, allow_mutations=hosted)
    try:
        with serve_http(app) as base, local_httpx_client(base) as client:
            token = client.get("/api/workspace/bootstrap").json()["control_token"]
            if hosted:
                app.workspace.hosted = True
                assert (
                    client.get("/api/workspace/update-check?include_preview=1").status_code == 403
                )
            response = client.post(
                "/api/workspace/update-apply",
                headers={"X-Simjecture-Token": token},
                json={"channel": "preview", "confirm_version": "0.9.6rc1"},
            )
            assert response.status_code == 403
            assert not calls and not commands
    finally:
        app.close()


def test_concurrent_updates_do_not_switch_channels(local_releases):
    _, _, commands = local_releases
    resume = threading.Event()

    def check(**kwargs):
        assert resume.wait(3)
        return updates.check_for_update(**kwargs)

    try:
        for _ in range(2):
            job = updates.start_background_upgrade(confirmed_preview="0.9.6rc1", checker=check)
            assert job["target_version"] == "0.9.6rc1" and job["state"] == "running"
        for other in (None, "0.9.6rc2"):
            with pytest.raises(ValueError, match="different"):
                updates.start_background_upgrade(confirmed_preview=other)
    finally:
        resume.set()
        wait_for(lambda: updates.get_update_job_status()["state"] != "running", seconds=3)
    assert len(commands) == 1
