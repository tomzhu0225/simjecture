"""Shared constants, I/O helpers, and dynamic facade seams for ``web.workspace``."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import conjecture_solver

from ..process_identity import ProcessIdentity, process_identity_matches, read_process_identity
from ..research_storage import put

if TYPE_CHECKING:
    from ..research_protocols import WorkspaceHostProtocol

PACKAGE_SRC_ROOT = Path(conjecture_solver.__file__).resolve().parent.parent

CATALOGUE: list[tuple[str, str, str, str]] = [
    ("lean", "Lean", "Formal theorem checking and numerical-method proofs", "install"),
    ("freecad", "FreeCAD", "Parametric CAD and STEP geometry", "install"),
    ("gmsh", "Gmsh", "Geometry preparation and finite-element meshing", "install"),
    (
        "elmer",
        "Elmer",
        "Finite-element and multiphysics simulation",
        "agent",
    ),
    (
        "mujoco-mbd",
        "MuJoCo MBD",
        "3D multibody dynamics, closed-loop linkages, springs, and contact mechanisms",
        "install",
    ),
    (
        "cad-fem",
        "CAD-FEM",
        "Parametric OpenCASCADE 3D CAD, Gmsh meshing, and 3D multiphysics FEA",
        "install",
    ),
    (
        "warp-lbm",
        "Cylinder flow · Warp-LBM",
        "2D GPU fluid dynamics · contributed by Zifei Meng",
        "install",
    ),
    (
        "iter-pack",
        "ITER pack · diagnostics & data",
        "CHERAB / Raysect and IMAS · verified demos",
        "install",
    ),
    ("solps", "SOLPS-ITER", "Tokamak edge and neutrals", "agent"),
    ("jorek", "JOREK", "Nonlinear MHD", "agent"),
    ("dina", "DINA-PS", "Tokamak scenarios and control", "agent"),
    ("warpx-cpu", "WarpX · CPU", "Particle-in-cell plasma simulations", "install"),
    ("warpx-cuda", "WarpX · CUDA", "GPU particle-in-cell plasma simulations", "agent"),
    ("flash", "FLASH", "Hydrodynamics and MHD", "agent"),
    ("atomec", "atoMEC", "Average-atom equation of state", "install"),
    ("singularity-eos", "Singularity-EOS", "Equation-of-state library", "install"),
    ("m-aneos", "M-ANEOS", "Multiphase equation of state", "install"),
    ("feos", "Frankfurt FEOS", "Electron and ion QEOS thermodynamics", "install"),
    (
        "material-eos",
        "Material EOS builder",
        "Material EOS profiles and FLASH thermodynamic tables",
        "install",
    ),
    ("optab", "Optab", "Opacity tables", "install"),
    ("fac", "FAC", "Relativistic atomic structure and rates", "install"),
    (
        "optics-prt",
        "Optics PRT",
        "3D polarization ray tracing, thin films, and thermo-optical coupling",
        "install",
    ),
    (
        "mitsuba-polarized",
        "Mitsuba Polarized",
        "Differentiable 3D polarized spectral path tracing and radiometry",
        "install",
    ),
    (
        "quantum-espresso",
        "Quantum ESPRESSO",
        "Plane-wave DFT for electronic structure, DOS, and bands",
        "install",
    ),
    (
        "cst",
        "CST Studio",
        "Windows electromagnetic simulation and VBA/Python automation from WSL",
        "agent",
    ),
    (
        "solidworks",
        "SOLIDWORKS",
        "Windows parametric part rebuild and STEP/IGES/STL export via COM",
        "agent",
    ),
    (
        "zemax",
        "Zemax OpticStudio",
        "Windows optical ray tracing and ZOS-API analysis with physics oracles",
        "agent",
    ),
]

_TERMINAL_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07|[@-Z\\-_])")

SWARM_MODES = frozenset(
    {"off", "auto", "parallel_explore", "adversarial_verify", "divide_and_conquer"}
)


def _facade() -> Any:
    return sys.modules.get("conjecture_solver.web.workspace")


def _default_private_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name("." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load(path: str | Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {} if default is None else default


def text(
    payload: Mapping[str, Any],
    key: str,
    limit: int = 20000,
    default: str = "",
    *,
    allow_list: bool = False,
) -> str:
    value = payload.get(key, default)
    expected = "text or a list of text items" if allow_list else "text"
    if allow_list and isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise ValueError(f"{key} must be {expected}")
        value = "\n\n".join(value)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be {expected}")
    if len(value) > limit:
        raise ValueError(f"{key} must contain at most {limit} characters (got {len(value)})")
    return value.strip()


_PERSISTENT_PROC_KEYS = frozenset({"persistent", "completed", "warming"})


def alive(record: Any) -> bool:
    if isinstance(record, Mapping):
        if record.get("completed"):
            return False
        if any(k in record for k in _PERSISTENT_PROC_KEYS):
            record = {k: v for k, v in record.items() if k not in _PERSISTENT_PROC_KEYS}
    try:
        return bool(record) and process_identity_matches(ProcessIdentity.model_validate(record))
    except ValueError:
        return False


def swarm_coordination_prompt(mode: str) -> str:
    """Prompt directive instructing the coordinator agent to orchestrate a swarm."""
    base = (
        f"SWARM COORDINATION MODE IS ENABLED ({mode}). "
        "You are the Swarm Coordinator. Use launch_swarm (or the CLI swarm commands) to run "
        "specialized workers in isolated workspaces with explicit outputs and depends_on stages, "
        "track progress with swarm_status, guide workers via swarm_message on the shared board, "
        "import verified deliverables with swarm_import, and synthesize the final answer.\n"
    )
    guidance = {
        "auto": (
            "Decide autonomously whether the request benefits from parallel or staged workers "
            "(roles: explorer, analyst, solver, falsifier, verifier, critic, synthesizer); "
            "for non-trivial research, computation, proof, or comparison tasks, decompose and "
            "coordinate a focused 2-5 agent swarm."
        ),
        "parallel_explore": (
            "Use strategy='parallel_explore': launch 2-3 independent explorer agents pursuing "
            "distinct methods or hypotheses in parallel, followed by a downstream synthesizer "
            "(depends_on all explorers) that compares and reconciles their deliverables."
        ),
        "adversarial_verify": (
            "Use strategy='adversarial_verify': launch a solver and an independent falsifier in "
            "parallel, followed by a verifier (depends_on both) that audits upstream artifacts "
            "and reports unresolved gaps or counterexamples."
        ),
        "divide_and_conquer": (
            "Use strategy='divide_and_conquer': partition the problem into independent analyst or "
            "solver branches running in parallel, followed by a synthesizer (depends_on all "
            "branches) to merge the quantitative results."
        ),
    }
    return base + guidance.get(mode, guidance["auto"]) + "\n"


def readable_log(value: str) -> str:
    """Show installer output as a terminal would: no colour codes or redrawn bars."""
    value = _TERMINAL_CONTROL.sub("", value)
    # Progress bars redraw a line with carriage returns; keep its final state.
    return "\n".join(line.rsplit("\r", 1)[-1] for line in value.split("\n"))


def latest_activity(log: str) -> str:
    """Return the newest meaningful installer line for a compact status display."""
    for line in reversed(log.splitlines()):
        line = line.strip()
        if sum(character.isalnum() for character in line) >= 3:
            return line[:200]
    return ""


def tool_estimate(history: Any, action: str) -> int | None:
    """Median duration of recent successful setups of this kind on this machine."""
    durations = [
        float(item["seconds"])
        for item in history
        if isinstance(item, dict)
        and item.get("action") == action
        and item.get("ready")
        and item.get("changed", True)
        and isinstance(item.get("seconds"), int | float)
        and item["seconds"] > 0
    ][-5:]
    if not durations:
        return None
    durations.sort()
    middle = len(durations) // 2
    median = (
        durations[middle]
        if len(durations) % 2
        else (durations[middle - 1] + durations[middle]) / 2
    )
    return round(median)


def folder_name(value: str) -> str:
    name = re.sub(r"[^\w-]+", "-", value.lower(), flags=re.UNICODE).strip("-_")
    # Filesystems limit basename bytes; leave room for dates and derived suffixes.
    name = name.encode("utf-8")[:65].decode("utf-8", errors="ignore").rstrip("-_")
    return name or "research"


def spawn(
    command: Sequence[str],
    directory: str | Path,
    log: str | Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PACKAGE_SRC_ROOT)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env.update(extra_env or {})
    with Path(log).open("ab") as stream:
        child = ws_subprocess().Popen(
            command,
            cwd=directory,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    identity = read_process_identity(child.pid, command, run_directory=directory)
    ws_threading().Thread(target=child.wait, daemon=True).start()
    return identity.model_dump(mode="json") if identity else {}


_DEFAULT_SPAWN = spawn


def ws_spawn_is_default() -> bool:
    mod = _facade()
    fn = getattr(mod, "spawn", spawn)
    return fn is _DEFAULT_SPAWN and spawn is _DEFAULT_SPAWN


def record_setup_duration(
    directory: Path,
    action: str,
    started: float,
    *,
    ready: bool,
    changed: bool,
) -> None:
    """Keep a short local history so later setups can show a measured estimate."""
    path = directory / "history.json"
    history = ws_load(path, [])
    if not isinstance(history, list):
        history = []
    history.append(
        dict(
            action=action,
            seconds=round(ws_time().monotonic() - started, 1),
            ready=bool(ready),
            changed=bool(changed),
            finished_at=ws_time().time(),
        )
    )
    with suppress(OSError):
        ws_put(path, history[-20:])


def ws_alive(record: Any) -> bool:
    mod = _facade()
    return bool(getattr(mod, "alive", alive)(record))


def ws_spawn(
    command: Sequence[str],
    directory: str | Path,
    log: str | Path,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    mod = _facade()
    fn = getattr(mod, "spawn", spawn)
    if extra_env is None:
        return fn(command, directory, log)
    return fn(command, directory, log, extra_env)


def ws_private_json(path: Path, value: Any) -> None:
    mod = _facade()
    getattr(mod, "private_json", _default_private_json)(path, value)


def ws_load(path: str | Path, default: Any = None) -> Any:
    mod = _facade()
    fn = getattr(mod, "load", load)
    if default is None:
        return fn(path)
    return fn(path, default)


def ws_put(path: str | Path, value: Any) -> Any:
    mod = _facade()
    return getattr(mod, "put", put)(path, value)


def ws_os() -> Any:
    mod = _facade()
    return getattr(mod, "os", os)


def ws_shutil() -> Any:
    mod = _facade()
    return getattr(mod, "shutil", shutil)


def ws_subprocess() -> Any:
    mod = _facade()
    return getattr(mod, "subprocess", subprocess)


def ws_threading() -> Any:
    mod = _facade()
    return getattr(mod, "threading", threading)


def ws_time() -> Any:
    mod = _facade()
    return getattr(mod, "time", time)


def ws_model_for(config: dict[str, Any], **kwargs: Any) -> Any:
    from ..workspace_agent import model_for

    mod = _facade()
    return getattr(mod, "model_for", model_for)(config, **kwargs)


def ws_public_error(error: Exception, config: dict[str, Any]) -> str:
    from ..workspace_agent import public_error

    mod = _facade()
    return str(getattr(mod, "public_error", public_error)(error, config))


if TYPE_CHECKING:
    class _WorkspaceHost(WorkspaceHostProtocol, Protocol):
        """Extended ``TYPE_CHECKING`` host protocol for ``web.workspace`` mixins."""

        knowledge: Any
        _session_pool: Any
        def enable_session_pool(self, pool: Any = None) -> Any: ...
        def close_session_pool(self) -> None: ...
        def evict_session(self, identifier: Any) -> None: ...
        def prewarm(self, identifier: Any) -> dict[str, Any]: ...
        @property
        def machine_registry(self) -> Any: ...
        def settings(self) -> dict[str, Any]: ...
        def api_config(self) -> dict[str, Any]: ...
        @staticmethod
        def model_matches_backend(backend: Any, model: str) -> bool: ...
        def normalize_agent(self, agent: dict[str, Any]) -> dict[str, Any]: ...
        def local_models(self, backend: str) -> dict[str, Any]: ...
        def models(self, backend: str) -> dict[str, Any]: ...
        def _agent_options(
            self, payload: dict[str, Any]
        ) -> tuple[dict[str, Any], str | None]: ...
        def select_agent(
            self, identifier: Any, payload: dict[str, Any]
        ) -> dict[str, Any]: ...
        def save_api(self, payload: dict[str, Any]) -> dict[str, Any]: ...
        def catalogue(self, *, include_logs: bool = True) -> list[dict[str, Any]]: ...
        def _catalogue_cards(self, *, include_logs: bool = True) -> list[dict[str, Any]]: ...
        def tool_operation(
            self, name: str, *, include_log_activity: bool = True
        ) -> dict[str, Any]: ...
        def tool_log(self, name: str) -> str: ...
        def _instrument_path(self, instrument: str) -> str: ...
        def _available_tools(self, *, instrument: Any = None) -> str: ...
        def benchmark_campaigns(self) -> list[dict[str, Any]]: ...
        def campaign_context(self, campaign: str, root: Any) -> dict[str, Any] | None: ...
        def send(
            self,
            identifier: Any,
            payload: dict[str, Any],
            *,
            _excluding_pid: int | None = None,
        ) -> dict[str, Any]: ...
        def prepare_continuation_chat(self, identifier: Any) -> dict[str, Any]: ...
        def write_index(self, directory: Path) -> None: ...
        def inventory_context(self, *, installed_only: bool | None = None) -> str: ...
        def start_simulation(
            self, identifier: Any, payload: dict[str, Any]
        ) -> dict[str, Any]: ...
        def collection_path(self, key: Any) -> Path: ...
        def freeze_context(
            self, conversation: Any, destination: str | Path
        ) -> dict[str, Any] | None: ...
        @staticmethod
        def context_prompt(manifest: dict[str, Any] | None, location: str) -> str: ...
        def dispatch_queued_steering(
            self, identifier: Any, *, excluding_pid: int | None = None, steer_id: str | None = None
        ) -> dict[str, Any] | None: ...
        def _is_project_running(
            self, directory: Path, *, excluding_pid: int | None = None
        ) -> bool: ...
        def _active_live_turn(self, directory: Path) -> str | None: ...
