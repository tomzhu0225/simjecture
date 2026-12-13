"""Execution machine registry, readiness checks, and provisioning lifecycle."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .execution_bootstrap import BOOTSTRAP, HOST_SETUP, build_source_bundle
from .execution_transport import (
    Transport,
    WorkerUnavailable,
    _pool_attr,
    profile_identity,
    ssh_endpoint,
)
from .worker_protocol import (
    PROTOCOL,
    Machine,
    contained,
    fingerprint,
    load,
    lock,
    private_put,
)


def _safe_load_receipt(path: str | Path) -> dict[str, Any]:
    try:
        data = load(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class MachineRegistry:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()

    def path(self, identifier: str) -> Path:
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-z][a-z0-9-]{0,39}", identifier
        ):
            raise ValueError("Invalid machine ID")
        return self.root / "profiles" / f"{identifier}.json"

    def machine(self, identifier: str) -> Machine:
        value = load(self.path(identifier))
        if not value or "machine" not in value:
            raise ValueError("Unknown execution machine")
        return Machine.model_validate(value["machine"])

    def transport(
        self, identifier: str, *, frozen: Mapping[str, Any] | None = None
    ) -> Transport:
        machine = self.machine(identifier)
        if frozen:
            current = machine.model_dump(mode="json")
            routing = ("id", "kind", "host", "port", "user", "root", "run_as")
            if any(current[key] != frozen["profile"][key] for key in routing):
                raise ValueError("Execution machine routing changed; create a new study")
            # Keep the original program/config while allowing credential/socket renewal.
            machine = Machine.model_validate(
                frozen["profile"]
                | {key: current[key] for key in ("identity_file", "control_path", "known_hosts")}
            )
        secret = load(self.root / ".private" / f"{identifier}.json").get("password")
        return Transport(machine.model_dump(mode="json"), secret)

    def save(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        # Passwords never enter public profiles, worker specs, study manifests or exports.
        if not isinstance(payload, Mapping):
            raise ValueError("Machine profile payload must be a JSON object")
        data = dict(payload)
        password = data.pop("password", None)
        if password is not None and not isinstance(password, str):
            raise ValueError("SSH password must be a string")
        machine = Machine.model_validate(data)
        clock = _pool_attr("time", time)
        with lock(self.root):
            if machine.kind == "ssh" and machine.automatic_setup and not machine.known_hosts:
                key_file = contained(self.root, ".private/known_hosts")
                key_file.parent.mkdir(mode=0o700, exist_ok=True)
                key_file.touch(mode=0o600, exist_ok=True)
                machine.known_hosts = str(key_file)
            old = load(self.path(machine.id))
            value = machine.model_dump(mode="json")
            routing = ("kind", "host", "port", "user", "root", "run_as")
            if (
                old
                and "machine" in old
                and any(old["machine"][key] != value[key] for key in routing)
            ):
                now = clock.time()
                for entry in load(self.root / "allocations.json").values():
                    if not isinstance(entry, Mapping) or entry.get("machine") != machine.id:
                        continue
                    entry_deadline = entry.get("deadline")
                    if (
                        isinstance(entry_deadline, (int, float))
                        and not isinstance(entry_deadline, bool)
                        and float(entry_deadline) <= now
                    ):
                        continue
                    receipt = entry.get("receipt")
                    receipt_state = _safe_load_receipt(receipt) if receipt else {}
                    created = entry.get("created_at", 0)
                    recent = (
                        isinstance(created, (int, float))
                        and not isinstance(created, bool)
                        and (now - float(created)) < 60
                    )
                    if receipt_state.get("status") in {"queued", "running"} or (
                        not receipt_state and recent
                    ):
                        raise ValueError("Drain active studies before changing machine routing")
            unchanged = (
                bool(old)
                and "machine" in old
                and Machine.model_validate(old["machine"]).model_dump(mode="json") == value
            )
            private_put(
                self.path(machine.id),
                {
                    "machine": value,
                    "probe": old.get("probe") if unchanged else None,
                    **{key: old[key] for key in ("hardware", "availability") if key in old},
                },
            )
            if password is not None:
                private_put(self.root / ".private" / f"{machine.id}.json", {"password": password})
        return self.public(machine.id)

    def public(self, identifier: str) -> dict[str, Any]:
        record = load(self.path(identifier))
        secret = load(self.root / ".private" / f"{identifier}.json")
        preparation = load(self.root / "preparation" / identifier / "state.json")
        if preparation.get("status") == "working" and preparation.get("process"):
            from .mvp_launch import ProcessIdentity, process_identity_matches

            if not process_identity_matches(ProcessIdentity.model_validate(preparation["process"])):
                preparation.update(status="failed", error="Worker preparation process interrupted")
        log = self.root / "preparation" / identifier / "prepare.log"
        if log.is_file():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4000))
                preparation["log"] = stream.read().decode(errors="replace")
        return record | {"has_password": bool(secret.get("password")), "preparation": preparation}

    def catalogue(self) -> list[dict[str, Any]]:
        return [self.public(p.stem) for p in sorted((self.root / "profiles").glob("*.json"))]

    def _record_probe(
        self,
        identifier: str,
        transport: Transport,
        result: dict[str, Any],
        started: float,
    ) -> dict[str, Any]:
        clock = _pool_attr("time", time)
        if result.get("protocol") != PROTOCOL:
            raise ValueError("Worker protocol is incompatible")
        if abs(result["clock"] - clock.time()) > 30:
            raise ValueError("Worker clock differs by more than 30 seconds; synchronize it first")
        if not result["execution"]["available"]:
            raise ValueError(result["execution"]["reason"])
        if result["capacity"] != transport.machine.config.model_dump(mode="json"):
            raise ValueError("Worker configuration differs; prepare the selected profile first")
        path = self.path(identifier)
        with lock(self.root):
            record = load(path)
            if not record or "machine" not in record:
                raise ValueError("Unknown execution machine")
            if Machine.model_validate(record["machine"]).model_dump(
                mode="json"
            ) != transport.machine.model_dump(mode="json"):
                raise ValueError("Machine profile changed during readiness check; check again")
            now = clock.time()
            record.update(probe=result, checked_at=now, error=None)
            record["availability"] = {
                "online": True,
                "status": "ready",
                "checked_at": now,
                "latency_ms": round((clock.monotonic() - started) * 1000),
            }
            private_put(path, record)
        return self.public(identifier)

    def check(self, identifier: str) -> dict[str, Any]:
        clock = _pool_attr("time", time)
        transport = self.transport(identifier)
        started = clock.monotonic()
        try:
            result = transport.call("probe", timeout=60)
        except (WorkerUnavailable, ValueError) as error:
            with lock(self.root):
                path = self.path(identifier)
                record = load(path)
                if record and "machine" in record:
                    record.update(error=str(error), checked_at=clock.time())
                    private_put(path, record)
            raise
        return self._record_probe(identifier, transport, result, started)

    def prepare(self, identifier: str) -> dict[str, Any]:
        from importlib.metadata import version

        clock = _pool_attr("time", time)
        self._preparation_phase(identifier, "Connecting and inspecting the host")
        transport = self.transport(identifier)
        if transport.machine.kind == "ssh" and transport.machine.automatic_setup:
            from .machine_setup import DISCOVER

            detected = transport.run(["python3", "-c", DISCOVER], {}, login_user=True)
            options = transport.machine.automatic_setup
            profile = transport.machine.model_dump(mode="json")
            profile["run_as"] = options.run_as or ("simjecture" if detected["uid"] == 0 else None)
            profile["root"] = options.root or (
                f"/var/lib/simjecture/workers/{identifier}"
                if detected["uid"] == 0
                else str(Path(detected["home"]) / ".local/share/simjecture/workers" / identifier)
            )
            self.save(profile)
            transport = self.transport(identifier)
        if transport.machine.kind == "ssh":
            transport.run(
                ["python3", "-c", _pool_attr("HOST_SETUP", HOST_SETUP)],
                {
                    "root": transport.machine.root,
                    "run_as": transport.machine.run_as,
                    "backend": transport.machine.config.execution_backend,
                },
                timeout=600,
                login_user=True,
            )
            source_bytes = build_source_bundle()
            self._preparation_phase(identifier, "Preparing the private Python environment")
            installed = transport.run(
                ["python3", "-c", _pool_attr("BOOTSTRAP", BOOTSTRAP)],
                {
                    "root": transport.machine.root,
                    "source": base64.b64encode(source_bytes).decode(),
                    "package_version": version("simjecture"),
                },
                timeout=600,
            )
            machine = transport.machine.model_dump(mode="json") | {"python": installed["python"]}
            self.save(machine)
            transport = self.transport(identifier)
            if transport.machine.automatic_setup:
                from .machine_setup import INSTALL_BACKEND

                self._preparation_phase(identifier, "Detecting hardware and execution environment")
                suggested = transport.call("suggest_configuration", timeout=15)
                options = transport.machine.automatic_setup
                config = transport.machine.config.model_dump(mode="json")
                for key in ("cpus", "memory_mb", "max_jobs", "gpu_ids"):
                    override = getattr(options, key)
                    config[key] = override if override is not None else suggested[key]
                config["capabilities"] = options.capabilities
                config["execution_backend"] = (
                    options.execution_backend
                    if options.execution_backend != "auto"
                    else suggested.get("execution_backend") or "proot-cooperative"
                )
                transport.run(
                    ["python3", "-c", INSTALL_BACKEND],
                    {"backend": config["execution_backend"]},
                    timeout=600,
                    login_user=True,
                )
                machine = transport.machine.model_dump(mode="json") | {"config": config}
                self.save(machine)
                with lock(self.root):
                    path = self.path(identifier)
                    record = load(path)
                    if not record or "machine" not in record:
                        raise ValueError("Unknown execution machine")
                    record["hardware"] = suggested["hardware"]
                    private_put(path, record)
                transport = self.transport(identifier)
        self._preparation_phase(identifier, "Verifying the experiment launcher")
        started = clock.monotonic()
        try:
            configured = transport.call(
                "configure", timeout=60, config=transport.machine.config.model_dump(mode="json")
            )
        except (WorkerUnavailable, ValueError) as error:
            with lock(self.root):
                path = self.path(identifier)
                record = load(path)
                if record and "machine" in record:
                    record.update(error=str(error), checked_at=clock.time())
                    private_put(path, record)
            raise
        if isinstance(configured, dict) and {"protocol", "clock", "execution", "capacity"}.issubset(
            configured
        ):
            return self._record_probe(identifier, transport, configured, started)
        return self.check(identifier)

    def _preparation_phase(self, identifier: str, message: str) -> None:
        clock = _pool_attr("time", time)
        with lock(self.root):
            path = self.root / "preparation" / identifier / "state.json"
            state = load(path)
            if state.get("status") == "working":
                state.update(phase=message, updated_at=clock.time())
                private_put(path, state)

    def freeze(self, identifiers: Sequence[str]) -> dict[str, Any]:
        if not identifiers or len(set(identifiers)) != len(identifiers):
            raise ValueError("Choose distinct execution machines")
        endpoints = [ssh_endpoint(self.machine(i).model_dump(mode="json")) for i in identifiers]
        ssh = [e for e in endpoints if e is not None]
        if len(ssh) != len(set(ssh)):
            raise ValueError(
                "Choose one execution profile per SSH endpoint, not duplicate host capacity"
            )
        workers: dict[str, Any] = {}
        capabilities: dict[str, Any] = {}
        for identifier in identifiers:
            record = self.check(identifier)
            profile, probe = record["machine"], record["probe"]
            workers[identifier] = {
                "profile": profile,
                "profile_sha256": fingerprint(profile_identity(profile)),
                "probe": probe,
            }
            for name, descriptor in probe["capabilities"].items():
                alias = f"{name}--at-{identifier}"
                capabilities[alias] = {
                    "machine": identifier,
                    "worker_capability": name,
                    "runtime_sha256": descriptor["contract_sha256"],
                    "descriptor": descriptor,
                }
        return {
            "protocol": PROTOCOL,
            "registry": str(self.root),
            "workers": workers,
            "capabilities": capabilities,
        }

    def worker_status(self, identifier: str) -> dict[str, Any]:
        return self.transport(identifier).call("status", timeout=10)

    def start_prepare(self, identifier: str) -> dict[str, str]:
        from .mvp_launch import ProcessIdentity, process_identity_matches, read_process_identity

        self.machine(identifier)
        directory = self.root / "preparation" / identifier
        sp = _pool_attr("subprocess", subprocess)
        with lock(self.root):
            current = load(directory / "state.json")
            if current.get("process") and process_identity_matches(
                ProcessIdentity.model_validate(current["process"])
            ):
                return {"message": "Worker preparation is already running"}
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            src_root = str(Path(__file__).resolve().parents[1])
            existing_pythonpath = os.environ.get("PYTHONPATH")
            pythonpath = (
                f"{src_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else src_root
            )
            cmd = [
                sys.executable,
                "-m",
                "conjecture_solver.execution_pool",
                "--registry",
                str(self.root),
                "prepare-job",
                identifier,
            ]
            with (directory / "prepare.log").open("w") as log:
                child = sp.Popen(
                    cmd,
                    stdout=log,
                    stderr=log,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=dict(os.environ, PYTHONPATH=pythonpath),
                )
            process = read_process_identity(child.pid, argv=cmd)
            private_put(
                directory / "state.json",
                {
                    "status": "working",
                    "process": process.model_dump(mode="json") if process else None,
                },
            )
        return {"message": "Worker preparation started"}

    def prepare_job(self, identifier: str) -> dict[str, Any]:
        clock = _pool_attr("time", time)
        directory = self.root / "preparation" / identifier
        try:
            self.prepare(identifier)
            state: dict[str, Any] = {"status": "ready", "finished_at": clock.time()}
        except Exception as error:
            state = {"status": "failed", "error": str(error), "finished_at": clock.time()}
        with lock(self.root):
            current = load(directory / "state.json")
            private_put(directory / "state.json", current | state)
        return state
