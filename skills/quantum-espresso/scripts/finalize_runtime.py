"""Record an isolated QE install (managed or external HPC); leave other envs unchanged."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIRED_BINARIES = ("pw.x", "dos.x", "bands.x", "projwfc.x")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _detect_libxc(pw_binary: Path, conda_packages: list[dict]) -> bool:
    if any(str(pkg.get("name", "")).lower().startswith("libxc") for pkg in conda_packages):
        return True
    try:
        with pw_binary.open("rb") as stream:
            magic = stream.read(4)
    except OSError:
        return False
    if magic != b"\x7fELF" or not shutil.which("ldd"):
        return False
    try:
        res = subprocess.run(
            ["ldd", str(pw_binary)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "libxc" in (res.stdout + res.stderr).lower()


def _probe_pw(
    pw_binary: Path,
    work_parent: Path,
    *,
    env: dict[str, str],
    allow_any_7x: bool,
) -> tuple[str, int, str]:
    with tempfile.TemporaryDirectory(prefix="qe-startup-", dir=work_parent) as temporary:
        result = subprocess.run(
            [str(pw_binary)],
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            cwd=temporary,
            env=env,
        )
    probe_text = result.stdout + result.stderr
    pattern = (
        r"\bPWSCF\s+v\.(7\.\d+(?:\.\d+)?)(?=\s|$)"
        if allow_any_7x
        else r"\bPWSCF\s+v\.(7\.4)(?=\s|$)"
    )
    version_match = re.search(pattern, result.stdout)
    if not (
        result.returncode == 1
        and version_match is not None
        and "Error in routine  read_namelists" in probe_text
        and "could not find namelist &control" in probe_text
    ):
        raise SystemExit(f"QE startup probe failed (rc={result.returncode}): {probe_text}")
    return version_match.group(1), result.returncode, probe_text


def _copy_regular_executable(src: Path, dst: Path) -> None:
    dst.unlink(missing_ok=True)
    shutil.copy2(src, dst, follow_symlinks=True)
    dst.chmod(dst.stat().st_mode | 0o755)


def _check_disk(prefix: Path, *, external: bool) -> None:
    target = prefix
    while not target.exists():
        target = target.parent
    if shutil.which("findmnt"):
        fs = subprocess.check_output(
            ["findmnt", "-n", "-o", "FSTYPE", "-T", str(target)], text=True, timeout=10
        ).strip()
        if fs in {"9p", "drvfs"}:
            raise SystemExit(
                f"QE requires a Linux-native runtime filesystem (detected {fs}); "
                'run \'bash skills/quantum-espresso/scripts/deploy.sh --project-root "$PWD"\' '
                "or choose a Linux-native WSL path backed by sufficient Windows disk space."
            )
    if external:
        required = 256 * 1024**2
    else:
        required = (1 if (prefix / "conda-meta/history").is_file() else 3) * 1024**3
    free = shutil.disk_usage(target).free
    if free < required:
        raise SystemExit(f"Insufficient disk: {free} bytes free; need {required} at {target}")
def _register_external(prefix: Path, source_path: Path, *, repair: bool) -> None:
    source = source_path.expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"External QE directory does not exist: {source}")
    if source == prefix or source.is_relative_to(prefix) or prefix.is_relative_to(source):
        raise SystemExit("External QE source and runtime prefix must be separate directories")
    candidate_bin = source / "bin"
    source_bin = (
        candidate_bin
        if candidate_bin.is_dir() and any((candidate_bin / n).exists() for n in REQUIRED_BINARIES)
        else source
    )
    missing = [
        name
        for name in REQUIRED_BINARIES
        if not ((source_bin / name).is_file() and os.access(source_bin / name, os.X_OK))
    ]
    if missing:
        raise SystemExit(
            f"External QE directory {source_bin} is missing executable(s): {', '.join(missing)}"
        )
    marker = prefix.parent / "install-state" / f"{prefix.name}.json"
    record_path = prefix / "share/build-record.json"
    managed = marker.is_file() or record_path.is_file()
    if prefix.exists() and not managed:
        raise SystemExit(f"Refusing to replace unmanaged directory {prefix}")
    for meta in (marker, record_path):
        if meta.is_file():
            existing_profile = json.loads(meta.read_text(encoding="utf-8")).get("profile")
            if existing_profile and existing_profile != "quantum-espresso":
                raise SystemExit(f"Runtime at {prefix} belongs to another tool")
    probe_env = os.environ.copy() | {"OMPI_MCA_btl": "self,tcp", "OMPI_MCA_pml": "ob1"}
    if (source / "share/openmpi").is_dir():
        probe_env["OPAL_PREFIX"] = str(source)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    detected_version, _, _ = _probe_pw(
        source_bin / "pw.x", prefix.parent, env=probe_env, allow_any_7x=True
    )
    has_libxc = _detect_libxc(source_bin / "pw.x", [])
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "profile": "quantum-espresso",
                "mode": "external",
                "source_bin": str(source_bin),
                "ready": False,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if prefix.exists():
        # Cleanly replace prior managed prefix (prevents managed->external hybrid stale files).
        shutil.rmtree(prefix)
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    (prefix / "share").mkdir(parents=True, exist_ok=True)
    binaries = {}
    for name in REQUIRED_BINARIES:
        dst = prefix / "bin" / name
        _copy_regular_executable(source_bin / name, dst)
        binaries[name] = _sha256(dst)
    orterun_dst = prefix / "bin/orterun"
    mpi_launcher: str | None = None
    for candidate, kind in (
        (source_bin / "orterun", "external-orterun"),
        (source_bin / "mpirun", "external-mpirun"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            _copy_regular_executable(candidate, orterun_dst)
            mpi_launcher = kind
            break
    if mpi_launcher is None:
        host_orterun = shutil.which("orterun")
        if host_orterun:
            _copy_regular_executable(Path(host_orterun), orterun_dst)
            mpi_launcher = "host-orterun"
        else:
            orterun_dst.unlink(missing_ok=True)
            orterun_dst.write_text(
                "#!/bin/sh\n"
                "echo 'External QE was registered without orterun/mpirun; "
                "use single-rank execution or reinstall with an MPI launcher.' >&2\n"
                "exit 127\n",
                encoding="utf-8",
            )
            orterun_dst.chmod(0o755)
    binaries["orterun"] = _sha256(orterun_dst)
    python_dst = prefix / "bin/python"
    python_dst.unlink(missing_ok=True)
    quoted_py = shlex.quote(sys.executable)
    python_dst.write_text(
        f"#!/bin/sh\nif [ -x {quoted_py} ]; then\n  exec {quoted_py} \"$@\"\nfi\n"
        'exec /usr/bin/python3 "$@"\n',
        encoding="utf-8",
    )
    python_dst.chmod(0o755)
    # Post-copy probe on installed prefix/bin/pw.x before publishing build-record or ready=True.
    post_env = os.environ.copy() | {"OMPI_MCA_btl": "self,tcp", "OMPI_MCA_pml": "ob1"}
    if (prefix / "share/openmpi").is_dir():
        post_env["OPAL_PREFIX"] = str(prefix)
    post_version, post_rc, post_text = _probe_pw(
        prefix / "bin/pw.x", prefix.parent, env=post_env, allow_any_7x=True
    )
    if post_version != detected_version:
        raise SystemExit(
            f"Installed QE version mismatch after copy: {post_version} != {detected_version}"
        )
    record = {
        "profile": "quantum-espresso",
        "registration_mode": "external",
        "source_bin": str(source_bin),
        "version": detected_version,
        "libxc": has_libxc,
        "mpi_launcher": mpi_launcher,
        "executable_sha256": binaries,
        "availability_probe": {"returncode": post_rc, "output": post_text},
        "conda_packages": [],
    }
    record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    marker.write_text(
        json.dumps(
            {
                "profile": "quantum-espresso",
                "mode": "external",
                "source_bin": str(source_bin),
                "version": detected_version,
                "ready": True,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _finalize_managed(prefix: Path) -> None:
    binaries = {}
    for name in REQUIRED_BINARIES:
        path = prefix / "bin" / name
        if not path.is_file():
            raise SystemExit(f"Missing QE executable: {path}")
        binaries[name] = _sha256(path)
    orterun = prefix / "bin/orterun"
    if orterun.is_file():
        binaries["orterun"] = _sha256(orterun)
    # QE 7.4 does not implement -h: use a bounded EOF startup probe and
    # require its exact missing-input diagnostic, rather than accepting arbitrary rc=1.
    probe_env = os.environ.copy() | {
        "OPAL_PREFIX": str(prefix),
        "OMPI_MCA_btl": "self,tcp",
        "OMPI_MCA_pml": "ob1",
    }
    version, rc, probe_text = _probe_pw(
        prefix / "bin/pw.x", prefix.parent, env=probe_env, allow_any_7x=False
    )
    packages = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((prefix / "conda-meta").glob("*.json"))
    ]
    record = {
        "profile": "quantum-espresso",
        "registration_mode": "managed",
        "version": version,
        "libxc": _detect_libxc(prefix / "bin/pw.x", packages),
        "executable_sha256": binaries,
        "availability_probe": {"returncode": rc, "output": probe_text},
        "conda_packages": [
            {k: p.get(k) for k in ("name", "version", "build", "sha256", "url")} for p in packages
        ],
    }
    (prefix / "share").mkdir(exist_ok=True)
    (prefix / "share/build-record.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-disk", action="store_true")
    parser.add_argument("--external-qe", type=Path)
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("prefix", type=Path)
    args = parser.parse_args()
    prefix = args.prefix.resolve()
    if args.check_disk:
        _check_disk(prefix, external=args.external_qe is not None)
        raise SystemExit(0)
    if args.external_qe is not None:
        _register_external(prefix, args.external_qe, repair=args.repair)
        return
    _finalize_managed(prefix)


if __name__ in {"__main__", "<run_path>"}:
    main()
