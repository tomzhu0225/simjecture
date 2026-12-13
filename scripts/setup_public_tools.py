"""Operator-only preparation of curated native runtimes on a hosted node.

Run as the operator, never from a visitor request. Builds in new object
directories and copies existing CUDA binaries without altering research builds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

DEFAULT_TOOLS_ROOT = Path("/opt/simjecture-public/tools")


def _env_path(*names: str, default: Path | None = None) -> Path | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tools-root",
        type=Path,
        default=_env_path("SIMJECTURE_TOOLS_ROOT", default=DEFAULT_TOOLS_ROOT),
        help="Destination directory for deployed public binaries (env: SIMJECTURE_TOOLS_ROOT).",
    )
    parser.add_argument(
        "--flash-root",
        type=Path,
        default=_env_path("SIMJECTURE_FLASH_ROOT", "FLASH_ROOT"),
        help="Path to the FLASH source checkout (env: SIMJECTURE_FLASH_ROOT or FLASH_ROOT).",
    )
    parser.add_argument(
        "--warpx-root",
        type=Path,
        default=_env_path("SIMJECTURE_WARPX_ROOT", "WARPX_ROOT"),
        help="Path to the WarpX source/build tree (env: SIMJECTURE_WARPX_ROOT or WARPX_ROOT).",
    )
    parser.add_argument(
        "--flash-site",
        default=os.environ.get("SIMJECTURE_FLASH_SITE") or os.environ.get("FLASH_SITE") or "",
        help="Optional FLASH -site=<name> profile (env: SIMJECTURE_FLASH_SITE or FLASH_SITE).",
    )
    parser.add_argument(
        "--build-tag",
        default=os.environ.get("SIMJECTURE_BUILD_TAG", "public"),
        help="Build object-directory suffix (env: SIMJECTURE_BUILD_TAG, default: public).",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=int(os.environ.get("SIMJECTURE_BUILD_JOBS", "8")),
        help="Parallel make jobs for FLASH builds (default: 8).",
    )
    return parser


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def build_flash_setup_command(
    flash_root: Path,
    problem: str,
    dimension: str,
    geometry: str,
    solver: str,
    objdir: str,
    flash_site: str = "",
) -> list[str]:
    command = [
        "/usr/bin/python3",
        str(flash_root / "bin/setup.py"),
        problem,
        "-auto",
        "-opt",
        "-" + dimension,
        "+" + geometry,
        "+ug",
        "-nofbs",
        solver,
        "+hdf5typeio",
        "parallelIO=True",
    ]
    if flash_site.strip():
        command.append(f"-site={flash_site.strip()}")
    command.append("-objdir=" + objdir)
    return command


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.flash_root is None:
        raise SystemExit("Missing --flash-root (or SIMJECTURE_FLASH_ROOT / FLASH_ROOT).")
    if args.warpx_root is None:
        raise SystemExit("Missing --warpx-root (or SIMJECTURE_WARPX_ROOT / WARPX_ROOT).")
    tools_root = args.tools_root
    flash_root = args.flash_root
    warpx_root = args.warpx_root
    flash_site = str(args.flash_site or "").strip()
    build_tag = str(args.build_tag or "public").strip() or "public"

    tools_root.mkdir(parents=True, exist_ok=True)
    build_bin = tools_root / "build-bin"
    build_bin.mkdir(exist_ok=True)
    if not (build_bin / "python").exists():
        (build_bin / "python").symlink_to("/usr/bin/python3")
    build_environment = dict(
        os.environ,
        PATH=str(build_bin) + ":" + os.environ["PATH"],
        SETUP_SHORTCUTS=str(flash_root / "bin/setup_shortcuts.txt"),
    )
    records = {}
    for dimension in ("1d", "2d", "rz", "3d"):
        source = warpx_root / f"build/features-cuda/bin/warpx.{dimension}.MPI.CUDA.DP.PDP"
        target = tools_root / f"warpx-{dimension}-cuda"
        if not target.exists():
            shutil.copy2(source, target)
            # Only debug symbols in the NEW deployed copy are removed.
            subprocess.run(["strip", "--strip-debug", str(target)], check=True)
        target.chmod(0o755)
        records[f"warpx-{dimension}-cuda"] = {
            "original": str(source),
            "original_sha256": digest(source),
            "deployed": str(target),
            "sha256": digest(target),
            "source_revision": (
                subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=warpx_root, text=True
                ).strip()
                if (warpx_root / ".git").exists()
                else "Copied source tree; binary identity retained"
            ),
        }
        print("Prepared", target, flush=True)

    for identifier, problem, dimension, geometry, solver in (
        ("flash-1d", "Sod", "1d", "cartesian", "+uhd"),
        ("flash-2d", "magnetoHD/OrszagTang", "2d", "cartesian", "+usm"),
        ("flash-rz", "Sedov", "2d", "cylindrical", "+uhd"),
    ):
        obj = f"Public-{identifier}-{build_tag}"
        target = tools_root / identifier
        command = build_flash_setup_command(
            flash_root,
            problem,
            dimension,
            geometry,
            solver,
            obj,
            flash_site=flash_site,
        )
        started = time.time()
        if not target.exists():
            with (tools_root / (identifier + ".build.log")).open("w") as log:
                subprocess.run(
                    command,
                    cwd=flash_root,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    env=build_environment,
                )
                subprocess.run(
                    ["make", f"-j{max(1, args.jobs)}"],
                    cwd=flash_root / obj,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    env=build_environment,
                )
            shutil.copy2(flash_root / obj / "flash4", target)
            subprocess.run(["strip", "--strip-debug", str(target)], check=True)
        target.chmod(0o755)
        provenance = tools_root / (identifier + "-provenance")
        provenance.mkdir(exist_ok=True)
        for name in ("setup_call", "setup_units", "setup_params", "Makefile.h"):
            shutil.copy2(flash_root / obj / name, provenance / name)
        records[identifier] = {
            "deployed": str(target),
            "sha256": digest(target),
            "application": problem,
            "geometry": geometry,
            "setup": command,
            "build_seconds": time.time() - started,
        }
        print("Built", target, flush=True)
    (tools_root / "build-records.json").write_text(json.dumps(records, indent=2) + "\n")
    for path in tools_root.rglob("*"):
        if path.is_file() and not os.access(path, os.X_OK):
            path.chmod(0o644)


if __name__ == "__main__":
    main()
