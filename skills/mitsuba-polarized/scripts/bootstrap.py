"""Provision the mitsuba-polarized capability in a managed Python environment."""

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import venv
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    if args.source:
        parser.error("This capability uses public packages; --source is not supported")
    prefix = args.prefix.resolve()
    marker = prefix.parent / "install-state" / f"{prefix.name}.json"
    if prefix.exists() and not marker.exists():
        parser.error(f"Refusing to modify unmanaged directory: {prefix}")
    if marker.exists() and json.loads(marker.read_text()).get("profile") != "mitsuba-polarized":
        parser.error("Runtime belongs to a different installer")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"profile": "mitsuba-polarized", "ready": False}))
    started = time.time()
    print("Creating isolated Mitsuba 3 polarized environment…", flush=True)
    if (
        sys.version_info[:2] in {(3, 11), (3, 12)}
        and Path(sys.base_prefix).is_relative_to("/usr")
        and not (prefix / "conda-meta").exists()
    ):
        venv.EnvBuilder(with_pip=True, symlinks=False).create(prefix)
    else:
        prep_cmd = [
            sys.executable,
            str(args.project_root / "scripts/prepare_runtime.py"),
            "mitsuba-polarized",
            str(prefix),
        ]
        if args.repair:
            prep_cmd.append("--repair")
        subprocess.run(prep_cmd, check=True)
    python = str(prefix / "bin/python")
    requirements = Path(__file__).with_name("requirements.txt")
    env = os.environ | {"MPLBACKEND": "Agg"}
    installer = shutil.which("uv")
    command = (
        [installer, "pip", "install", "--python", python, "-r", str(requirements)]
        if installer
        else [
            python,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--retries",
            "3",
            "--timeout",
            "60",
            "-r",
            str(requirements),
        ]
    )
    if args.repair:
        command.append("--force-reinstall")
    subprocess.run(command, env=env, check=True)
    subprocess.run([python, "-m", "pip", "check"], check=True)
    share = prefix / "share"
    share.mkdir(exist_ok=True)
    packages = json.loads(subprocess.check_output([python, "-m", "pip", "list", "--format=json"]))
    freeze = subprocess.check_output([python, "-m", "pip", "freeze"], text=True)
    (share / "installed-requirements.txt").write_text(freeze)
    record = {
        "installer": "simjecture",
        "profile": "mitsuba-polarized",
        "version": "1.0",
        "python": subprocess.check_output([python, "--version"], text=True).strip(),
        "packages": packages,
        "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
        "requirements": requirements.read_text(),
        "install_seconds": time.time() - started,
        "scope": (
            "Differentiable 3D polarized spectral path tracing (CPU LLVM + optional CUDA/OptiX)."
        ),
    }
    (share / "build-record.json").write_text(json.dumps(record, indent=2) + "\n")
    _write_host_descriptor(args.project_root, prefix)
    marker.write_text(json.dumps({"profile": "mitsuba-polarized", "ready": True}))
    print("Installed. Simjecture will now run mitsuba-polarized readiness checks.", flush=True)


def _find_optix_library() -> Path | None:
    """Return a real libnvoptix.so.1 (excluding small WSL loader stubs)."""
    candidates: list[Path] = []
    env_optix = os.environ.get("DRJIT_LIBOPTIX_PATH")
    if env_optix:
        candidates.append(Path(env_optix))
    candidates.extend(
        [
            Path.home() / ".local/lib/nvidia-optix/libnvoptix.so.1",
            Path("/usr/lib/x86_64-linux-gnu/libnvoptix.so.1"),
            Path("/usr/lib64/libnvoptix.so.1"),
            Path("/usr/lib/wsl/lib/libnvoptix.so.1"),
        ]
    )
    for cand in candidates:
        try:
            resolved = cand.resolve()
            # Stock WSL /usr/lib/wsl/lib/libnvoptix.so.1 is a ~10 KB loader stub lacking
            # optixQueryFunctionTable; full driver libraries are tens of megabytes.
            if resolved.is_file() and resolved.stat().st_size > 1_000_000:
                return resolved
        except OSError:
            continue
    return None


def _write_host_descriptor(project_root: Path, prefix: Path) -> None:
    """Generate a host-aware Bubblewrap capability descriptor with GPU/OptiX wiring."""
    capability = "mitsuba-polarized-1.0"
    descriptor = json.loads((project_root / "capabilities" / f"{capability}.json").read_text())
    env: dict[str, str] = {
        "MPLBACKEND": "Agg",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    devices: list[str] = []
    ro_mounts: dict[str, str] = {}
    ld_paths: list[str] = []
    if Path("/dev/dxg").exists():
        devices = ["/dev/dxg"]
        if Path("/usr/lib/wsl/lib/libcuda.so.1").is_file():
            ro_mounts["/opt/acs-dependencies/wsl-lib"] = "/usr/lib/wsl/lib"
            env["DRJIT_LIBCUDA_PATH"] = "/opt/acs-dependencies/wsl-lib/libcuda.so.1"
            ld_paths.append("/opt/acs-dependencies/wsl-lib")
    else:
        devices = [
            str(f) for f in sorted(Path("/dev").glob("nvidia*")) if stat.S_ISCHR(f.stat().st_mode)
        ]
    optix_lib = _find_optix_library() if devices else None
    if optix_lib is not None:
        optix_dir = str(optix_lib.parent)
        if optix_dir == "/usr/lib/wsl/lib":
            env["DRJIT_LIBOPTIX_PATH"] = f"/opt/acs-dependencies/wsl-lib/{optix_lib.name}"
        elif optix_lib.is_relative_to("/usr"):
            env["DRJIT_LIBOPTIX_PATH"] = str(optix_lib)
        else:
            ro_mounts["/opt/acs-dependencies/optix"] = optix_dir
            env["DRJIT_LIBOPTIX_PATH"] = f"/opt/acs-dependencies/optix/{optix_lib.name}"
            ld_paths.append("/opt/acs-dependencies/optix")
    if ld_paths:
        env["LD_LIBRARY_PATH"] = ":".join(ld_paths)
    descriptor.update(runtime_root="..", environment=env)
    if devices:
        descriptor["device_paths"] = devices
    if ro_mounts:
        descriptor["read_only_mounts"] = ro_mounts
    generated = prefix / "capabilities"
    generated.mkdir(exist_ok=True)
    (generated / f"{capability}.json").write_text(json.dumps(descriptor, indent=2) + "\n")


if __name__ == "__main__":
    main()
