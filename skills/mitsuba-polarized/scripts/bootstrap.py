"""Provision the mitsuba-polarized capability in a managed Python environment."""

import argparse
import hashlib
import json
import os
import shutil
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
    if sys.version_info[:2] in {(3, 11), (3, 12)} and not (prefix / "conda-meta").exists():
        venv.EnvBuilder(with_pip=True, symlinks=False).create(prefix)
    else:
        subprocess.run(
            [
                sys.executable,
                str(args.project_root / "scripts/prepare_runtime.py"),
                "mitsuba-polarized",
                str(prefix),
            ],
            check=True,
        )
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
    marker.write_text(json.dumps({"profile": "mitsuba-polarized", "ready": True}))
    print("Installed. Simjecture will now run mitsuba-polarized readiness checks.", flush=True)


if __name__ == "__main__":
    main()
