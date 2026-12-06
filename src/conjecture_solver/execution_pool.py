"""Local/SSH machine registry and durable experiment transport."""

import base64
import fcntl
import hashlib
import io
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from .worker_protocol import (
    ACTIVE,
    CHUNK_BYTES,
    PROTOCOL,
    TERMINAL,
    Experiment,
    Machine,
    Resources,
    checksum,
    contained,
    fingerprint,
    load,
    lock,
    private_put,
    put,
)


class WorkerUnavailable(RuntimeError):
    """Transport uncertainty does not establish experiment failure."""


class WorkerTimeout(WorkerUnavailable):
    """The request deadline expired without a confirmed response."""


class CollectionCancelled(WorkerUnavailable):
    """Artifact collection was stopped without changing the worker outcome."""


def profile_identity(profile):
    return {
        key: value
        for key, value in profile.items()
        if key not in {"identity_file", "control_path", "known_hosts"}
    }


def ssh_endpoint(profile):
    """Alternative execution profiles must not double-count one SSH host."""
    if profile.get("kind") != "ssh":
        return None
    return (profile["host"].lower().rstrip("."), profile.get("port", 22))


class Transport:
    def __init__(self, machine, password=None):
        self.machine = Machine.model_validate(machine)
        self.password = password

    def command(self, argv, *, login_user=False):
        if self.machine.run_as and not login_user:
            argv = ["runuser", "-u", self.machine.run_as, "--", *argv]
        if self.machine.kind == "local":
            return argv
        binary = shutil.which("ssh")
        if not binary:
            raise ValueError("Install the OpenSSH client to connect execution workers")
        arguments = [
            binary,
            "-T",
            "-p",
            str(self.machine.port),
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=accept-new"
            if self.machine.automatic_setup
            else "StrictHostKeyChecking=yes",
            "-o",
            "ServerAliveInterval=10",
            "-o",
            "ServerAliveCountMax=2",
            "-o",
            "LogLevel=ERROR",
        ]
        if self.machine.user:
            arguments += ["-l", self.machine.user]
        if self.machine.identity_file:
            arguments += [
                "-i",
                str(Path(self.machine.identity_file).expanduser()),
                "-o",
                "IdentitiesOnly=yes",
            ]
        if self.machine.known_hosts:
            arguments += ["-o", f"UserKnownHostsFile={self.machine.known_hosts}"]
        control_path = self.machine.control_path
        if not control_path:
            sockets = Path(tempfile.gettempdir()) / f"simjecture-ssh-{os.getuid()}"
            sockets.mkdir(mode=0o700, exist_ok=True)
            if sockets.is_symlink() or sockets.stat().st_uid != os.getuid():
                raise ValueError("SSH socket directory must belong to the coordinator user")
            sockets.chmod(0o700)
            control_path = str(
                sockets
                / fingerprint(
                    {
                        key: getattr(self.machine, key)
                        for key in ("host", "port", "user", "identity_file", "known_hosts")
                    }
                )[:32]
            )
            arguments += ["-o", "ControlMaster=auto", "-o", "ControlPersist=60"]
        arguments += ["-S", control_path]
        arguments += [
            "-o",
            "BatchMode=no" if self.password else "BatchMode=yes",
            self.machine.host,
            shlex.join(argv),
        ]
        return arguments

    def run(self, argv, payload, *, timeout=20, login_user=False):
        env = dict(os.environ)
        askpass_directory = None
        if self.password:
            askpass_directory = tempfile.TemporaryDirectory(prefix="simjecture-ssh-askpass-")
            askpass = Path(askpass_directory.name) / "askpass.sh"
            askpass.write_text(
                "#!/bin/sh\nexec "
                + shlex.join([sys.executable, str(Path(__file__).with_name("ssh_askpass.py"))])
                + ' "$@"\n'
            )
            askpass.chmod(0o700)
            env.update(
                SIMJECTURE_SSH_PASSWORD=self.password,
                SSH_ASKPASS=str(askpass),
                SSH_ASKPASS_REQUIRE="force",
                DISPLAY="simjecture-worker",
            )
        try:
            result = subprocess.run(
                self.command(argv, login_user=login_user),
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                start_new_session=True,
            )
        except subprocess.TimeoutExpired as error:
            raise WorkerTimeout(
                f"Worker {self.machine.id} request timed out after {timeout:g} seconds; "
                "response unconfirmed"
            ) from error
        except OSError as error:
            raise WorkerUnavailable(
                f"Worker {self.machine.id} transport could not start (errno {error.errno})"
            ) from error
        finally:
            if askpass_directory:
                askpass_directory.cleanup()
        try:
            envelope = json.loads(result.stdout)
            if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
                raise ValueError("Invalid worker envelope")
            if envelope["ok"] and (result.returncode != 0 or "result" not in envelope):
                raise ValueError("Invalid worker success envelope")
        except ValueError as error:
            # Bound diagnostics; OpenSSH errors contain no password arguments.
            detail = (
                result.stderr[-1000:].replace(self.password, "[redacted]")
                if self.password
                else result.stderr[-1000:]
            )
            detail = detail or f"invalid response (exit {result.returncode})"
            raise WorkerUnavailable(f"Worker {self.machine.id}: {detail}") from error
        if not envelope.get("ok"):
            raise ValueError(envelope.get("error", "Worker rejected the request"))
        return envelope["result"]

    def call(self, method, *, timeout=20, **arguments):
        result = self.run(
            [
                self.machine.python,
                "-m",
                "conjecture_solver.execution_worker",
                "--root",
                self.machine.root,
            ],
            {"protocol": PROTOCOL, "method": method, "arguments": arguments},
            timeout=timeout,
        )
        # Bootstrap scripts may return scalar results; worker RPC methods may not.
        if not isinstance(result, dict):
            raise WorkerUnavailable(f"Worker {self.machine.id}: invalid RPC result")
        return result


# Runs against the installed worker's existing fetch method, including old workers.
# Requests still pass through its terminal-receipt, contained-path and size checks.
_FETCH_STREAM = r"""
import base64, json, sys
from conjecture_solver.execution_worker import Worker
request = json.load(sys.stdin)
worker = Worker(request["root"])
offset = request["offset"]
while offset < request["bytes"]:
    try:
        result = worker.fetch(request["job"], request["name"], offset, request["length"])
        data = base64.b64decode(result["data"], validate=True)
        if not data:
            raise ValueError("Empty artifact chunk")
        print(json.dumps({"ok": True, "result": result}), flush=True)
        offset += len(data)
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}), flush=True)
        sys.exit(1)
"""


def _stream_fetch(
    transport, job, name, metadata, offset, *, timeout=60, deadline=None, should_stop=None
):
    """Read bounded JSON frames from one SSH process; stop after stalled frames."""
    env = dict(os.environ)
    askpass_directory = None
    if transport.password:
        askpass_directory = tempfile.TemporaryDirectory(prefix="simjecture-ssh-askpass-")
        askpass = Path(askpass_directory.name) / "askpass.sh"
        askpass.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([sys.executable, str(Path(__file__).with_name("ssh_askpass.py"))])
            + ' "$@"\n'
        )
        askpass.chmod(0o700)
        env.update(
            SIMJECTURE_SSH_PASSWORD=transport.password,
            SSH_ASKPASS=str(askpass),
            SSH_ASKPASS_REQUIRE="force",
            DISPLAY="simjecture-worker",
        )
    process = None
    try:
        with tempfile.TemporaryFile() as errors:
            try:
                process = subprocess.Popen(
                    transport.command([transport.machine.python, "-u", "-c", _FETCH_STREAM]),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    env=env,
                    start_new_session=True,
                )
                request = dict(
                    root=transport.machine.root,
                    job=job,
                    name=name,
                    offset=offset,
                    bytes=metadata["bytes"],
                    length=CHUNK_BYTES,
                )
                process.stdin.write(json.dumps(request).encode())
                process.stdin.close()
            except OSError as error:
                raise WorkerUnavailable("Could not start artifact stream") from error
            selector = selectors.DefaultSelector()
            try:
                selector.register(process.stdout, selectors.EVENT_READ)
                pending = bytearray()
                frame_deadline = time.monotonic() + timeout
                while offset < metadata["bytes"]:
                    if should_stop and should_stop():
                        raise CollectionCancelled("Artifact collection cancelled")
                    remaining = frame_deadline - time.monotonic()
                    if deadline is not None:
                        remaining = min(remaining, deadline - time.time())
                    if remaining <= 0:
                        raise WorkerTimeout(
                            "Artifact stream deadline expired; response unconfirmed"
                        )
                    if not selector.select(min(remaining, 1) if should_stop else remaining):
                        continue
                    data = os.read(process.stdout.fileno(), 262144)
                    if not data:
                        raise WorkerUnavailable("Artifact stream ended before completion")
                    pending.extend(data)
                    while b"\n" in pending:
                        line, _, rest = pending.partition(b"\n")
                        pending = bytearray(rest)
                        try:
                            envelope = json.loads(line)
                        except (ValueError, UnicodeDecodeError) as error:
                            raise WorkerUnavailable("Invalid artifact stream response") from error
                        if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
                            raise WorkerUnavailable("Invalid artifact stream envelope")
                        if not envelope["ok"]:
                            raise ValueError(
                                "Worker rejected artifact stream: "
                                + (
                                    str(envelope.get("error")).replace(
                                        transport.password, "[redacted]"
                                    )
                                    if transport.password
                                    else str(envelope.get("error"))
                                )
                            )
                        chunk = envelope.get("result")
                        if not isinstance(chunk, dict):
                            raise WorkerUnavailable("Invalid artifact stream chunk")
                        if should_stop and should_stop():
                            raise CollectionCancelled("Artifact collection cancelled")
                        if deadline is not None and time.time() >= deadline:
                            raise WorkerTimeout("Artifact collection deadline expired")
                        yield chunk
                        offset += len(base64.b64decode(chunk["data"], validate=True))
                        frame_deadline = time.monotonic() + timeout
                    if len(pending) > 2 * CHUNK_BYTES:
                        raise WorkerUnavailable("Oversized artifact stream frame")
            finally:
                selector.close()
    finally:
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=2)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if process.stdout:
                process.stdout.close()
        if askpass_directory:
            askpass_directory.cleanup()


HOST_SETUP = r"""
import json, os, pathlib, pwd, shutil, subprocess, sys
request = json.load(sys.stdin)
user = request.get("run_as")
if user:
    if os.geteuid() != 0:
        raise ValueError("Run-as provisioning requires a root SSH login")
    try: account = pwd.getpwnam(user)
    except KeyError:
        subprocess.run(["useradd","--system","--create-home","--home-dir","/var/lib/"+user,
                        "--shell","/usr/sbin/nologin",user], check=True,
                       stdout=sys.stderr, stderr=sys.stderr)
        account = pwd.getpwnam(user)
    root = pathlib.Path(request["root"])
    root.mkdir(parents=True,exist_ok=True)
    os.chown(root,account.pw_uid,account.pw_gid)
needed = "proot" if request["backend"] == "proot-cooperative" else "bwrap"
if request["backend"] != "process-cooperative" and not shutil.which(needed):
    if os.geteuid() != 0 or not shutil.which("apt-get"):
        raise ValueError("Install "+needed+" before preparing this worker")
    subprocess.run(["apt-get","update"],check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run(["apt-get","install","-y","proot" if needed=="proot" else "bubblewrap"],
                   check=True,stdout=sys.stderr,stderr=sys.stderr)
print(json.dumps({"ok":True,"result":{"ready":True}}))
"""

BOOTSTRAP = r"""
import base64, hashlib, io, json, os, pathlib, shutil, subprocess, sys, urllib.request, zipfile
request = json.load(sys.stdin)
root = pathlib.Path(request["root"])
root.mkdir(parents=True,exist_ok=True)
os.chdir(root)
bundle = base64.b64decode(request["source"])
digest = hashlib.sha256(bundle + request["package_version"].encode()).hexdigest()
program = root / "programs" / digest
program.mkdir(parents=True, exist_ok=True)
source = program / "source"
source.mkdir(exist_ok=True)
with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
    for entry in archive.infolist():
        path = pathlib.Path(entry.filename)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Unsafe worker source bundle")
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(entry))
        if path.name == "ssh_askpass.py": target.chmod(0o755)
venv = program / "venv"
python = venv / "bin/python"
if not (program / "install-complete").exists():
    uv = shutil.which("uv")
    if not uv and (root / "bootstrap/bin/uv").is_file():
        uv = str(root / "bootstrap/bin/uv")
    if not uv:
        bootstrap = root / "bootstrap"
        bootstrap.mkdir(exist_ok=True)
        installer = bootstrap / "uv-install.sh"
        if shutil.which("curl"):
            subprocess.run(["curl","--fail","--location","--silent","--show-error",
                            "--retry","3","--connect-timeout","20","--max-time","120",
                            "--output",str(installer),"https://astral.sh/uv/install.sh"],
                           check=True,stdout=sys.stderr,stderr=sys.stderr)
        else:
            download = urllib.request.Request("https://astral.sh/uv/install.sh",
                                               headers={"User-Agent":"simjecture-worker"})
            with urllib.request.urlopen(download,timeout=60) as response:
                installer.write_bytes(response.read())
        environment = dict(os.environ, UV_INSTALL_DIR=str(bootstrap / "bin"), UV_NO_MODIFY_PATH="1")
        subprocess.run(["sh",str(installer)],env=environment,check=True,
                       stdout=sys.stderr,stderr=sys.stderr)
        uv = str(bootstrap / "bin/uv")
    environment = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(root / "python"),
                       UV_CACHE_DIR=str(root / "cache"), UV_NO_CONFIG="1")
    if not python.exists():
        subprocess.run([uv,"venv","--python","3.12","--python-preference","only-managed",str(venv)],
                       env=environment,check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run([uv,"pip","install","--python",str(python),
                    "simjecture[process,flash-demo]=="+request["package_version"]],env=environment,
                   check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run([str(python), "-c",
      "import sysconfig,pathlib; pathlib.Path(sysconfig.get_paths()['purelib'],"
      "'simjecture-worker-source.pth').write_text("
      + repr("import sys; sys.path.insert(0, " + repr(str(source)) + ")\n") + ")"], check=True)
    subprocess.run([str(python),"-c","import numpy,h5py,psutil,pydantic"],check=True)
    (program / "install-complete").write_text(digest)
print(json.dumps({"ok":True,"result":{"python":str(python),
                 "source_sha256":hashlib.sha256(bundle).hexdigest(),"program_sha256":digest}}))
"""


class MachineRegistry:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    def path(self, identifier):
        if not isinstance(identifier, str) or not __import__("re").fullmatch(
            r"[a-z][a-z0-9-]{0,39}", identifier
        ):
            raise ValueError("Invalid machine ID")
        return self.root / "profiles" / f"{identifier}.json"

    def machine(self, identifier):
        value = load(self.path(identifier))
        if not value:
            raise ValueError("Unknown execution machine")
        return Machine.model_validate(value["machine"])

    def transport(self, identifier, *, frozen=None):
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

    def save(self, payload):
        # Passwords never enter public profiles, worker specs, study manifests or exports.
        payload = dict(payload)
        password = payload.pop("password", None)
        machine = Machine.model_validate(payload)
        with lock(self.root):
            if machine.kind == "ssh" and machine.automatic_setup and not machine.known_hosts:
                key_file = contained(self.root, ".private/known_hosts")
                key_file.parent.mkdir(mode=0o700, exist_ok=True)
                key_file.touch(mode=0o600, exist_ok=True)
                machine.known_hosts = str(key_file)
            old = load(self.path(machine.id))
            value = machine.model_dump(mode="json")
            routing = ("kind", "host", "port", "user", "root", "run_as")
            if old and any(old["machine"][key] != value[key] for key in routing):
                for entry in load(self.root / "allocations.json").values():
                    if entry["machine"] == machine.id and (
                        load(entry["receipt"]).get("status") in {"queued", "running"}
                        or (
                            not Path(entry["receipt"]).exists()
                            and time.time() - entry["created_at"] < 60
                        )
                    ):
                        raise ValueError("Drain active studies before changing machine routing")
            private_put(
                self.path(machine.id),
                {
                    "machine": value,
                    "probe": old.get("probe")
                    if old
                    and Machine.model_validate(old["machine"]).model_dump(mode="json") == value
                    else None,
                    **{key: old[key] for key in ("hardware", "availability") if key in old},
                },
            )
            if password is not None:
                private_put(self.root / ".private" / f"{machine.id}.json", {"password": password})
        return self.public(machine.id)

    def public(self, identifier):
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

    def catalogue(self):
        return [self.public(p.stem) for p in sorted((self.root / "profiles").glob("*.json"))]

    def _record_probe(self, identifier, transport, result, started):
        if result.get("protocol") != PROTOCOL:
            raise ValueError("Worker protocol is incompatible")
        if abs(result["clock"] - time.time()) > 30:
            raise ValueError("Worker clock differs by more than 30 seconds; synchronize it first")
        if not result["execution"]["available"]:
            raise ValueError(result["execution"]["reason"])
        if result["capacity"] != transport.machine.config.model_dump(mode="json"):
            raise ValueError("Worker configuration differs; prepare the selected profile first")
        path = self.path(identifier)
        with lock(self.root):
            record = load(path)
            if Machine.model_validate(record["machine"]).model_dump(
                mode="json"
            ) != transport.machine.model_dump(mode="json"):
                raise ValueError("Machine profile changed during readiness check; check again")
            record.update(probe=result, checked_at=time.time(), error=None)
            record["availability"] = {
                "online": True,
                "status": "ready",
                "checked_at": time.time(),
                "latency_ms": round((time.monotonic() - started) * 1000),
            }
            private_put(path, record)
        return self.public(identifier)

    def check(self, identifier):
        transport = self.transport(identifier)
        started = time.monotonic()
        try:
            result = transport.call("probe", timeout=60)
        except (WorkerUnavailable, ValueError) as error:
            with lock(self.root):
                path = self.path(identifier)
                record = load(path)
                record.update(error=str(error), checked_at=time.time())
                private_put(path, record)
            raise
        return self._record_probe(identifier, transport, result, started)

    def prepare(self, identifier):
        from importlib.metadata import version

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
                ["python3", "-c", HOST_SETUP],
                {
                    "root": transport.machine.root,
                    "run_as": transport.machine.run_as,
                    "backend": transport.machine.config.execution_backend,
                },
                timeout=600,
                login_user=True,
            )
            source = io.BytesIO()
            with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(Path(__file__).parent.rglob("*.py")):
                    if "__pycache__" not in path.parts and "builtin_skills" not in path.parts:
                        entry = zipfile.ZipInfo(
                            "conjecture_solver/" + str(path.relative_to(Path(__file__).parent))
                        )
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        archive.writestr(entry, path.read_bytes())
            self._preparation_phase(identifier, "Preparing the private Python environment")
            installed = transport.run(
                ["python3", "-c", BOOTSTRAP],
                {
                    "root": transport.machine.root,
                    "source": base64.b64encode(source.getvalue()).decode(),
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
                    config[key] = (
                        getattr(options, key)
                        if getattr(options, key) is not None
                        else suggested[key]
                    )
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
                    record["hardware"] = suggested["hardware"]
                    private_put(path, record)
                transport = self.transport(identifier)
        self._preparation_phase(identifier, "Verifying the experiment launcher")
        started = time.monotonic()
        try:
            configured = transport.call(
                "configure", timeout=60, config=transport.machine.config.model_dump(mode="json")
            )
        except (WorkerUnavailable, ValueError) as error:
            with lock(self.root):
                path = self.path(identifier)
                record = load(path)
                record.update(error=str(error), checked_at=time.time())
                private_put(path, record)
            raise
        if isinstance(configured, dict) and {"protocol", "clock", "execution", "capacity"}.issubset(
            configured
        ):
            return self._record_probe(identifier, transport, configured, started)
        return self.check(identifier)

    def _preparation_phase(self, identifier, message):
        with lock(self.root):
            path = self.root / "preparation" / identifier / "state.json"
            state = load(path)
            if state.get("status") == "working":
                state.update(phase=message, updated_at=time.time())
                private_put(path, state)

    def freeze(self, identifiers):
        if not identifiers or len(set(identifiers)) != len(identifiers):
            raise ValueError("Choose distinct execution machines")
        endpoints = [ssh_endpoint(self.machine(i).model_dump(mode="json")) for i in identifiers]
        ssh = [e for e in endpoints if e is not None]
        if len(ssh) != len(set(ssh)):
            raise ValueError(
                "Choose one execution profile per SSH endpoint, not duplicate host capacity"
            )
        workers, capabilities = {}, {}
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

    def worker_status(self, identifier):
        return self.transport(identifier).call("status", timeout=10)

    def start_prepare(self, identifier):
        from .mvp_launch import ProcessIdentity, process_identity_matches, read_process_identity

        self.machine(identifier)
        directory = self.root / "preparation" / identifier
        with lock(self.root):
            current = load(directory / "state.json")
            if current.get("process") and process_identity_matches(
                ProcessIdentity.model_validate(current["process"])
            ):
                return {"message": "Worker preparation is already running"}
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (directory / "prepare.log").open("w") as log:
                child = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "conjecture_solver.execution_pool",
                        "--registry",
                        str(self.root),
                        "prepare-job",
                        identifier,
                    ],
                    stdout=log,
                    stderr=log,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])),
                )
            process = read_process_identity(child.pid)
            private_put(
                directory / "state.json",
                {
                    "status": "working",
                    "process": process.model_dump(mode="json") if process else None,
                },
            )
        return {"message": "Worker preparation started"}

    def prepare_job(self, identifier):
        directory = self.root / "preparation" / identifier
        try:
            self.prepare(identifier)
            state = {"status": "ready", "finished_at": time.time()}
        except Exception as error:
            state = {"status": "failed", "error": str(error), "finished_at": time.time()}
        with lock(self.root):
            current = load(directory / "state.json")
            private_put(directory / "state.json", current | state)
        return state


def select_worker(
    pool,
    capability,
    requested,
    resources,
    *,
    reservation=None,
    receipt=None,
    deadline=None,
    require_monitor=False,
):
    resources = Resources.model_validate(resources or {})
    if capability in pool["capabilities"]:
        chosen = pool["capabilities"][capability]["machine"]
        if requested and requested != chosen:
            raise ValueError("Capability is qualified on a different worker")
        candidates = [chosen]
    elif capability:
        raise ValueError("Use the advertised, machine-scoped capability alias")
    else:
        candidates = [requested] if requested else list(pool["workers"])
    eligible = []
    registry = MachineRegistry(pool["registry"])
    book = load(registry.root / "allocations.json")
    alternate_active = False
    monitor_unavailable = False
    for identifier in candidates:
        if identifier not in pool["workers"]:
            raise ValueError("Machine is outside this study's frozen pool")
        if require_monitor and not pool["workers"][identifier]["probe"].get("features", {}).get(
            "experiment_monitor"
        ):
            monitor_unavailable = True
            continue
        config = pool["workers"][identifier]["profile"]["config"]
        endpoint = ssh_endpoint(pool["workers"][identifier]["profile"])
        busy_alternative = False
        for entry in book.values():
            if entry["machine"] == identifier or endpoint is None:
                continue
            try:
                other = registry.machine(entry["machine"]).model_dump(mode="json")
            except ValueError:
                continue
            state = load(entry["receipt"])
            active = state.get("status") in {"queued", "running"} or (
                not state and time.time() - entry["created_at"] < 60
            )
            if ssh_endpoint(other) == endpoint and active:
                busy_alternative = alternate_active = True
                break
        if busy_alternative:
            continue
        if (
            resources.cpus > config["cpus"]
            or resources.memory_mb > config["memory_mb"]
            or resources.gpus > len(config["gpu_ids"])
        ):
            continue
        try:
            jobs = registry.transport(identifier, frozen=pool["workers"][identifier]).call(
                "status", timeout=5
            )["jobs"]
            pressure = sum(r["status"] in ACTIVE for r in jobs)
            remote_ids = {r["id"] for r in jobs if r["status"] in ACTIVE}
            for job, entry in book.items():
                if (
                    entry["machine"] != identifier
                    or job in remote_ids
                    or entry["deadline"] <= time.time()
                ):
                    continue
                state = load(entry["receipt"])
                if state.get("status") in {"queued", "running"} or (
                    not state and time.time() - entry["created_at"] < 60
                ):
                    pressure += 1
        except WorkerUnavailable:
            pressure = 1_000_000
        eligible.append((pressure, identifier))
    if not eligible:
        if monitor_unavailable:
            raise ValueError(
                "Selected frozen workers do not support live monitoring. Use monitor=None, "
                "or prepare an upgraded worker for a new study."
            )
        if alternate_active:
            raise ValueError(
                "Another execution profile for this SSH endpoint has active experiments. "
                "Use that profile or wait; alternative profiles share the same machine."
            )
        raise ValueError("No selected worker can satisfy the requested resources")
    selected = min(eligible)[1]
    if reservation:
        book[reservation] = {
            "machine": selected,
            "receipt": str(receipt),
            "deadline": deadline,
            "created_at": time.time(),
        }
        private_put(registry.root / "allocations.json", book)
    return selected, resources.model_dump(mode="json")


def reserve_worker(
    pool, capability, requested, resources, *, reservation, receipt, deadline, require_monitor=False
):
    with lock(pool["registry"]):
        return select_worker(
            pool,
            capability,
            requested,
            resources,
            reservation=reservation,
            receipt=receipt,
            deadline=deadline,
            require_monitor=require_monitor,
        )


def job_identifier(service, record):
    return (
        "job_"
        + fingerprint(
            {
                "study": service.manifest.get("study_id", str(service.root)),
                "experiment": record["id"],
            }
        )[:40]
    )


def _specification(service, record):
    pool = service.manifest["execution_pool"]
    machine = record["machine"]
    probe = pool["workers"][machine]["probe"]
    binding = dict(record["binding"])
    resident = binding.get("remote_inputs", {})
    if resident:
        binding["inputs"] = dict(binding["inputs"]) | {
            name: reference["sha256"] for name, reference in resident.items()
        }
    return Experiment(
        id=job_identifier(service, record),
        binding=binding,
        remote_inputs={
            name: {k: reference[k] for k in ("job", "path", "sha256", "bytes")}
            for name, reference in resident.items()
        },
        outputs=record["outputs"],
        deadline=record.get("execution_deadline", service.manifest["deadline"]),
        timeout=record["timeout"],
        workspace_bytes=record["workspace_limit_bytes"],
        resources=record["resources"],
        config_sha256=probe["config_sha256"],
        worker_code_sha256=probe["worker_code_sha256"],
        worker_id=probe["worker_id"],
        monitor=record.get("monitor"),
    ).model_dump(mode="json")


def save_progress(service, record, **values):
    if values.get("started_at", "missing") is None:
        values.pop("started_at")
    with service.lock():
        current = service._read("experiments", record["id"])
        if current["status"] in TERMINAL:
            return current
        current.update(values)
        put(service.root / "experiments" / (record["id"] + ".json"), current)
    return current


def _partial_path(destination, job, name, metadata):
    identity = fingerprint(
        dict(
            destination=destination.name,
            job=job,
            name=name,
            bytes=metadata["bytes"],
            sha256=metadata["sha256"],
        )
    )
    return destination.with_name(".simjecture-partial-" + identity)


def download(transport, job, name, metadata, destination, *, deadline=None, should_stop=None):
    destination = Path(destination)
    if (
        type(metadata.get("bytes")) is not int
        or metadata["bytes"] < 0
        or not isinstance(metadata.get("sha256"), str)
        or not re.fullmatch(r"[a-f0-9]{64}", metadata["sha256"])
    ):
        raise ValueError("Invalid artifact identity")
    if destination.is_symlink():
        raise ValueError("Artifact destination is linked")
    if destination.is_file() and checksum(destination) == metadata["sha256"]:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _partial_path(destination, job, name, metadata)
    # Do not follow links or append to a hard-linked file when resuming a partial.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(temporary, flags, 0o600)
    except OSError as error:
        raise ValueError("Unsafe artifact partial") from error
    with os.fdopen(fd, "r+b") as output:
        try:
            fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise WorkerUnavailable("Artifact retrieval is already in progress") from error
        info = os.fstat(output.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Unsafe artifact partial")
        try:
            path_info = temporary.lstat()
        except FileNotFoundError as error:
            raise WorkerUnavailable("Artifact partial moved while waiting for its lock") from error
        if not stat.S_ISREG(path_info.st_mode) or (path_info.st_dev, path_info.st_ino) != (
            info.st_dev,
            info.st_ino,
        ):
            raise WorkerUnavailable("Artifact partial changed while waiting for its lock")
        if info.st_size > metadata["bytes"]:
            output.truncate(0)
        output.seek(0, os.SEEK_END)
        if output.tell() < metadata["bytes"]:
            if isinstance(transport, Transport):
                chunks = _stream_fetch(
                    transport,
                    job,
                    name,
                    metadata,
                    output.tell(),
                    deadline=deadline,
                    should_stop=should_stop,
                )
            else:

                def calls():
                    while output.tell() < metadata["bytes"]:
                        if should_stop and should_stop():
                            raise CollectionCancelled("Artifact collection cancelled")
                        remaining = 60 if deadline is None else min(60, deadline - time.time())
                        if remaining <= 0:
                            raise WorkerTimeout("Artifact collection deadline expired")
                        yield transport.call(
                            "fetch",
                            identifier=job,
                            name=name,
                            offset=output.tell(),
                            length=CHUNK_BYTES,
                            timeout=remaining,
                        )

                chunks = calls()
            try:
                for chunk in chunks:
                    if (
                        chunk["sha256"] != metadata["sha256"]
                        or chunk["bytes"] != metadata["bytes"]
                        or chunk["offset"] != output.tell()
                    ):
                        raise ValueError("Artifact identity changed during retrieval")
                    raw = base64.b64decode(chunk["data"], validate=True)
                    if (
                        not raw
                        or len(raw) > CHUNK_BYTES
                        or output.tell() + len(raw) > metadata["bytes"]
                    ):
                        raise ValueError("Invalid artifact chunk")
                    output.write(raw)
            except ValueError:
                output.seek(0)
                output.truncate()
                raise
            finally:
                chunks.close()
            output.flush()
        if should_stop and should_stop():
            raise CollectionCancelled("Artifact collection cancelled")
        if deadline is not None and time.time() >= deadline:
            raise WorkerTimeout("Artifact collection deadline expired")
        output.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: output.read(CHUNK_BYTES), b""):
            if should_stop and should_stop():
                raise CollectionCancelled("Artifact collection cancelled")
            if deadline is not None and time.time() >= deadline:
                raise WorkerTimeout("Artifact collection deadline expired")
            digest.update(block)
        if should_stop and should_stop():
            raise CollectionCancelled("Artifact collection cancelled")
        if deadline is not None and time.time() >= deadline:
            raise WorkerTimeout("Artifact collection deadline expired")
        if digest.hexdigest() != metadata["sha256"]:
            # Clear corrupt bytes under the held lock without unlinking another opener's file.
            output.seek(0)
            output.truncate()
            raise ValueError("Retrieved artifact SHA256 mismatch")
        if destination.is_symlink():
            raise ValueError("Artifact destination is linked")
        try:
            current = temporary.lstat()
        except FileNotFoundError as error:
            raise WorkerUnavailable("Artifact partial moved before publication") from error
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or current.st_nlink != 1:
            raise WorkerUnavailable("Artifact partial changed before publication")
        temporary.replace(destination)


def import_result(service, record, transport, remote):
    from .worker_protocol import validate_artifact_receipt

    validate_artifact_receipt(remote)
    workspace = service.root / "experiments" / record["id"] / "workspace"
    artifacts = remote.get("artifacts", {})
    resident = service.artifact_policy() == "remote"
    selected = set() if resident else set(record["outputs"]) | set(record["binding"]["inputs"])
    # Small diagnostic files remain convenient; large undeclared arrays stay worker-local.
    selected |= (
        set()
        if resident
        else {
            name
            for name, meta in artifacts.items()
            if meta["bytes"] <= 262144
            and Path(name).suffix in {".json", ".txt", ".md", ".log", ".csv"}
        }
    )
    transferred = {}
    if (
        sum(artifacts[name]["bytes"] for name in selected if name in artifacts)
        > record["workspace_limit_bytes"]
    ):
        raise ValueError("Imported artifacts exceed the coordinator storage reservation")
    for name in sorted(selected):
        if name in artifacts:
            download(
                transport,
                remote["id"],
                name,
                artifacts[name],
                contained(workspace, name),
                deadline=service.manifest["deadline"],
                should_stop=lambda: service._read("experiments", record["id"]).get(
                    "collection_cancel_requested", False
                ),
            )
            transferred[name] = artifacts[name]
    result = {
        key: remote[key]
        for key in (
            "status",
            "execution",
            "missing_outputs",
            "input_mutations",
            "output_findings",
            "scientific_status",
            "error",
            "started_at",
            "finished_at",
            "assigned_gpu_ids",
            "cancellation_confirmed",
            "cancellation_reason",
            "telemetry",
            "execution_heartbeat",
        )
        if key in remote
    }
    result.update(
        remote_artifacts=artifacts,
        remote_job=remote["id"],
        transport_status="connected",
        transport_error=None,
        collection_deferred=False,
        collection_cancel_requested=False,
        artifact_policy=service.artifact_policy(),
    )
    # Publish the execution receipt independently of on-demand output retrieval.
    # Preserve cache entries fetched concurrently after the remote terminal receipt.
    with service.lock():
        current = service._read("experiments", record["id"])
        if current["status"] not in TERMINAL:
            current.update(result)
            current["artifacts"] = current.get("artifacts", {}) | transferred
            put(service.root / "experiments" / (record["id"] + ".json"), current)
        return current


def _stage_input(transport, job, name, path):
    """Stop replaying once the worker confirms this entire frozen input exists."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        while True:
            offset = stream.tell()
            raw = stream.read(CHUNK_BYTES)
            end = stream.tell()
            if end > size or (not raw and end < size):
                raise ValueError("Input size changed during staging")
            final = end == size
            reply = transport.call(
                "stage",
                identifier=job,
                name=name,
                offset=offset,
                data=base64.b64encode(raw).decode(),
                final=final,
            )
            if reply.get("complete"):
                if reply.get("offset") != size:
                    raise ValueError("Worker acknowledged an inconsistent input size")
                return
            if final or reply.get("offset") != end:
                raise ValueError("Worker did not acknowledge the staged input chunk")


def dispatch(service, record):
    pool = service.manifest["execution_pool"]
    transport = MachineRegistry(pool["registry"]).transport(
        record["machine"], frozen=pool["workers"][record["machine"]]
    )
    spec = _specification(service, record)
    workspace = service.root / "experiments" / record["id"] / "workspace"
    job = spec["id"]
    terminal_seen = False
    poll_delays = (0.05, 0.1, 0.25, 0.5, 1.0)
    poll_step = 0
    while True:
        current = service._read("experiments", record["id"])
        if current["status"] in TERMINAL:
            return
        if current.get("collection_cancel_requested"):
            save_progress(
                service, record, collection_deferred=True, transport_status="collection_cancelled"
            )
            return
        # A restored key/password/control socket can recover an existing job.
        transport = MachineRegistry(pool["registry"]).transport(
            record["machine"], frozen=pool["workers"][record["machine"]]
        )
        try:
            state = transport.call("status", identifier=job)
            if state["status"] == "not_found":
                if time.time() >= service.manifest["deadline"]:
                    save_progress(service, record, status="timed_out", finished_at=time.time())
                    return
                state = transport.call("create", specification=spec)
            if state.get("id") != job:
                raise ValueError("Worker returned a different job identity")
            if state.get("request_sha256") and state["request_sha256"] != fingerprint(spec):
                raise ValueError("Worker job receipt binds a different experiment request")
            if current.get("cancel_requested") and state["status"] in ACTIVE:
                state = transport.call("cancel", identifier=job)
            if state["status"] == "staging":
                for name in spec["binding"]["inputs"]:
                    if name in spec.get("remote_inputs", {}):
                        remaining = min(record["timeout"], spec["deadline"] - time.time())
                        if remaining <= 0:
                            raise WorkerTimeout("Resident input staging deadline expired")
                        transport.call(
                            "stage_artifact", identifier=job, name=name, timeout=remaining
                        )
                    else:
                        path = contained(workspace, name)
                        _stage_input(transport, job, name, path)
                state = transport.call("submit", identifier=job)
            if time.time() >= service.manifest["deadline"] and state["status"] in ACTIVE:
                state = transport.call("cancel", identifier=job, reason="deadline")
            if state["status"] in TERMINAL:
                if state.get("id") != job or (
                    state.get("request_sha256") and state["request_sha256"] != fingerprint(spec)
                ):
                    raise ValueError("Terminal receipt binds a different experiment request")
                from .worker_protocol import validate_artifact_receipt

                validate_artifact_receipt(state)
                terminal_seen = True
                save_progress(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status=state["status"],
                    remote_artifacts=state.get("artifacts", {}),
                )
                import_result(service, record, transport, state)
                return
            save_progress(
                service,
                record,
                status="queued"
                if state["status"] == "staging"
                else "running"
                if state["status"] == "cancelling"
                else state["status"],
                remote_job=job,
                transport_status="connected",
                started_at=state.get("started_at"),
                assigned_gpu_ids=state.get("assigned_gpu_ids", []),
                telemetry=state.get("telemetry"),
                execution_heartbeat=state.get("execution_heartbeat"),
            )
        except WorkerUnavailable as error:
            if isinstance(error, CollectionCancelled):
                save_progress(
                    service,
                    record,
                    collection_deferred=True,
                    transport_status="collection_cancelled",
                    transport_error=str(error),
                )
                return
            save_progress(
                service, record, transport_status="unreachable", transport_error=str(error)
            )
            if time.time() >= service.manifest["deadline"]:
                if terminal_seen or current.get("remote_terminal_status"):
                    save_progress(
                        service,
                        record,
                        collection_deferred=True,
                        transport_status="collection_deferred",
                    )
                    return
                # Worker enforces the same absolute deadline; do not claim a confirmed stop.
                save_progress(
                    service,
                    record,
                    status="timed_out",
                    finished_at=time.time(),
                    cancellation_confirmed=False,
                )
                return
        delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
        poll_step += 1
        time.sleep(delay)


def cancel_remote(service, record):
    resident = service.artifact_policy() == "remote"
    # Eager collection may be cancelled independently of completed computation.
    # Remote policy has no collection prerequisite: import the terminal receipt.
    if record.get("remote_terminal_status") and not resident:
        return save_progress(service, record, collection_cancel_requested=True)
    pool = service.manifest["execution_pool"]
    try:
        transport = MachineRegistry(pool["registry"]).transport(
            record["machine"], frozen=pool["workers"][record["machine"]]
        )
        job = job_identifier(service, record)
        state = transport.call("cancel", identifier=job)
        if state.get("id") != job:
            raise ValueError("Worker returned a different job identity")
        if state["status"] in TERMINAL:
            if state.get("request_sha256") and state["request_sha256"] != fingerprint(
                _specification(service, record)
            ):
                raise ValueError("Terminal receipt binds a different experiment request")
            if resident:
                save_progress(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status=state["status"],
                    cancel_requested=True,
                    cancellation_confirmed=True,
                )
                return import_result(
                    service, record, transport, state | {"cancellation_confirmed": True}
                )
            if state["status"] == "succeeded":
                # Completion raced with cancellation; the dispatcher must still import it.
                return save_progress(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status="succeeded",
                    remote_artifacts=state.get("artifacts", {}),
                    collection_cancel_requested=True,
                    cancel_requested=True,
                    cancellation_confirmed=True,
                )
            from .worker_protocol import validate_artifact_receipt

            validate_artifact_receipt(state)
            preserved = {
                key: state[key]
                for key in (
                    "execution",
                    "missing_outputs",
                    "input_mutations",
                    "output_findings",
                    "scientific_status",
                    "error",
                    "started_at",
                    "assigned_gpu_ids",
                    "cancellation_reason",
                    "telemetry",
                    "execution_heartbeat",
                )
                if key in state
            }
            finished_at = (
                state["finished_at"] if state.get("finished_at") is not None else time.time()
            )
            return save_progress(
                service,
                record,
                status=state["status"],
                remote_job=job,
                remote_terminal_status=state["status"],
                remote_artifacts=state.get("artifacts", {}),
                finished_at=finished_at,
                transport_status="connected",
                transport_error=None,
                cancel_requested=True,
                cancellation_confirmed=True,
                **preserved,
            )
        return save_progress(
            service,
            record,
            status="running" if state["status"] == "cancelling" else state["status"],
            cancel_requested=True,
            cancellation_confirmed=False,
        )
    except WorkerUnavailable as error:
        return save_progress(
            service,
            record,
            cancel_requested=True,
            transport_status="unreachable",
            transport_error=str(error),
            cancellation_confirmed=False,
        )


def configure_parser(parser):
    parser.add_argument("--registry", type=Path, required=True)
    commands = parser.add_subparsers(dest="machine_action", required=True)
    commands.add_parser("list")
    add = commands.add_parser("add")
    add.add_argument("--file", type=Path, required=True)
    for action in ("prepare", "check", "status", "prepare-job"):
        commands.add_parser(action).add_argument("id")
    parser.set_defaults(handler=cli)


def cli(args):
    registry = MachineRegistry(args.registry)
    try:
        action = args.machine_action
        if action == "list":
            result = registry.catalogue()
        elif action == "add":
            result = registry.save(json.loads(args.file.read_text()))
        elif action == "status":
            result = registry.worker_status(args.id)
        elif action == "prepare-job":
            result = registry.prepare_job(args.id)
        else:
            result = getattr(registry, action)(args.id)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, WorkerUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    raise SystemExit(cli(parser.parse_args()))
