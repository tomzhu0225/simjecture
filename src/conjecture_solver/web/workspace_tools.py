"""Research-tool catalogue, installation, readiness, and demo mixin for ``web.workspace``."""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import uuid
from contextlib import nullcontext, suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._deployment.specs import CAPABILITY_BY_PROFILE, DeploymentProfile
from .workspace_io import (
    CATALOGUE,
    latest_activity,
    readable_log,
    record_setup_duration,
    text,
    tool_estimate,
    ws_alive,
    ws_load,
    ws_os,
    ws_put,
    ws_shutil,
    ws_spawn,
    ws_threading,
    ws_time,
)

if TYPE_CHECKING:
    from .workspace_io import _WorkspaceHost

    _ToolBase = _WorkspaceHost
else:
    _ToolBase = object


class ToolWorkspaceMixin(_ToolBase):
    """Tool catalogue discovery, install/check lifecycle, registration, and demos."""

    def _catalogue_cards(self, *, include_logs: bool = True) -> list[dict[str, Any]]:
        fn: Any = self.catalogue
        if getattr(fn, "__func__", None) is ToolWorkspaceMixin.catalogue:
            return fn(include_logs=include_logs)
        try:
            return fn(include_logs=include_logs)
        except TypeError:
            return fn()

    def inventory_context(self, *, installed_only: bool | None = None) -> str:
        """Small current inventory for chat, without installation logs or source scans."""
        from ..interactive_flags import lean_interactive_enabled

        filter_installed = lean_interactive_enabled() if installed_only is None else installed_only
        cards = []
        for card in self._catalogue_cards(include_logs=False):
            if filter_installed and not card.get("installed"):
                continue
            variants = card.get("variants", [])
            entry: dict[str, Any] = {
                "id": card["id"],
                "name": card["name"],
                "installed": card["installed"],
                "registered": card.get("registered", False),
                "readiness": card.get("readiness", "unchecked"),
                "capability_directory": card.get("path"),
                "installation_count": len(variants),
                "installations": [
                    {
                        k: v[k]
                        for k in (
                            "label",
                            "runtime",
                            "executable",
                            "interface",
                            "python_bindings",
                            "output_formats",
                        )
                        if k in v
                    }
                    for v in variants[:3]
                ],
            }
            if card.get("skill"):
                entry["skill"] = card["skill"]
            cards.append(entry)
        return json.dumps(cards)


    def _instrument_path(self, instrument: str) -> str:
        catalogue = self._catalogue_cards(include_logs=False)
        selected = next((t for t in catalogue if instrument in {t["id"], t["name"]}), None)
        if not selected:
            selected = next(
                (
                    v | {"installed": True}
                    for t in catalogue
                    for v in t.get("variants", [])
                    if instrument in {v["id"], v["name"], v["label"]}
                ),
                None,
            )
        if not selected or not selected.get("installed") or not selected.get("path"):
            raise ValueError(
                "The requested tool needs a registered research capability. "
                "Set it up in Research tools first."
            )
        return str(Path(selected["path"]).expanduser().resolve())

    def _available_tools(self, *, instrument: Any = None) -> str:
        from .inventory import freeze_available_tools

        paths = [self._instrument_path(instrument)] if instrument else []
        for card in self._catalogue_cards(include_logs=False):
            paths += [
                item["path"] for item in [card, *card.get("variants", [])] if item.get("path")
            ]
        return freeze_available_tools(
            paths,
            self.root / "available-tools" / uuid.uuid4().hex,
        )

    def catalogue(self, *, include_logs: bool = True) -> list[dict[str, Any]]:
        from ..attention_cli import catalogue_card
        from ..deployment import DeploymentManager, resolve_project_root
        from .inventory import discover_installed, discover_system_warpx

        manager = DeploymentManager(resolve_project_root())
        registered_paths = []
        for p in (self.root / "custom-tools").glob("*.json"):
            with suppress(OSError, ValueError):
                rec = ws_load(p)
                if isinstance(rec, dict) and isinstance(rec.get("path"), str) and rec["path"]:
                    registered_paths.append(rec["path"])
        detected = discover_installed(manager.project_root, registered_paths)
        system = discover_system_warpx(manager.project_root)
        cards: list[dict[str, Any]] = []
        for name, label, description, action in CATALOGUE:
            saved = ws_load(manager.runtime_root / "deployment" / f"{name}.json")
            operation = self.tool_operation(name, include_log_activity=include_logs)
            result = ws_load(self.root / "tools" / name / "result.json")
            if result.get("cancelled"):
                # A user-stopped attempt is neither a failure nor new readiness evidence.
                result = {}
            descriptor = next(manager.capability_root.glob(name + "-*.json"), None)
            with suppress(ValueError):
                spec = CAPABILITY_BY_PROFILE.get(DeploymentProfile(name))
                if spec is not None and spec.generated_runtime_subdir:
                    generated = (
                        manager.runtime_root
                        / spec.generated_runtime_subdir
                        / "capabilities"
                        / spec.config_filename
                    )
                    if generated.is_file():
                        descriptor = generated
            variants = [item for item in detected if item["name"].startswith(name + "-")]
            if variants:
                variants.sort(
                    key=lambda item: (item["path"] == str(descriptor), item["version"]),
                    reverse=True,
                )
                descriptor = Path(variants[0]["path"])
            external = [item for item in system if item["profile"] == name]
            config = ws_load(descriptor) if descriptor else {}
            runtime = (
                (descriptor.resolve().parent if descriptor else manager.capability_root)
                / config.get("runtime_root", "missing")
            ).resolve()
            executable = runtime / config.get("executable", "missing")
            installed = bool(config) and executable.is_file() and os.access(executable, os.X_OK)
            installed = installed and all(
                (runtime / identity_name).is_file()
                for identity_name in config.get("identity_files", [])
            )
            registered = installed
            installed = installed or bool(external)
            latest = result or (saved if registered else {})
            if (
                latest
                and descriptor
                and not descriptor.resolve().is_relative_to(manager.capability_root)
                and latest.get("descriptor") != str(descriptor.resolve())
            ):
                latest = {}
            recovery_after: float = 0
            if operation.get("interrupted"):
                recovery_after = (self.root / "tools" / name / "job.json").stat().st_mtime
                latest = dict(
                    ready=False,
                    error=(
                        "Setup stopped before recording a result. Retry or diagnose the saved log "
                        "with an agent."
                    ),
                )
            if descriptor and not latest.get("ready"):
                # Agent-installed variants may be checked by their registered
                # directory ID. Reuse that exact capability's readiness result.
                for record in (self.root / "custom-tools").glob("*.json"):
                    try:
                        custom = ws_load(record)
                        if not isinstance(custom, dict) or not isinstance(custom.get("id"), str):
                            continue
                        checked = self.root / "tools" / custom["id"] / "result.json"
                        report = ws_load(checked)
                        report_desc = report.get("descriptor") if isinstance(report, dict) else None
                        if (
                            isinstance(report, dict)
                            and report.get("ready")
                            and isinstance(report_desc, str)
                            and report_desc
                            and Path(report_desc).resolve() == descriptor.resolve().parent
                            and checked.stat().st_mtime >= descriptor.stat().st_mtime
                            and checked.stat().st_mtime >= recovery_after
                        ):
                            latest = report
                            break
                    except (OSError, ValueError):
                        continue
            cards.append(
                dict(
                    id=name,
                    name=label,
                    description=description,
                    action=action,
                    installed=installed,
                    registered=registered,
                    variants=variants + external,
                    readiness="passed"
                    if installed and latest.get("ready")
                    else "failed"
                    if latest and not latest.get("ready")
                    else "unchecked",
                    state="working"
                    if operation.get("running")
                    else "tested"
                    if latest.get("ready") and installed
                    else "installed"
                    if installed
                    else "failed"
                    if latest and not latest.get("ready")
                    else "available",
                    report=latest,
                    operation=operation,
                    path=str(descriptor) if descriptor and registered else None,
                    log=self.tool_log(name) if include_logs else "",
                )
            )
            if name == "warp-lbm":
                from ..cylinder_lbm_benchmark import task

                cards[-1].update(
                    author="Zifei Meng",
                    author_url="https://github.com/ZifeiMengSPH",
                    benchmark=task(),
                )
        for record in (self.root / "custom-tools").glob("*.json"):
            try:
                tool = ws_load(record)
            except (OSError, ValueError):
                continue
            if (
                not isinstance(tool, dict)
                or not isinstance(tool.get("id"), str)
                or not isinstance(tool.get("path"), str)
                or not tool["path"]
            ):
                continue
            descriptors = list(Path(tool["path"]).glob("*.json"))
            installed = bool(descriptors)
            for descriptor in descriptors:
                config = ws_load(descriptor)
                source = descriptor.resolve().parent
                executable = (
                    source
                    / config.get("runtime_root", "missing")
                    / config.get("executable", "missing")
                )
                installed &= executable.is_file() and os.access(executable, os.X_OK)
            operation = self.tool_operation(tool["id"], include_log_activity=include_logs)
            result = ws_load(self.root / "tools" / tool["id"] / "result.json")
            if result.get("cancelled"):
                result = {}
            if operation.get("interrupted"):
                result = dict(
                    ready=False, error="Readiness check stopped before recording a result."
                )
            skill = None
            for descriptor in descriptors:
                config = ws_load(descriptor)
                skill = skill or (config.get("manifest") or {}).get("skill")
                runtime = descriptor.resolve().parent / config.get("runtime_root", "missing")
                installed &= all(
                    (runtime / identity_name).is_file()
                    for identity_name in config.get("identity_files", [])
                )
            cards.append(
                tool
                | {
                    **({"skill": skill} if skill else {}),
                    "state": "working"
                    if operation.get("running")
                    else "tested"
                    if result.get("ready") and installed
                    else "registered",
                    "action": "custom",
                    "installed": installed,
                    "readiness": "passed"
                    if result.get("ready") and installed
                    else "failed"
                    if result
                    else "unchecked",
                    "report": result,
                    "operation": operation,
                    "log": self.tool_log(tool["id"]) if include_logs else "",
                }
            )
        from .writing_api import writing_plugin_card

        cards.append(catalogue_card())
        cards.append(writing_plugin_card(self))
        return cards


    def tool_operation(
        self, name: str, *, include_log_activity: bool = True
    ) -> dict[str, Any]:
        """Describe the latest browser-started setup for one tool.

        Stages come from the installer itself (see ``report_install_stage``). An
        estimate is offered only from this machine's own earlier successful runs.
        """
        directory = self.root / "tools" / name
        job = ws_load(directory / "job.json")
        if not job:
            return {}
        process = job.get("process") or {}
        running = ws_alive(process)
        result = ws_load(directory / "result.json")
        action = job.get("action", "install")
        stages: list[str] = ["verify"] if action == "check" else ["prepare", "install", "verify"]
        operation: dict[str, Any] = dict(
            action=action,
            running=running,
            started_at=process.get("launched_at"),
            interrupted=not running and not (directory / "result.json").is_file(),
            cancelled=bool(result.get("cancelled") or job.get("cancelled")),
            stopping=running and bool(job.get("cancelled")),
            log_path=str(directory / "install.log"),
            stages=stages,
        )
        attempts = directory / "attempts"
        if attempts.is_dir():
            operation["attempts"] = sum(1 for item in attempts.iterdir() if item.is_dir())
        started = job.get("started")
        if started is None and operation["started_at"]:
            with suppress(ValueError, TypeError):
                started = datetime.fromisoformat(operation["started_at"]).timestamp()
        if started is not None:
            operation["started"] = started
        if not running and (directory / "result.json").is_file():
            operation["finished_at"] = (directory / "result.json").stat().st_mtime
        if running:
            if started is not None:
                operation["elapsed_seconds"] = max(0, int(ws_time().time() - started))
            progress = ws_load(directory / "progress.json")
            stage = progress.get("stage")
            operation["stage"] = stage if stage in stages else stages[0]
            if progress.get("detail"):
                operation["stage_detail"] = progress["detail"]
            log = directory / "install.log"
            with suppress(OSError):
                operation["log_bytes"] = log.stat().st_size
                if include_log_activity:
                    operation["activity"] = latest_activity(self.tool_log(name))
            estimate = tool_estimate(ws_load(directory / "history.json", []), action)
            if estimate:
                operation["estimate_seconds"] = estimate
        return operation

    def tool_log(self, name: str) -> str:
        if name not in {c[0] for c in CATALOGUE} and not re.fullmatch(r"custom-[0-9a-f]{12}", name):
            return ""
        path = self.root / "tools" / name / "install.log"
        if not path.exists():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 6000))
            return readable_log(stream.read().decode(errors="replace"))

    def tool_progress(self, name: str) -> dict[str, Any]:
        """Return live setup state without rescanning every installed runtime."""
        custom = re.fullmatch(r"custom-[0-9a-f]{12}", name or "")
        if name not in {c[0] for c in CATALOGUE} and not custom:
            raise ValueError("Unknown research tool")
        return dict(id=name, operation=self.tool_operation(name), log=self.tool_log(name))


    def stop_install(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Stop a running browser-started setup and keep its output for review."""
        name = text(payload, "name", 60)
        custom = re.fullmatch(r"custom-[0-9a-f]{12}", name)
        if name not in {c[0] for c in CATALOGUE} and not custom:
            raise ValueError("Unknown research tool")
        directory = self.root / "tools" / name
        with self.lock():
            job = ws_load(directory / "job.json")
            process = job.get("process") or {}
            if not ws_alive(process):
                raise ValueError("This setup has already finished")
            ws_put(
                directory / "job.json", job | dict(cancelled=True, stopped_at=ws_time().time())
            )
            ws_put(
                directory / "result.json",
                dict(ready=False, cancelled=True, error="Setup was stopped before it finished."),
            )
            from ..process_identity import is_self_or_own_session

            pid = process.get("pid")
            if (
                isinstance(pid, int)
                and not isinstance(pid, bool)
                and pid > 1
                and not is_self_or_own_session(pid)
            ):
                with suppress(ProcessLookupError, PermissionError, OSError):
                    ws_os().killpg(pid, signal.SIGTERM)
            with (directory / "install.log").open("a") as stream:
                stream.write("\n[Simjecture] Setup stopped from Research tools.\n")

        def escalate() -> None:
            # Build tools occasionally ignore SIGTERM; do not leave them running.
            ws_time().sleep(8)
            if (
                isinstance(pid, int)
                and not isinstance(pid, bool)
                and pid > 1
                and not is_self_or_own_session(pid)
                and ws_alive(process)
            ):
                with suppress(ProcessLookupError, PermissionError, OSError):
                    ws_os().killpg(pid, signal.SIGKILL)

        ws_threading().Thread(target=escalate, daemon=True).start()
        return {"message": f"Stopping setup for {name}"}

    def start_install(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = text(payload, "name", 60)
        action = text(payload, "action", 20, "install")
        custom = (
            bool(re.fullmatch(r"custom-[0-9a-f]{12}", name))
            and (self.root / "custom-tools" / f"{name}.json").is_file()
        )
        if (name not in {c[0] for c in CATALOGUE} and not custom) or action not in {
            "install",
            "check",
        }:
            raise ValueError("Unknown installer action")
        if custom and action != "check":
            raise ValueError("Use agent-assisted setup to modify a custom installation")
        if name in {"solps", "jorek", "dina"} and action == "install":
            raise ValueError("Use Install with agent to prepare and register this solver")
        source = text(payload, "source", 4096)
        if action == "install" and name == "flash" and not source:
            raise ValueError("Choose an existing source directory for this tool")
        if source and not Path(source).expanduser().is_dir():
            raise ValueError("Source directory does not exist on this machine")
        descriptor = None
        if action == "check":
            card = next(
                (t for t in self._catalogue_cards(include_logs=False) if t["id"] == name), None
            )
            if card is None:
                raise ValueError("Unknown research tool")
            descriptor = card.get("path")
            if name in {"solps", "jorek", "dina"} and not descriptor:
                raise ValueError("No registered runtime yet; use Install with agent")
        with self.lock():
            directory = self.root / "tools" / name
            directory.mkdir(parents=True, exist_ok=True)
            if ws_alive(ws_load(directory / "job.json").get("process")):
                raise ValueError("This tool is already being installed or checked")
            previous = [
                directory / filename for filename in ("job.json", "result.json", "install.log")
            ]
            if any(path.is_file() and path.stat().st_size for path in previous):
                archive = directory / "attempts" / uuid.uuid4().hex
                archive.mkdir(parents=True)
                for path in previous:
                    if path.is_file():
                        ws_shutil().copy2(path, archive / path.name)
            (directory / "result.json").unlink(missing_ok=True)
            (directory / "progress.json").unlink(missing_ok=True)
            (directory / "install.log").write_text("")
            command = [
                sys.executable,
                "-m",
                "conjecture_solver.web.workspace",
                "--tool",
                name,
                "--action",
                action,
                "--directory",
                str(directory),
            ]
            if source:
                command += ["--source", str(Path(source).expanduser().resolve())]
            if descriptor:
                command += ["--descriptor", descriptor]
            from ..deployment import PROGRESS_FILE_ENV

            started = ws_time().time()
            process = ws_spawn(
                command,
                self.root,
                directory / "install.log",
                {PROGRESS_FILE_ENV: str(directory / "progress.json")},
            )
            ws_put(directory / "job.json", dict(process=process, action=action, started=started))
        return {"message": f"{action.capitalize()} started for {name}"}

    def register_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        from ..mvp_skills import MVPCapabilityRegistry

        name = text(payload, "name", 160)
        path = Path(text(payload, "path", 4096)).expanduser().resolve()
        registry = MVPCapabilityRegistry.discover(path)
        if not name or not registry.hashes:
            raise ValueError(
                "Provide a name and a directory containing valid capability descriptors"
            )
        for descriptor in path.glob("*.json"):
            config = ws_load(descriptor)
            runtime = (descriptor.parent / config.get("runtime_root", "missing")).resolve()
            mounted = f"/opt/acs-capabilities/{config['manifest']['name']}"
            executable = runtime / config["executable"]
            resolved = executable.resolve()
            visible_roots = [runtime, Path("/usr"), Path("/lib"), Path("/lib64")]
            visible_roots += [Path(target) for target in config.get("read_only_mounts", {})]
            if executable.is_symlink() and not any(
                resolved.is_relative_to(p) for p in visible_roots
            ):
                raise ValueError(
                    f"The executable links outside the capability runtime to {resolved}. "
                    "Use a self-contained managed environment; an external uv/venv Python "
                    "will not be present inside capability execution."
                )
            for key, value in config.get("environment", {}).items():
                if str(runtime) + "/" in value and str(runtime) not in config.get(
                    "read_only_mounts", {}
                ):
                    raise ValueError(
                        f"{key} refers to the host runtime path. Inside capability execution "
                        f"use {mounted} instead of {runtime}, then register and check again."
                    )
        record = dict(
            id="custom-" + uuid.uuid4().hex[:12],
            name=name,
            description="Locally registered research instrument",
            path=str(path),
            capabilities=registry.hashes,
        )
        with self.lock():
            directory = self.root / "custom-tools"
            directory.mkdir(exist_ok=True)
            ws_put(directory / f"{record['id']}.json", record)
        return record


    def run_tool_demo(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run the bundled offline example as a visible interactive simulation."""
        import shlex

        from ..deployment import DeploymentManager, resolve_project_root

        name = text(payload, "name", 60)
        if name == "warp-lbm":
            runtime = (
                DeploymentManager(resolve_project_root()).runtime_root / "warp-lbm-cylinder-1.0"
            )
            python, driver = runtime / "bin/python", runtime / "share/lbm_driver.py"
            if not python.is_file() or not driver.is_file():
                raise ValueError("Install Cylinder flow before running its example")
            project = self.create({"name": "Cylinder wake · GPU LBM"})
            env = "LD_LIBRARY_PATH=/usr/lib/wsl/lib " if Path("/dev/dxg").exists() else ""
            command = (
                env
                + "MPLBACKEND=Agg "
                + shlex.quote(str(python))
                + " "
                + shlex.quote(str(driver))
                + " --out cylinder-output"
            )
            simulation = self.start_simulation(
                project["id"],
                {"name": "Cylinder wake · Re=100", "command": command, "timeout_seconds": 180},
            )
            return {"project": project["id"], "simulation": simulation}
        if name != "iter-pack":
            raise ValueError("No bundled demo for this tool")
        manager = DeploymentManager(resolve_project_root())
        runtime = manager.runtime_root / "iter-pack-1.0"
        python = runtime / "bin/python"
        if not python.is_file() or not (runtime / "share/build-record.json").is_file():
            raise ValueError("Install the ITER pack before running its demo")
        project = self.create({"name": "ITER diagnostics demo"})
        directory = self.directory(project["id"])
        source = manager.project_root / "skills/iter-pack/examples/diagnostics_demo.py"
        ws_shutil().copyfile(source, directory / "files/diagnostics_demo.py")
        simulation = self.start_simulation(
            project["id"],
            {
                "name": "CHERAB and IMAS numerical demo",
                "command": "OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MPLBACKEND=Agg "
                + shlex.quote(str(python))
                + " diagnostics_demo.py",
                "timeout_seconds": 120,
            },
        )
        return {"project": project["id"], "simulation": simulation}


def _write_install_result(directory: Path, payload: dict[str, Any]) -> bool:
    """Persist installer result unless stop_install() already marked the job cancelled."""
    from .workspace import Workspace

    lock_cm = (
        Workspace(directory.parent.parent).lock()
        if directory.parent.name == "tools" and directory.parent.parent.is_dir()
        else nullcontext()
    )
    with lock_cm:
        job = ws_load(directory / "job.json")
        if isinstance(job, dict) and job.get("cancelled"):
            return False
        ws_put(directory / "result.json", payload)
        return True


def run_tool_cli() -> int:
    import argparse

    from ..deployment import (
        DeploymentManager,
        DeploymentProfile,
        report_install_stage,
        resolve_project_root,
    )

    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", required=True)
    parser.add_argument("--action", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--source")
    parser.add_argument("--descriptor", type=Path)
    args = parser.parse_args()
    started = ws_time().monotonic()
    if args.action == "check":
        report_install_stage("verify", "Running readiness checks")
    manager = DeploymentManager(resolve_project_root())
    try:
        if args.action == "check" and args.descriptor:
            from ..mvp_skills import MVPCapabilityInstallation

            descriptors = (
                sorted(args.descriptor.glob("*.json"))
                if args.descriptor.is_dir()
                else [args.descriptor]
            )
            if not descriptors:
                raise ValueError("The registered tool directory is empty")
            details = []
            for descriptor in descriptors:
                installation = MVPCapabilityInstallation.read(descriptor)
                details.append(manager._probe_capability(installation))
            result = dict(
                ready=True,
                profile=args.tool,
                descriptor=str(args.descriptor.resolve()),
                detail="; ".join(details),
            )
            if not _write_install_result(args.directory, result):
                return 1
            record_setup_duration(args.directory, args.action, started, ready=True, changed=True)
            print(json.dumps(result, indent=2), flush=True)
            return 0
        report = (
            manager.doctor(args.tool, probe=True)
            if args.action == "check"
            else manager.install(DeploymentProfile(args.tool), source=args.source)
        )
        if not _write_install_result(args.directory, report.model_dump(mode="json")):
            return 1
        record_setup_duration(
            args.directory,
            args.action,
            started,
            ready=report.ready,
            # An install that found an already-ready runtime says nothing about build time.
            changed=report.changed or args.action == "check",
        )
        print(report.model_dump_json(indent=2), flush=True)
        return 0 if report.ready else 1
    except Exception as error:
        if _write_install_result(
            args.directory,
            dict(
                ready=False,
                error=str(error),
                descriptor=str(args.descriptor.resolve()) if args.descriptor else None,
            ),
        ):
            record_setup_duration(args.directory, args.action, started, ready=False, changed=False)
        print(str(error), flush=True)
        return 1
