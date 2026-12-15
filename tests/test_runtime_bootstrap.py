import hashlib
import io
import json
import subprocess
from pathlib import Path

import pytest

from conjecture_solver import runtime_bootstrap as bootstrap


def test_micromamba_bootstrap_verifies_download_and_reuses_binary(tmp_path, monkeypatch):
    payload = b"fixture binary"
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA", raising=False)
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA_URL", raising=False)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_: None)
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setitem(
        bootstrap.MICROMAMBA_ASSETS, "x86_64", ("linux-64", hashlib.sha256(payload).hexdigest())
    )
    downloads = []

    def download(url, **kwargs):
        downloads.append(url)
        return io.BytesIO(payload)

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", download)
    target = bootstrap.ensure_micromamba(tmp_path / "runtime", dry_run=True)
    assert not (tmp_path / "runtime").exists() and not downloads
    assert bootstrap.ensure_micromamba(tmp_path / "runtime") == target
    assert bootstrap.ensure_micromamba(tmp_path / "runtime") == target
    assert len(downloads) == 1


def test_micromamba_bad_checksum_never_publishes_executable(tmp_path, monkeypatch):
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA", raising=False)
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA_URL", raising=False)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_: None)
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        bootstrap.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"corrupt")
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        bootstrap.ensure_micromamba(tmp_path)
    assert not list((tmp_path / "bootstrap").iterdir())


def test_micromamba_reuses_host_or_override_and_retries_mirror(tmp_path, monkeypatch):
    import urllib.error

    fake_bin = tmp_path / "host-micromamba"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("SIMJECTURE_MICROMAMBA", str(fake_bin))
    assert bootstrap.ensure_micromamba(tmp_path / "rt") == str(fake_bin.resolve())

    monkeypatch.delenv("SIMJECTURE_MICROMAMBA")
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA_URL", raising=False)
    monkeypatch.setattr(
        bootstrap.shutil,
        "which",
        lambda name: str(fake_bin) if name == "micromamba" else None,
    )
    assert bootstrap.ensure_micromamba(tmp_path / "rt") == str(fake_bin)

    payload = b"mirrored micromamba"
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setitem(
        bootstrap.MICROMAMBA_ASSETS, "x86_64", ("linux-64", hashlib.sha256(payload).hexdigest())
    )
    monkeypatch.setenv("SIMJECTURE_MICROMAMBA_URL", "https://mirror.example.edu/mamba/")
    monkeypatch.setattr(bootstrap, "_DOWNLOAD_BACKOFF_SECONDS", 0.0)
    attempts = []

    def flaky(url, **kwargs):
        attempts.append(url)
        if len(attempts) == 1:
            raise urllib.error.URLError("transient reset")
        return io.BytesIO(payload)

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", flaky)
    resolved = bootstrap.ensure_micromamba(tmp_path / "rt")
    assert len(attempts) == 2
    assert attempts[0] == "https://mirror.example.edu/mamba/micromamba-linux-64"
    assert (tmp_path / "rt/bootstrap/micromamba-2.9.0-0-linux-64").samefile(resolved)


def test_dependency_installation_retries_and_then_reuses_completed_environment(
    tmp_path, monkeypatch
):
    prefix = tmp_path / "optab"
    calls = []
    monkeypatch.setattr(bootstrap, "ensure_micromamba", lambda _: "/verified/micromamba")

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, command)
        (prefix / "conda-meta").mkdir(parents=True)
        (prefix / "conda-meta/history").write_text("installed")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        bootstrap.prepare_runtime_environment("optab", prefix)
    bootstrap.prepare_runtime_environment("optab", prefix)
    bootstrap.prepare_runtime_environment("optab", prefix)
    assert len(calls) == 2
    assert "gfortran_linux-64=12" in calls[1]
    assert any(p.startswith("hdf5=") for p in calls[1])


def test_dependency_preparation_preserves_unmanaged_files(tmp_path):
    prefix = tmp_path / "existing"
    prefix.mkdir()
    valuable = prefix / "notes"
    valuable.write_text("keep")
    with pytest.raises(ValueError, match="unmanaged"):
        bootstrap.prepare_runtime_environment("optab", prefix)
    with pytest.raises(ValueError, match="unmanaged"):
        bootstrap.prepare_runtime_environment("optab", prefix, repair=True)
    assert valuable.read_text() == "keep"


def test_qe_mirror_offline_cache_and_repair(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(bootstrap, "ensure_micromamba", lambda _: "/verified/micromamba")
    monkeypatch.setenv(
        "SIMJECTURE_CONDA_FORGE_MIRROR",
        "https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/conda-forge/",
    )
    monkeypatch.delenv("SIMJECTURE_QE_PACKAGE_CACHE", raising=False)
    prefix = tmp_path / "quantum-espresso-7.4"
    captured = []

    def fake_run(command, **kwargs):
        lock_file = Path(command[command.index("--file") + 1])
        captured.append((list(command), lock_file.read_text(encoding="utf-8").splitlines()))
        (prefix / "conda-meta").mkdir(parents=True, exist_ok=True)
        (prefix / "conda-meta/history").write_text("installed", encoding="utf-8")
        (prefix / "stale.txt").write_text("old", encoding="utf-8")

    monkeypatch.setattr(subprocess, "run", fake_run)
    bootstrap.prepare_runtime_environment("quantum-espresso", prefix)
    assert len(captured) == 1
    cmd, lines = captured[0]
    assert cmd[1] == "create"
    assert lines[0] == "@EXPLICIT"
    assert len(lines[1:]) == 90
    assert all(
        ln.startswith("https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/conda-forge/")
        and len(ln.rsplit("#", 1)[1]) == 64
        for ln in lines[1:]
    )
    # Without repair, healthy managed runtime is reused.
    bootstrap.prepare_runtime_environment("quantum-espresso", prefix)
    assert len(captured) == 1
    # With repair=True, managed prefix is cleaned and recreated.
    bootstrap.prepare_runtime_environment("quantum-espresso", prefix, repair=True)
    assert len(captured) == 2
    assert captured[1][0][1] == "create"
    # Offline cache rewrites to file:// URIs and passes --offline.
    cache = tmp_path / "offline-cache"
    for row in lines[1:]:
        rel = row.split("/conda-forge/", 1)[1].split("#", 1)[0]
        pkg = cache / rel
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_bytes(b"pkg")
    monkeypatch.setenv("SIMJECTURE_QE_PACKAGE_CACHE", str(cache))
    bootstrap.prepare_runtime_environment("quantum-espresso", prefix, repair=True)
    assert "--offline" in captured[2][0]
    assert all(
        ln.startswith("file://") and len(ln.rsplit("#", 1)[1]) == 64 for ln in captured[2][1][1:]
    )


def test_cuda_registration_tracks_nested_active_native_library(tmp_path, monkeypatch):
    import json
    import runpy
    import sys
    from pathlib import Path

    from conjecture_solver.mvp_skills import MVPCapabilityInstallation

    repo = Path(__file__).parents[1]
    runtime = tmp_path / ".runtime/warpx-cuda-openpmd"
    package = runtime / "lib/python3.12/site-packages/pywarpx"
    nested = package / "site-packages/pywarpx/warpx_pybind_2d.so"
    for p, value in [
        (runtime / "bin/python", b"fixture interpreter"),
        (runtime / "share/build-record.json", b"{}"),
        (runtime / "conda-meta/history", b"fixture dependencies"),
        (package / "__init__.py", b""),
        (package / "libamrex.so", b"fixture amrex"),
        (nested, b"active solver version one"),
    ]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(value)
    (runtime / "bin/python").chmod(0o755)
    for name in ("cuda-toolkit-12.4", "warpx-cuda-openpmd-deps"):
        (tmp_path / ".runtime" / name).mkdir()
    (tmp_path / "capabilities").mkdir()
    template = "warpx-cuda-openpmd-26.12.json"
    (tmp_path / "capabilities" / template).write_bytes(
        (repo / "capabilities" / template).read_bytes()
    )
    exists = Path.exists

    def device_exists(path):
        if str(path).startswith("/dev/"):
            return str(path) == "/dev/nvidia0"
        return exists(path)

    monkeypatch.setattr(Path, "exists", device_exists)
    monkeypatch.setattr(sys, "argv", ["register_cuda_runtime.py", str(tmp_path)])
    runpy.run_path(str(repo / "scripts/register_cuda_runtime.py"), run_name="__main__")
    descriptor = runtime / "capabilities" / template
    config = json.loads(descriptor.read_text())
    assert str(nested.relative_to(runtime)) in config["identity_files"]
    installed = MVPCapabilityInstallation.read(descriptor)
    nested.write_bytes(b"active solver changed while metadata stayed the same")
    with pytest.raises(RuntimeError, match="changed after campaign discovery"):
        installed.assert_runtime_identity()
    assert MVPCapabilityInstallation.read(descriptor).contract_hash != installed.contract_hash


def test_flash_bootstrap_uses_bwrap_shell_and_runtime_repair() -> None:
    repo = Path(__file__).resolve().parents[1]
    script = (repo / "skills/flash-mhd/scripts/bootstrap_flash.sh").read_text(encoding="utf-8")
    assert "#!/usr/bin/sh" in script
    assert "#!/bin/sh" not in script
    assert "runtime_repair=1" in script


def test_warpx_cuda_python_pins_pydantic_picmi_and_openpmd() -> None:
    from conjecture_solver.runtime_bootstrap import RUNTIME_PACKAGES

    cuda_pkgs = RUNTIME_PACKAGES["cuda-python"]
    assert "picmistandard=0.35.0" in cuda_pkgs
    assert "openpmd-api=0.17.1" in cuda_pkgs


def test_mitsuba_bootstrap_generates_gpu_capability_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    repo = Path(__file__).resolve().parents[1]
    mod_path = repo / "skills/mitsuba-polarized/scripts/bootstrap.py"
    spec = importlib.util.spec_from_file_location("mitsuba_bootstrap", mod_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    proj = tmp_path / "proj"
    (proj / "capabilities").mkdir(parents=True)
    (proj / "capabilities/mitsuba-polarized-1.0.json").write_bytes(
        (repo / "capabilities/mitsuba-polarized-1.0.json").read_bytes()
    )
    prefix = proj / ".runtime/mitsuba-polarized-1.0"
    prefix.mkdir(parents=True)
    fake_optix_dir = tmp_path / "optix"
    fake_optix_dir.mkdir()
    fake_optix = fake_optix_dir / "libnvoptix.so.1"
    fake_optix.write_bytes(b"\x00" * 1_100_000)

    monkeypatch.setenv("DRJIT_LIBOPTIX_PATH", str(fake_optix))
    real_exists = Path.exists
    real_is_file = Path.is_file

    def fake_exists(p: Path) -> bool:
        if str(p) == "/dev/dxg":
            return True
        return real_exists(p)

    def fake_is_file(p: Path) -> bool:
        if str(p) == "/usr/lib/wsl/lib/libcuda.so.1":
            return True
        return real_is_file(p)

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(Path, "is_file", fake_is_file)
    mod._write_host_descriptor(proj, prefix)

    generated = prefix / "capabilities/mitsuba-polarized-1.0.json"
    data = json.loads(generated.read_text(encoding="utf-8"))
    assert data["device_paths"] == ["/dev/dxg"]
    env = data["environment"]
    assert env["DRJIT_LIBCUDA_PATH"] == "/opt/acs-dependencies/wsl-lib/libcuda.so.1"
    assert env["DRJIT_LIBOPTIX_PATH"] == "/opt/acs-dependencies/optix/libnvoptix.so.1"
    assert "/opt/acs-dependencies/optix" in data["read_only_mounts"]
    assert "/opt/acs-dependencies/wsl-lib" in data["read_only_mounts"]
