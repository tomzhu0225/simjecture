"""Host-owned, parameterized native examples; never executes user/model code.

This module is frozen into each experiment so the diagnostic implementation is
reviewable. The operator registry pins binaries and templates by SHA-256.
"""

import errno
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any

OUTPUTS = ("result.json", "evolution.png", "raw-output.zip", "provenance.json")

_CACHE_LOCK = threading.Lock()
_MAX_DIGEST_CACHE = 512
_DIGEST_CACHE: OrderedDict[tuple[str, int, int, int], str] = OrderedDict()
_MAX_JSON_CACHE = 64
_JSON_CACHE: OrderedDict[str, tuple[tuple[int, int, int], Any]] = OrderedDict()
_MAX_REGISTRY_CACHE = 32
_REGISTRY_CACHE: OrderedDict[
    tuple[str, tuple[int, int, int] | None, str, tuple[int, int, int] | None],
    list[dict[str, Any]],
] = OrderedDict()


def _read_json_cached(
    path: Path, *, missing_ok: bool = False
) -> tuple[tuple[int, int, int] | None, Any]:
    try:
        st = path.stat()
    except FileNotFoundError:
        if missing_ok:
            return None, {}
        raise
    sig = (st.st_ino, st.st_mtime_ns, st.st_size)
    key = str(path)
    with _CACHE_LOCK:
        cached = _JSON_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            _JSON_CACHE.move_to_end(key)
            return sig, cached[1]
    parsed = json.loads(path.read_text())
    with _CACHE_LOCK:
        _JSON_CACHE[key] = (sig, parsed)
        _JSON_CACHE.move_to_end(key)
        while len(_JSON_CACHE) > _MAX_JSON_CACHE:
            _JSON_CACHE.popitem(last=False)
    return sig, parsed


def digest(path):
    target = Path(path)
    key: tuple[str, int, int, int] | None
    try:
        st = target.stat()
        key = (str(target.resolve()), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None:
        with _CACHE_LOCK:
            cached = _DIGEST_CACHE.get(key)
            if cached is not None:
                _DIGEST_CACHE.move_to_end(key)
                return cached
    value = hashlib.sha256()
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    result = value.hexdigest()
    if key is not None:
        with _CACHE_LOCK:
            _DIGEST_CACHE[key] = result
            _DIGEST_CACHE.move_to_end(key)
            while len(_DIGEST_CACHE) > _MAX_DIGEST_CACHE:
                _DIGEST_CACHE.popitem(last=False)
    return result


def _configured_gpus(config: Any) -> list[str]:
    if not isinstance(config, dict):
        return []
    raw = config.get("gpus")
    if raw is None:
        raw = config.get("gpu_ids")
    if not isinstance(raw, list):
        return []
    gpus = [str(item).strip() for item in raw if str(item).strip() != ""]
    return list(dict.fromkeys(gpus))


def _copy_entry(entry: dict[str, Any]) -> dict[str, Any]:
    copied = dict(entry)
    if isinstance(copied.get("gpus"), list):
        copied["gpus"] = list(copied["gpus"])
    return copied


def registry(root):
    root_path = Path(root).resolve()
    settings_sig, config = _read_json_cached(root_path / "settings.json", missing_ok=True)
    path = config.get("tools_registry")
    if not path:
        return []
    reg_path = Path(path)
    reg_sig, value = _read_json_cached(reg_path, missing_ok=False)
    cache_key = (str(root_path), settings_sig, str(reg_path), reg_sig)
    with _CACHE_LOCK:
        cached = _REGISTRY_CACHE.get(cache_key)
        if cached is not None:
            _REGISTRY_CACHE.move_to_end(cache_key)
            return [_copy_entry(entry) for entry in cached]
    default_gpu_lock = str(root_path / "gpu.lock")
    default_warp_cache = str(root_path / ".cache" / "warp")
    configured_gpus = _configured_gpus(config)
    defaults: dict[str, Any] = {
        "gpu_lock": default_gpu_lock,
        "warp_cache_path": default_warp_cache,
    }
    if configured_gpus:
        defaults["gpus"] = configured_gpus
    entries = [
        {**defaults, **entry}
        for entry in value["tools"]
        if entry.get("qualified") is True
        and (not entry.get("runtime_only") or config.get("executor_qualified") is True)
    ]
    with _CACHE_LOCK:
        _REGISTRY_CACHE[cache_key] = entries
        _REGISTRY_CACHE.move_to_end(cache_key)
        while len(_REGISTRY_CACHE) > _MAX_REGISTRY_CACHE:
            _REGISTRY_CACHE.popitem(last=False)
    return [_copy_entry(entry) for entry in entries]


def validate(entry, parameters):
    """A small numerical schema, no paths, expressions, arguments or commands."""
    if not isinstance(parameters, dict) or set(parameters) - set(entry["parameters"]):
        raise ValueError("Use only the documented numerical parameters")
    result = {}
    for name, rule in entry["parameters"].items():
        value = parameters.get(name, rule["default"])
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or (rule.get("integer") and not isinstance(value, int))
            or ("choices" in rule and value not in rule["choices"])
            or value < rule.get("min", -math.inf)
            or value > rule.get("max", math.inf)
        ):
            raise ValueError(f"{name} is outside the supported range")
        result[name] = value
    return result


def _infer_public_root(start):
    resolved = Path(start).resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / "public.sqlite3").exists() or (parent / "settings.json").exists():
            return parent
    return None


def _gpu_lock_filename(gpu: Any) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(gpu).strip())
    if not safe or safe in {".", ".."}:
        return "gpu.lock"
    return f"gpu-{safe}.lock"


def gpu_lock_path(case=None, *, root=None, gpu=None):
    filename = "gpu.lock" if gpu is None else _gpu_lock_filename(gpu)
    if root is not None:
        return Path(root).resolve() / filename
    if isinstance(case, dict):
        if case.get("gpu_lock"):
            base = Path(case["gpu_lock"])
            return base if gpu is None else base.parent / filename
        if case.get("root"):
            return Path(case["root"]).resolve() / filename
    env_root = os.environ.get("SIMJECTURE_PUBLIC_ROOT")
    if env_root:
        return Path(env_root).resolve() / filename
    cwd = Path.cwd().resolve()
    inferred = _infer_public_root(cwd)
    return (inferred or cwd) / filename


def warp_cache_path(case=None, *, root=None) -> Path:
    env_cache = os.environ.get("WARP_CACHE_PATH", "").strip()
    if env_cache and root is None:
        return Path(env_cache)
    if root is not None:
        return Path(root).resolve() / ".cache" / "warp"
    if isinstance(case, dict):
        if case.get("warp_cache_path"):
            return Path(case["warp_cache_path"])
        if case.get("root"):
            return Path(case["root"]).resolve() / ".cache" / "warp"
        if case.get("gpu_lock"):
            return Path(case["gpu_lock"]).resolve().parent / ".cache" / "warp"
    env_root = os.environ.get("SIMJECTURE_PUBLIC_ROOT")
    if env_root:
        return Path(env_root).resolve() / ".cache" / "warp"
    inferred = _infer_public_root(Path.cwd())
    if inferred is not None:
        return inferred / ".cache" / "warp"
    uid_fn = getattr(os, "getuid", None)
    suffix = f"-{uid_fn()}" if callable(uid_fn) else ""
    return Path(tempfile.gettempdir()) / f"simjecture-warp-cache{suffix}"


def _case_gpus(case: Any = None, *, root: Any = None) -> list[str]:
    if isinstance(case, dict):
        configured = _configured_gpus(case)
        if configured:
            return configured
    search_root = None
    if root is not None:
        search_root = Path(root).resolve()
    elif isinstance(case, dict):
        if case.get("root"):
            search_root = Path(case["root"]).resolve()
        elif case.get("gpu_lock"):
            search_root = Path(case["gpu_lock"]).resolve().parent
    if search_root is None:
        env_root = os.environ.get("SIMJECTURE_PUBLIC_ROOT")
        search_root = Path(env_root).resolve() if env_root else _infer_public_root(Path.cwd())
    if search_root is not None:
        _, settings = _read_json_cached(search_root / "settings.json", missing_ok=True)
        return _configured_gpus(settings)
    return []


def materialize(entry, parameters, destination, *, root=None):
    if entry.get("runtime_only"):
        raise ValueError("This tool uses custom scripts through run_command, not a starter preset")
    values = validate(entry, parameters)
    binary, template = Path(entry["binary"]), Path(entry["template"])
    if digest(binary) != entry["binary_sha256"] or digest(template) != entry["template_sha256"]:
        raise ValueError("The qualified runtime changed; operator requalification is required")
    for path, checksum in entry.get("identity_files", {}).items():
        if digest(path) != checksum:
            raise ValueError("The qualified solver source or driver changed")
    text = template.read_text()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    if "{{" in text:
        raise ValueError("Unresolved operator template parameter")
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "native-input.txt").write_text(text)
    resolved_root = None
    lock_path = None
    if root is not None:
        resolved_root = Path(root).resolve()
        lock_path = str(resolved_root / "gpu.lock")
    elif entry.get("gpu_lock"):
        lock_path = str(Path(entry["gpu_lock"]))
        resolved_root = Path(lock_path).resolve().parent
    else:
        inferred = _infer_public_root(destination)
        if inferred is not None:
            resolved_root = inferred
            lock_path = str(inferred / "gpu.lock")
    gpus = _configured_gpus(entry)
    if not gpus and resolved_root is not None:
        _, settings = _read_json_cached(resolved_root / "settings.json", missing_ok=True)
        gpus = _configured_gpus(settings)
    if root is not None and resolved_root is not None:
        warp_cache = str(resolved_root / ".cache" / "warp")
    elif entry.get("warp_cache_path"):
        warp_cache = str(Path(entry["warp_cache_path"]))
    elif resolved_root is not None:
        warp_cache = str(resolved_root / ".cache" / "warp")
    else:
        warp_cache = None
    case = {
        "tool": entry["id"],
        "name": entry["name"],
        "family": entry["family"],
        "kind": "simulation",
        "binary": str(binary),
        "binary_sha256": entry["binary_sha256"],
        "identity_files": entry.get("identity_files", {}),
        "template_sha256": entry["template_sha256"],
        "parameters": values,
        "scope": entry["scope"],
        "geometry": entry.get("geometry"),
        "units": entry.get("units", {}),
        "qualification": entry["qualification"],
        "timeout": entry.get("timeout", 120),
    }
    if lock_path is not None:
        case["gpu_lock"] = lock_path
    if gpus:
        case["gpus"] = gpus
    if warp_cache is not None:
        case["warp_cache_path"] = warp_cache
    (destination / "native-case.json").write_text(json.dumps(case, indent=2) + "\n")
    return case


def reduced_table(path, total_label):
    """Select the realized total by name; never double-count component totals."""
    import numpy as np

    with path.open() as stream:
        header = stream.readline().strip()
    labels = re.findall(r"\[\d+\]([^\s]+)", header)
    if labels[:2] != ["step()", "time(s)"] or total_label not in labels:
        raise ValueError("Unknown reduced energy schema: " + header)
    table = np.atleast_2d(np.loadtxt(path))
    if table.shape[1] != len(labels) or not np.all(np.isfinite(table)):
        raise ValueError("Incomplete or non-finite reduced diagnostics")
    return table[:, 0], table[:, 1], table[:, labels.index(total_label)], header


def analyze_warpx(case):
    import numpy as np
    from matplotlib import pyplot as plt

    step, time_axis, field, field_header = reduced_table(Path("reduced/field.txt"), "total_lev0(J)")
    particle_step, particle_time, kinetic, particle_header = reduced_table(
        Path("reduced/particle.txt"), "total(J)"
    )
    if not np.array_equal(step, particle_step) or not np.array_equal(time_axis, particle_time):
        raise ValueError("Field and particle diagnostic coordinates do not agree")
    if len(step) < 2 or int(step[-1]) != case["parameters"]["steps"]:
        raise ValueError("The requested simulation interval is incomplete")
    total = field + kinetic
    if total[0] <= 0:
        raise ValueError("No positive initial energy for a relative energy estimate")
    drift = (total - total[0]) / total[0]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
    axes[0].plot(time_axis, field, label="Grid field")
    axes[0].plot(time_axis, kinetic, label="Particle kinetic")
    axes[0].plot(time_axis, total, "--", label="Total (field + kinetic)")
    axes[0].set(xlabel="Time (s)", ylabel="Energy (J)", title=case["name"])
    axes[0].legend()
    axes[1].plot(time_axis, drift)
    axes[1].set(xlabel="Time (s)", ylabel="Relative energy change")
    for axis in axes:
        axis.grid(alpha=0.2)
    fig.savefig("evolution.png", dpi=150)
    plt.close(fig)
    return {
        "completed_steps": int(step[-1]),
        "final_time_s": float(time_axis[-1]),
        "field_energy_J": float(field[-1]),
        "particle_kinetic_energy_J": float(kinetic[-1]),
        "initial_recorded_energy_J": float(total[0]),
        "maximum_field_fraction_of_initial_recorded_energy": float(np.max(field) / total[0]),
        "relative_recorded_energy_change": float(drift[-1]),
        "maximum_absolute_relative_recorded_energy_change": float(np.max(np.abs(drift))),
        "diagnostic_headers": {"field": field_header, "particle": particle_header},
        "energy_budget_scope": (
            "Closed periodic Cartesian plasma: field plus particle kinetic energy."
            if case["geometry"] != "RZ"
            else "RZ has an absorbing radial particle boundary: field plus retained particle "
            "energy excludes escaped energy and is not a closed total-energy balance."
        ),
    }


def analyze_flash(case):
    import h5py
    import numpy as np
    from matplotlib import pyplot as plt

    outputs = []
    for path in Path(".").glob("*hdf5_plt_cnt_*"):
        with h5py.File(path, "r") as data:
            scalars = {
                row[0].decode().strip(): float(row[1])
                for row in np.asarray(data["real scalars"])
            }
        if not math.isfinite(scalars["time"]):
            raise ValueError("FLASH snapshot time is non-finite")
        outputs.append((scalars["time"], path))
    outputs.sort(key=lambda row: (row[0], str(row[1])))
    if len(outputs) < 2 or outputs[0][0] == outputs[-1][0]:
        raise ValueError("Initial and final FLASH plotfiles are required")
    with h5py.File(outputs[-1][1], "r") as data:
        scalars = {
            row[0].decode().strip(): float(row[1])
            for row in np.asarray(data["real scalars"])
        }
        if abs(scalars["time"] - case["parameters"]["end_time"]) > max(
            1e-10, 1e-7 * case["parameters"]["end_time"]
        ):
            raise ValueError("FLASH did not reach the requested physical time")
        density = np.asarray(data["dens"])[0, 0]
        if not np.all(np.isfinite(density)) or np.any(density <= 0):
            raise ValueError("FLASH density is non-finite or non-positive")
        bounds = np.asarray(data["bounding box"])[0]
        fig, axis = plt.subplots(figsize=(7, 5), layout="constrained")
        if density.shape[0] == 1:
            x = np.linspace(bounds[0, 0], bounds[0, 1], density.shape[1], endpoint=False)
            x += (bounds[0, 1] - bounds[0, 0]) / (2 * density.shape[1])
            axis.plot(x, density[0])
            axis.set(xlabel="x (code length)", ylabel="Density (code units)")
        else:
            image = axis.imshow(
                density,
                origin="lower",
                aspect="equal",
                extent=(
                    float(bounds[0, 0]),
                    float(bounds[0, 1]),
                    float(bounds[1, 0]),
                    float(bounds[1, 1]),
                ),
            )
            axis.set(
                xlabel="R" if case["geometry"] == "RZ" else "x",
                ylabel="Z" if case["geometry"] == "RZ" else "y",
            )
            fig.colorbar(image, ax=axis, label="Density (code units)")
        axis.set_title(case["name"] + f" · t = {scalars['time']:.4g}")
        fig.savefig("evolution.png", dpi=150)
        plt.close(fig)
    return {
        "final_time_code_units": scalars["time"],
        "minimum_density": float(density.min()),
        "maximum_density": float(density.max()),
        "density_shape": list(density.shape),
        "checks": {"finite_positive_density": True, "requested_time_reached": True},
        "diagnostic_scope": (
            "Checks verify finite positive density and target end time. "
            "Raw plotfiles use native CGS/code units."
        ),
    }


@contextmanager
def gpu_lease(case, *, root=None):
    if case["family"] in {"warpx", "lbm"}:
        import fcntl

        gpus = _case_gpus(case, root=root)
        if not gpus:
            lock_path = gpu_lock_path(case, root=root)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with lock_path.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield "0"
            return
        if len(gpus) == 1:
            gpu = gpus[0]
            lock_path = gpu_lock_path(case, root=root, gpu=gpu)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with lock_path.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield gpu
            return
        start = (os.getpid() + threading.get_ident()) % len(gpus)
        ordered = gpus[start:] + gpus[:start]
        lock_paths = [(gpu, gpu_lock_path(case, root=root, gpu=gpu)) for gpu in ordered]
        for _, path in lock_paths:
            path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            for gpu, path in lock_paths:
                lock = path.open("a")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    lock.close()
                    if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        continue
                    raise
                try:
                    yield gpu
                finally:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_UN)
                    finally:
                        lock.close()
                return
            time.sleep(0.05)
    else:
        yield None


def execute_case():
    """The installed host module is copied as public_native.py into the receipt."""
    import matplotlib

    matplotlib.use("Agg")
    case = json.loads(Path("native-case.json").read_text())
    if digest(case["binary"]) != case["binary_sha256"]:
        raise ValueError("Native executable changed after qualification")
    for path, checksum in case.get("identity_files", {}).items():
        if digest(path) != checksum:
            raise ValueError("Native solver source or driver changed after qualification")
    environment = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    # Child runtimes use their own environment, not the launcher's injected
    # site-packages. Otherwise CHERAB's NumPy 1.x extensions load public NumPy 2.x.
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    # Separate hosted jobs serialize GPU examples through per-GPU host-owned locks.
    # The wait is inside the experiment timeout and cancellation process group.
    if case["family"] == "warpx":
        command = [case["binary"], "native-input.txt"]
    elif case["family"] == "flash":
        Path("flash.par").write_bytes(Path("native-input.txt").read_bytes())
        command = [case["binary"]]
    elif case["family"] == "iter":
        command = [case["binary"], "iter-demo.py"]
    elif case["family"] == "lbm":
        Path("lbm-demo.py").write_bytes(Path("native-input.txt").read_bytes())
        cache_dir = warp_cache_path(case)
        cache_dir.mkdir(parents=True, exist_ok=True)
        environment["WARP_CACHE_PATH"] = str(cache_dir)
        command = [case["binary"], "lbm-demo.py"]
    else:
        raise ValueError("Unknown host-owned runtime family")
    started = time.time()
    with gpu_lease(case) as assigned_gpu, Path("native.log").open("w") as log:
        if assigned_gpu is not None:
            environment["CUDA_VISIBLE_DEVICES"] = str(assigned_gpu)
        subprocess.run(
            command,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=case["timeout"],
            check=True,
        )
    if case["family"] == "warpx":
        metrics = analyze_warpx(case)
    elif case["family"] == "flash":
        metrics = analyze_flash(case)
    elif case["family"] == "lbm":
        import shutil

        metrics = json.loads(Path("lbm-output/summary.json").read_text())
        if not all(metrics["checks"].values()):
            raise ValueError("Cylinder-flow numerical health checks failed")
        shutil.copyfile("lbm-output/evolution.png", "evolution.png")
    else:
        import shutil

        payload = json.loads(Path("iter_pack_demo.json").read_text())
        if not payload["checks"]["completed"]:
            raise ValueError("ITER diagnostics readiness checks failed")
        shutil.copyfile("iter_pack_demo.png", "evolution.png")
        metrics = payload
    result = {
        "tool": case["tool"],
        "name": case["name"],
        "parameters": case["parameters"],
        "scope": case["scope"],
        "units": case["units"],
        "metrics": metrics,
        "execution_seconds": time.time() - started,
        "qualification": case["qualification"],
    }
    Path("result.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    Path("provenance.json").write_text(
        json.dumps(
            {
                **case,
                "realized_input_sha256": digest("native-input.txt"),
                "diagnostic_source_sha256": digest("public_native.py"),
            },
            indent=2,
        )
        + "\n"
    )
    preserve_raw_output()
    print(json.dumps(result, allow_nan=False))


def preserve_raw_output():
    """Retain application output names, not just the example template's prefix."""
    with zipfile.ZipFile("raw-output.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(Path(".").rglob("*")):
            if (
                path.is_file()
                and not path.is_symlink()
                and (
                    path.parts[0] == "reduced"
                    or path.parts[0].startswith("native-plot")
                    or "hdf5_plt_cnt_" in path.name
                    or "hdf5_chk_" in path.name
                    or path.name
                    in {
                        "native.log",
                        "flash.par",
                        "native-input.txt",
                        "spectra.csv",
                        "profiles.nc",
                        "iter_pack_demo.json",
                    }
                )
            ):
                archive.write(path, str(path))


if __name__ == "__main__":
    execute_case()
