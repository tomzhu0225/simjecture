"""Provision the cad-fem capability in a managed, isolated Python environment."""

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path


def _has_system_libglu() -> bool:
    try:
        ctypes.CDLL("libGLU.so.1")
        return True
    except OSError:
        return False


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
    if marker.exists() and json.loads(marker.read_text()).get("profile") != "cad-fem":
        parser.error("Runtime belongs to a different installer")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"profile": "cad-fem", "ready": False}))
    started = time.time()
    print("Creating isolated CAD + Multiphysics FEM environment...", flush=True)
    if (
        sys.version_info[:2] in {(3, 11), (3, 12)}
        and Path(sys.base_prefix).is_relative_to("/usr")
        and _has_system_libglu()
        and not (prefix / "conda-meta").exists()
    ):
        venv.EnvBuilder(with_pip=True, symlinks=False).create(prefix)
    else:
        # Uses prepare_runtime.py which provisions Python 3.12 + libglu for headless Gmsh
        prep_cmd = [
            sys.executable,
            str(args.project_root / "scripts/prepare_runtime.py"),
            "cad-fem",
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
        "profile": "cad-fem",
        "version": "1.0",
        "python": subprocess.check_output([python, "--version"], text=True).strip(),
        "packages": packages,
        "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
        "requirements": requirements.read_text(),
        "install_seconds": time.time() - started,
        "scope": "Parametric OpenCASCADE 3D CAD, Gmsh meshing, and 3D multiphysics FEA.",
    }
    (share / "build-record.json").write_text(json.dumps(record, indent=2) + "\n")
    marker.write_text(json.dumps({"profile": "cad-fem", "ready": True}))
    print("Installed. Simjecture will now run cad-fem readiness checks.", flush=True)


if __name__ == "__main__":
    main()
