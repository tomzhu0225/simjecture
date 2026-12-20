"""Checksummed, project-local bootstrap for optional runtime provisioning."""

import hashlib
import http.client
import os
import platform
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

from .fs_atomic import atomic_write_text

MICROMAMBA_VERSION = "2.9.0-0"
# Official mamba-org/micromamba-releases GitHub release asset digests.
MICROMAMBA_ASSETS = {
    "x86_64": ("linux-64", "366cd9cd8be14df1ab8ed50352a82111082a36686b2d389fdb79a92c3fafb3e3"),
    "aarch64": (
        "linux-aarch64",
        "9f93b974adcb4d166996af969b6cd371287d1a3e52733704727884d9b74cb7a7",
    ),
}
CONDA_FORGE_PREFIX = "https://conda.anaconda.org/conda-forge/"
_DOWNLOAD_RETRIES = 3
_DOWNLOAD_BACKOFF_SECONDS = 0.5


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_MICROMAMBA_BYTES = 64 * 1024**2


def _has_control_or_whitespace(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 for ch in value)


def _sha256_regular_file(path: Path, *, max_bytes: int) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    if path.stat().st_size > max_bytes:
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_micromamba_url(asset: str) -> str:
    override = os.environ.get("SIMJECTURE_MICROMAMBA_URL", "").strip()
    if not override:
        return (
            "https://github.com/mamba-org/micromamba-releases/releases/download/"
            f"{MICROMAMBA_VERSION}/micromamba-{asset}"
        )
    if _has_control_or_whitespace(override) or not override.startswith(
        ("https://", "http://", "file://")
    ):
        raise ValueError("SIMJECTURE_MICROMAMBA_URL must use https://, http://, or file://")
    return f"{override}micromamba-{asset}" if override.endswith("/") else override


def ensure_micromamba(runtime_root: Path, *, dry_run=False) -> str:
    override = os.environ.get("SIMJECTURE_MICROMAMBA", "").strip()
    if override:
        candidate = Path(override)
        resolved = (
            str(candidate.resolve())
            if candidate.is_file() and os.access(candidate, os.X_OK)
            else shutil.which(override)
        )
        if not resolved:
            raise ValueError(f"Configured SIMJECTURE_MICROMAMBA is not executable: {override}")
        return resolved
    url_override = os.environ.get("SIMJECTURE_MICROMAMBA_URL", "").strip()
    if not url_override:
        existing = shutil.which("micromamba")
        if existing:
            return existing
    if platform.system() != "Linux" or platform.machine() not in MICROMAMBA_ASSETS:
        raise ValueError(
            "Automatic Micromamba setup supports Linux x86_64 and aarch64; "
            "supply an environment manager on this platform."
        )
    asset, checksum = MICROMAMBA_ASSETS[platform.machine()]
    target = runtime_root / "bootstrap" / f"micromamba-{MICROMAMBA_VERSION}-{asset}"
    if dry_run:
        return str(target)
    if _sha256_regular_file(target, max_bytes=_MAX_MICROMAMBA_BYTES) == checksum:
        target.chmod(0o755)
        return str(target)
    url = _resolve_micromamba_url(asset)
    print(f"Preparing package manager: downloading Micromamba {MICROMAMBA_VERSION}…", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for attempt in range(1, _DOWNLOAD_RETRIES + 1):
        temporary = None
        try:
            digest = hashlib.sha256()
            with (
                urllib.request.urlopen(url, timeout=90) as response,
                tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output,
            ):
                if url.startswith(("https://", "http://")) and hasattr(response, "geturl"):
                    final_url = str(response.geturl())
                    if not final_url.startswith(("https://", "http://")):
                        raise ValueError("Micromamba download redirected to an unsupported scheme")
                temporary = Path(output.name)
                size = 0
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > _MAX_MICROMAMBA_BYTES:
                        raise ValueError("Micromamba download exceeded 64 MiB")
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != checksum:
                raise ValueError(
                    "Micromamba checksum mismatch; the downloaded binary was not executed"
                )
            temporary.chmod(0o755)
            os.replace(temporary, target)
            temporary = None
            print("Package manager verified.", flush=True)
            return str(target)
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
            last_error = error
            if attempt < _DOWNLOAD_RETRIES:
                time.sleep(_DOWNLOAD_BACKOFF_SECONDS * (2 ** (attempt - 1)))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    raise RuntimeError(
        f"Failed to download Micromamba from {url} after {_DOWNLOAD_RETRIES} attempts: {last_error}"
    ) from last_error


# Package files are shared through Micromamba's cache; separate environments
# retain independent ABI constraints without downloading identical packages twice.
RUNTIME_PACKAGES = {
    "quantum-espresso": [
        "python=3.11",
        "qe=7.4=hac89879_0",
        "numpy=2.2",
        "matplotlib-base=3.10",
    ],
    "freecad": ["python=3.12", "freecad=1.1.3"],
    "gmsh": ["python=3.12", "pip", "libglu=9.0.3"],
    "warp-lbm": ["python=3.12", "pip"],
    "iter-pack": ["python=3.12", "pip", "git"],
    "optics-prt": ["python=3.12", "pip"],
    "mitsuba-polarized": ["python=3.12", "pip"],
    "mujoco-mbd": ["python=3.12", "pip"],
    "cad-fem": ["python=3.12", "pip", "libglu=9.0.3"],
    "cuda-toolkit": [
        "cuda-nvcc=12.4",
        "cuda-cudart-dev=12.4",
        "libcublas-dev=12.4",
        "libcurand-dev=10.3.5.147",
        "libcusparse-dev=12.3.1.170",
        "cuda-profiler-api=12.4",
        "cuda-nvtx-dev=12.4",
        "gcc_linux-64=12.4",
        "gxx_linux-64=12.4",
    ],
    "cuda-io": ["hdf5=1.14.6=nompi_*", "cmake", "ninja", "make", "pkg-config"],
    "cuda-python": [
        "python=3.12",
        "cupy",
        "cuda-version=12.4",
        "pip",
        "git",
        "setuptools",
        "wheel",
        "packaging",
        "picmistandard=0.35.0",
        "periodictable",
        "openpmd-api=0.17.1",
        "matplotlib-base",
        "numpy",
    ],
    "singularity-eos": ["python=3.11", "git", "gxx_linux-64=12", "make"],
    "m-aneos": ["python=3.11", "git", "gfortran_linux-64=12", "make"],
    "feos": ["python=3.11", "gxx_linux-64=12", "make"],
    "material-eos": ["python=3.11", "numpy=2.2", "scipy=1.15", "gxx_linux-64=12", "make"],
    "fac": [
        "python=3.11", "git", "make", "gcc_linux-64=12", "gfortran_linux-64=12",
        "numpy", "scipy",
    ],
    "optab": [
        "python=3.11",
        "pip",
        "git",
        "make",
        "gfortran_linux-64=12",
        "hdf5=1.14.*=mpi_openmpi_*",
        "openmpi",
        "numpy<2",
        "h5py",
        "requests",
        "wget",
        "curl",
        "tqdm",
    ],
    "atomec": [
        "python=3.10",
        "pip",
        "git",
        "libxc=6.2.2",
        "pylibxc=6.2.2",
        "numpy=1.26",
        "scipy=1.11",
        "pandas<2",
        "sqlalchemy<2",
    ],
    "flash": [
        "python=3.11",
        "pip",
        "git",
        "make",
        "gfortran_linux-64=12",
        "gcc_linux-64=12",
        "hdf5=1.14.*=mpi_openmpi_*",
        "openmpi",
        "numpy<2",
        "h5py",
    ],
}


def _rewrite_explicit_lock(
    lines: list[str], *, mirror: str = "", cache_dir: Path | None = None
) -> list[str]:
    rewritten: list[str] = []
    missing: list[str] = []
    mirror_base = mirror.rstrip("/")
    if mirror_base and (
        _has_control_or_whitespace(mirror_base)
        or not mirror_base.startswith(("https://", "http://", "file://"))
    ):
        raise ValueError("SIMJECTURE_CONDA_FORGE_MIRROR must use https://, http://, or file://")
    resolved_cache = cache_dir.resolve() if cache_dir is not None else None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line == "@EXPLICIT":
            rewritten.append(line)
            continue
        url_part, sep, expected_hash = line.rpartition("#")
        if sep != "#" or not _SHA256_RE.fullmatch(expected_hash):
            raise ValueError(f"Malformed explicit lockfile entry (missing SHA256): {line}")
        if not url_part.startswith(CONDA_FORGE_PREFIX):
            rewritten.append(line)
            continue
        rel = url_part[len(CONDA_FORGE_PREFIX) :]
        rel_path = PurePosixPath(rel)
        if (
            not rel
            or _has_control_or_whitespace(rel)
            or rel_path.is_absolute()
            or ".." in rel_path.parts
            or "." in rel_path.parts
            or "\\" in rel
        ):
            raise ValueError(f"Malformed explicit lockfile relative package path: {line}")
        if cache_dir is not None and resolved_cache is not None:
            candidates = (cache_dir / rel, cache_dir / rel_path.name)
            found: Path | None = None
            for candidate in candidates:
                if not candidate.is_file():
                    continue
                resolved = candidate.resolve()
                if not resolved.is_relative_to(resolved_cache):
                    raise ValueError(f"Offline cache package escapes cache directory: {rel}")
                found = resolved
                break
            if found is None:
                missing.append(rel)
            else:
                rewritten.append(f"{found.as_uri()}#{expected_hash}")
        elif mirror_base:
            rewritten.append(f"{mirror_base}/{rel}#{expected_hash}")
        else:
            rewritten.append(line)
    if missing:
        sample = ", ".join(missing[:5])
        raise ValueError(
            f"Offline QE package cache {cache_dir} is missing {len(missing)} locked "
            f"package(s): {sample}"
        )
    return rewritten


def prepare_runtime_environment(profile: str, prefix: Path, *, repair: bool = False) -> None:
    import json
    import subprocess

    if profile not in RUNTIME_PACKAGES:
        raise ValueError(f"Unknown runtime profile: {profile!r}")
    if prefix.is_symlink():
        raise ValueError(f"Refusing to manage symlink runtime prefix {prefix}")
    packages = RUNTIME_PACKAGES[profile]
    # First qualified QE dependency set, including exact upstream artifact hashes.
    resource = "quantum-espresso/references/linux64.lock"
    runtime_lock = Path(__file__).resolve().parents[2] / "skills" / resource
    if not runtime_lock.is_file():
        runtime_lock = Path(__file__).resolve().parent / "builtin_skills" / resource
    raw_lock = ""
    if profile == "quantum-espresso":
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise ValueError("Automated Quantum ESPRESSO setup supports Linux x86_64 only.")
        raw_lock = runtime_lock.read_text(encoding="utf-8")
        packages = raw_lock.replace("\r\n", "\n").splitlines()
    marker = prefix.parent / "install-state" / f"{prefix.name}.json"
    build_record_path = prefix / "share/build-record.json"
    managed = marker.is_file() or build_record_path.is_file()
    if prefix.exists() and not managed:
        raise ValueError(f"Refusing to replace unmanaged directory {prefix}")
    if marker.is_file():
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"Corrupt runtime install marker at {marker}: {error}") from error
        if not isinstance(record, dict) or record.get("profile") != profile:
            raise ValueError(f"Runtime at {prefix} belongs to another tool")
        if (
            not repair
            and record.get("ready")
            and record.get("packages") == packages
            and (prefix / "conda-meta/history").is_file()
        ):
            print(f"Reusing managed {profile} dependencies at {prefix}", flush=True)
            return
    elif build_record_path.is_file():
        try:
            record = json.loads(build_record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(
                f"Corrupt runtime build record at {build_record_path}: {error}"
            ) from error
        if isinstance(record, dict) and record.get("profile") and record.get("profile") != profile:
            raise ValueError(f"Runtime at {prefix} belongs to another tool")
    if repair and prefix.exists():
        print(f"Repairing managed {profile} dependencies at {prefix}…", flush=True)
        shutil.rmtree(prefix)
    manager = ensure_micromamba(prefix.parent)
    atomic_write_text(
        marker,
        json.dumps({"profile": profile, "packages": packages}, indent=2),
        fsync=False,
    )
    environment = os.environ.copy()
    environment["MAMBA_ROOT_PREFIX"] = str(prefix.parent / "package-cache")
    mirror = os.environ.get("SIMJECTURE_CONDA_FORGE_MIRROR", "").strip()
    cache_env = os.environ.get("SIMJECTURE_QE_PACKAGE_CACHE", "").strip()
    cache_dir: Path | None = None
    if profile == "quantum-espresso" and cache_env:
        cache_dir = Path(cache_env).expanduser().resolve()
        if not cache_dir.is_dir():
            raise ValueError(f"SIMJECTURE_QE_PACKAGE_CACHE directory does not exist: {cache_env}")
    channel = mirror.rstrip("/") if mirror else "conda-forge"
    if mirror and (
        _has_control_or_whitespace(channel)
        or not channel.startswith(("https://", "http://", "file://"))
    ):
        raise ValueError("SIMJECTURE_CONDA_FORGE_MIRROR must use https://, http://, or file://")
    temp_lock: Path | None = None
    lock_arg = runtime_lock
    try:
        if profile == "quantum-espresso" and (mirror or cache_dir is not None or "\r" in raw_lock):
            rewritten = _rewrite_explicit_lock(packages, mirror=mirror, cache_dir=cache_dir)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                suffix=".lock",
                dir=marker.parent,
                delete=False,
            ) as handle:
                handle.write("\n".join(rewritten) + "\n")
                temp_lock = Path(handle.name)
            lock_arg = temp_lock
        print(f"Installing {profile} prerequisites into {prefix}…", flush=True)
        command = [
            manager,
            "install" if (prefix / "conda-meta/history").exists() else "create",
            "--yes",
            "--prefix",
            str(prefix),
            "--override-channels",
            "--channel",
            channel,
            "--strict-channel-priority",
            *(["--offline"] if cache_dir is not None else []),
            *(["--file", str(lock_arg)] if profile == "quantum-espresso" else packages),
        ]
        subprocess.run(command, env=environment, cwd=prefix.parent, check=True)
    finally:
        if temp_lock is not None:
            temp_lock.unlink(missing_ok=True)
    atomic_write_text(
        marker,
        json.dumps({"profile": profile, "packages": packages, "ready": True}, indent=2),
        fsync=False,
    )
