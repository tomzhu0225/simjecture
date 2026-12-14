"""Local and SSH transport primitives for execution worker pools."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .worker_protocol import PROTOCOL, Machine, fingerprint

SSH_PASSWORD_ENV = "SIMJECTURE_SSH_PASSWORD"


def _pool_attr(name: str, default: Any) -> Any:
    """Resolve monkeypatchable bindings via the execution_pool facade when loaded."""
    facade = sys.modules.get("conjecture_solver.execution_pool")
    return getattr(facade, name, default) if facade is not None else default


class WorkerUnavailable(RuntimeError):
    """Transport uncertainty does not establish experiment failure."""


class WorkerTimeout(WorkerUnavailable):
    """The request deadline expired without a confirmed response."""


class CollectionCancelled(WorkerUnavailable):
    """Artifact collection was stopped without changing the worker outcome."""


def profile_identity(profile: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in profile.items()
        if key not in {"identity_file", "control_path", "known_hosts"}
    }


def ssh_endpoint(profile: Mapping[str, Any]) -> tuple[str, int] | None:
    """Alternative execution profiles must not double-count one SSH host."""
    if profile.get("kind") != "ssh":
        return None
    return (str(profile["host"]).lower().rstrip("."), int(profile.get("port", 22)))


def _redact(text: str, password: str | None) -> str:
    if password:
        return text.replace(password, "[redacted]")
    return text


@contextmanager
def _askpass_env(password: str | None) -> Iterator[dict[str, str]]:
    env = dict(os.environ)
    askpass_directory: tempfile.TemporaryDirectory[str] | None = None
    if password:
        askpass_directory = tempfile.TemporaryDirectory(prefix="simjecture-ssh-askpass-")
        askpass = Path(askpass_directory.name) / "askpass.sh"
        askpass.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([sys.executable, str(Path(__file__).with_name("ssh_askpass.py"))])
            + ' "$@"\n'
        )
        askpass.chmod(0o700)
        env.update(
            {
                SSH_PASSWORD_ENV: password,
                "SSH_ASKPASS": str(askpass),
                "SSH_ASKPASS_REQUIRE": "force",
                "DISPLAY": "simjecture-worker",
            }
        )
    try:
        yield env
    finally:
        if askpass_directory is not None:
            askpass_directory.cleanup()


class Transport:
    def __init__(self, machine: Machine | Mapping[str, Any], password: str | None = None) -> None:
        self.machine = Machine.model_validate(machine)
        self.password = password

    def command(self, argv: Sequence[str], *, login_user: bool = False) -> list[str]:
        cmd = list(argv)
        if self.machine.run_as and not login_user:
            cmd = ["runuser", "-u", self.machine.run_as, "--", *cmd]
        if self.machine.kind == "local":
            return cmd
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
            identity_file = str(Path(self.machine.identity_file).expanduser())
            if (
                any(ch in identity_file for ch in ("\x00", "\r", "\n"))
                or identity_file.startswith("-")
            ):
                raise ValueError("Invalid SSH identity_file path")
            arguments += [
                "-i",
                identity_file,
                "-o",
                "IdentitiesOnly=yes",
            ]
        if self.machine.known_hosts:
            known_hosts = str(Path(self.machine.known_hosts).expanduser())
            if any(ch in known_hosts for ch in ("\x00", "\r", "\n", '"')):
                raise ValueError("Invalid SSH known_hosts path")
            if any(ch.isspace() for ch in known_hosts):
                known_hosts = f'"{known_hosts}"'
            arguments += ["-o", f"UserKnownHostsFile={known_hosts}"]
        control_path = self.machine.control_path
        if control_path and (
            any(ch in control_path for ch in ("\x00", "\r", "\n"))
            or control_path.startswith("-")
        ):
            raise ValueError("Invalid SSH control_path")
        if not control_path:
            sockets = Path(tempfile.gettempdir()) / f"simjecture-ssh-{os.getuid()}"
            sockets.mkdir(mode=0o700, exist_ok=True)
            sock_stat = sockets.lstat()
            if not stat.S_ISDIR(sock_stat.st_mode) or sock_stat.st_uid != os.getuid():
                raise ValueError("SSH socket directory must belong to the coordinator user")
            sockets.chmod(0o700)
            control_hash = fingerprint(
                {
                    "host": self.machine.host,
                    "port": self.machine.port,
                    "user": self.machine.user,
                    "identity_file": self.machine.identity_file,
                    "known_hosts": self.machine.known_hosts,
                }
            )
            control_path = str(sockets / control_hash[:32])
            if len(control_path) > 100:
                control_path = str(sockets / control_hash[:16])
            arguments += ["-o", "ControlMaster=auto", "-o", "ControlPersist=60"]
        arguments += ["-S", control_path]
        arguments += [
            "-o",
            "BatchMode=no" if self.password else "BatchMode=yes",
            self.machine.host,
            shlex.join(cmd),
        ]
        return arguments

    def run(
        self,
        argv: Sequence[str],
        payload: Any,
        *,
        timeout: float = 20,
        login_user: bool = False,
    ) -> Any:
        sp = _pool_attr("subprocess", subprocess)
        with _askpass_env(self.password) as env:
            try:
                result = sp.run(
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
        try:
            envelope = json.loads(result.stdout)
            if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
                raise ValueError("Invalid worker envelope")
            if envelope["ok"] and (result.returncode != 0 or "result" not in envelope):
                raise ValueError("Invalid worker success envelope")
        except ValueError as error:
            # Redact before slicing so password suffixes cannot straddle the cut.
            detail = _redact(result.stderr, self.password)[-1000:]
            detail = detail or f"invalid response (exit {result.returncode})"
            raise WorkerUnavailable(f"Worker {self.machine.id}: {detail}") from error
        if not envelope.get("ok"):
            message = envelope.get("error")
            text = (
                _redact(str(message), self.password)
                if message is not None
                else "Worker rejected the request"
            )
            raise ValueError(text)
        return envelope["result"]

    def call(self, method: str, *, timeout: float = 20, **arguments: Any) -> dict[str, Any]:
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
