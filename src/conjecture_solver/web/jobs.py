"""Durable interactive simulations with live logs and verified process controls.

Interactive jobs are exploration. They do not become accepted study evidence by
finishing successfully. Each run owns a named folder beside its conversation.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import heapq
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .._atomic_json import put
from ..process_identity import ProcessIdentity, process_identity_matches, read_process_identity
from ._runtime_common import kill_process_group, terminate_process_group

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}


def selected_inputs(project, selection):
    """Select regular project files without following links or copying unrelated results."""
    files = project / "files"
    if selection is not None and (
        not isinstance(selection, list) or not all(isinstance(p, str) for p in selection)
    ):
        raise ValueError("input_files must be a list of project-relative file paths")
    paths = sorted(files.rglob("*")) if selection is None else [files / p for p in selection]
    selected, seen = [], set()
    for path in paths:
        relative = path.relative_to(files)
        invalid = (
            relative.is_absolute()
            or ".." in relative.parts
            or any(part.startswith(".") for part in relative.parts)
            or any(
                (files / Path(*relative.parts[:i])).is_symlink()
                for i in range(1, len(relative.parts) + 1)
            )
            or not path.is_file()
            or not path.resolve().is_relative_to(files.resolve())
        )
        if invalid:
            if selection is not None:
                raise ValueError("Simulation inputs must be regular, unlinked project files")
            continue
        name = relative.as_posix()
        if name in seen:
            continue
        seen.add(name)
        selected.append((path, relative))
    return selected


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, OSError, ValueError):
        return {}


def is_live(record):
    try:
        return bool(record) and process_identity_matches(ProcessIdentity.model_validate(record))
    except ValueError:
        return False


def tail(path, limit=24000):
    if not path.is_file() or path.is_symlink():
        return ""
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - limit))
        return stream.read(limit).decode(errors="replace")


def resolve(project, identifier):
    if not re.fullmatch(r"[a-z0-9-]{1,110}", identifier or ""):
        raise ValueError("Unknown simulation")
    root = project / "simulations" / identifier
    if not (root / "request.json").is_file() or root.is_symlink():
        raise ValueError("Unknown simulation")
    return root


def launch(project, payload):
    project = Path(project).resolve()
    name = str(payload.get("name") or "Simulation").strip()[:120]
    command = payload.get("command")
    if not isinstance(command, str) or not command.strip() or len(command) > 32000:
        raise ValueError("Provide a simulation command of at most 32000 characters")
    timeout = float(payload.get("timeout_seconds", 3600))
    if not 1 <= timeout <= 604800:
        raise ValueError("Simulation deadline must be between one second and seven days")
    kind = payload.get("kind", "simulation")
    if kind not in {"simulation", "command"}:
        raise ValueError("Unknown execution kind")
    if kind == "command" and payload.get("input_files") is not None:
        raise ValueError("input_files applies to simulations, not shared commands")
    selected = selected_inputs(project, payload.get("input_files")) if kind == "simulation" else []
    directory = project / "simulations"
    directory.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64] or "simulation"
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        number = len(list(directory.glob("*/request.json"))) + 1
        identifier = f"{number:03d}-{slug}"
        while (directory / identifier).exists():
            number += 1
            identifier = f"{number:03d}-{slug}"
        root = directory / identifier
        root.mkdir()
        if kind == "command" and payload.get("cwd"):
            candidate_cwd = Path(str(payload["cwd"]))
            if candidate_cwd.is_symlink() or not candidate_cwd.is_dir():
                raise ValueError("Command working directory must be an existing directory")
            work = candidate_cwd.resolve()
        else:
            work = project / "files" if kind == "command" else root / "workspace"
            work.mkdir(exist_ok=True)
        inputs = []
        input_manifest = {}
        if kind == "simulation":
            for path, relative in selected:
                target = work / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                inputs.append(relative.as_posix())
                stat = target.stat()
                with target.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                input_manifest[relative.as_posix()] = dict(
                    sha256=digest,
                    bytes=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    ctime_ns=stat.st_ctime_ns,
                )
        request = dict(
            id=identifier,
            name=name,
            command=command,
            kind=kind,
            timeout_seconds=timeout,
            work_directory=str(work),
            inputs=inputs,
            input_manifest=input_manifest,
            created_at=time.time(),
            scientific_status="exploration",
            source_turn=read(project / "project.json").get("active_turn"),
        )
        put(root / "request.json", request)
        put(root / "state.json", dict(status="queued", updated_at=time.time()))
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        command = [sys.executable, "-m", "conjecture_solver.web.jobs", "--run", str(root)]
        with (root / "controller.log").open("ab") as log:
            process = subprocess.Popen(
                command,
                env=env,
                cwd=project,
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        identity = read_process_identity(process.pid, command, run_directory=root)
        if identity:
            put(root / "process.json", identity.model_dump(mode="json"))
        threading.Thread(target=process.wait, daemon=True).start()
        (root / "README.md").write_text(
            f"# {name}\n\n"
            f"Command:\n```sh\n{request['command']}\n```\n\n"
            "- [Live output](output.log)\n- [Run state](state.json)\n"
            + (
                "- [Inputs and outputs](workspace/)\n"
                if kind == "simulation"
                else "- [Conversation files](../../files/)\n"
            )
        )
    return snapshot(project, identifier)


def file_role(path, name, request):
    """Distinguish workspace results from the project snapshot retained as inputs."""
    if request.get("kind") == "command":
        return "shared"
    if request.get("subagent"):
        if name == "CONTEXT.json" or name.startswith("inputs/"):
            return "input"
        if name == "HELPER_RESULT.json":
            return "output"
    if name not in request.get("inputs", []):
        return "output"
    original = request.get("input_manifest", {}).get(name)
    if not original:
        # Older jobs recorded paths only; do not invent content provenance.
        return "input"
    stat = path.stat()
    if stat.st_size != original["bytes"]:
        return "modified_input"
    if (stat.st_mtime_ns, stat.st_ctime_ns) == (
        original["mtime_ns"],
        original["ctime_ns"],
    ):
        return "input"
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return "input" if digest == original["sha256"] else "modified_input"


def workspace_files(work, request):
    resolved_work = work.resolve()
    for path in work.rglob("*"):
        relative = path.relative_to(work)
        if path.is_symlink() or any(p.startswith(".") for p in relative.parts):
            continue
        try:
            if path.is_file() and path.resolve().is_relative_to(resolved_work):
                name = relative.as_posix()
                yield dict(
                    name=name, bytes=path.stat().st_size, role=file_role(path, name, request)
                )
        except FileNotFoundError:
            # A live solver can remove or replace an output while it is indexed.
            continue


def snapshot(project, identifier, *, include_files=False, summary=False):
    root = resolve(Path(project), identifier)
    request, state = read(root / "request.json"), read(root / "state.json")
    if not request or "created_at" not in request:
        raise ValueError("Corrupt simulation metadata")
    live = is_live(read(root / "process.json"))
    status = state.get("status", "queued")
    if status not in TERMINAL and not live and time.time() - request["created_at"] > 3:
        status = "interrupted"
    result = (
        {k: v for k, v in request.items() if k != "input_manifest"}
        | state
        | dict(
            kind=read(root / "classification.json").get("kind", request.get("kind", "simulation")),
            status=status,
            live=live,
            path=str(root),
            elapsed_seconds=max(0, state.get("finished_at", time.time()) - request["created_at"]),
        )
    )
    if summary:
        # Poll complete history without reading consoles or returning input lists.
        return {
            key: result[key]
            for key in (
                "id",
                "name",
                "kind",
                "subagent",
                "swarm_id",
                "swarm_role",
                "status",
                "live",
                "created_at",
                "source_turn",
                "scientific_status",
                "elapsed_seconds",
            )
            if key in result
        }
    handoff = read(root / "subagent_result.json")
    if handoff:
        result["subagent_result"] = handoff
    result.update(
        output=tail(root / "output.log"),
        controller_output=tail(root / "controller.log", 2000),
        console_logs=[
            dict(name=f"__console__/{p.name}", bytes=p.stat().st_size, role="console")
            for p in sorted(root.glob("output.*"))
            if p.is_file() and not p.is_symlink()
        ],
    )
    if include_files:
        work = Path(request["work_directory"])
        # Put new results before copied project files, including when the visible
        # index reaches its limit. Files are still served from this job's folder.
        result["files"] = heapq.nsmallest(
            200,
            workspace_files(work, request),
            key=lambda f: (f["role"] == "input", f["name"]),
        )
        result["file_provenance"] = (
            "shared"
            if request.get("kind") == "command"
            else "content"
            if "input_manifest" in request
            else "paths_only"
        )
    return result


def ordered_jobs(records):
    """Return complete history in chronological order, including native commands."""

    def started(job):
        turn = str(job.get("source_turn", ""))
        return job.get("created_at") or (int(turn) / 1e9 if turn.isdigit() else 0)

    return sorted(records, key=started)


def list_jobs(project, *, summary=False):
    directory = Path(project) / "simulations"
    rows = []
    for p in directory.glob("*/request.json"):
        if p.is_symlink() or p.parent.is_symlink():
            continue
        try:
            rows.append(snapshot(project, p.parent.name, summary=summary))
        except (ValueError, OSError, KeyError):
            continue
    return ordered_jobs(rows)


def classify(project, identifier, kind):
    if kind not in {"simulation", "command"}:
        raise ValueError("Choose simulation or command")
    root = resolve(Path(project), identifier)
    # Keep execution requests, workspace locations, and file provenance immutable.
    put(root / "classification.json", dict(kind=kind, updated_at=time.time()))
    return snapshot(project, identifier)


def cancel(project, identifier):
    root = resolve(Path(project), identifier)
    state = read(root / "state.json")
    if state.get("status") in TERMINAL:
        return {"message": "Simulation already finished"}
    if not is_live(read(root / "process.json")):
        raise ValueError("Simulation is not currently running.")
    put(root / "control.json", dict(command="cancel"))
    return {"message": "Simulation stop requested"}


def run(root):
    # Register from the initialized controller too: /proc/cmdline can briefly be
    # unreadable to the parent immediately after exec on some hosts.
    identity = read_process_identity(os.getpid(), run_directory=root)
    if identity:
        put(root / "process.json", identity.model_dump(mode="json"))
    request = read(root / "request.json")
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    deadline = request["created_at"] + request["timeout_seconds"]
    state = dict(status="running", started_at=time.time(), updated_at=time.time())
    put(root / "state.json", state)
    child = None
    try:
        from ..console_log import ConsoleLog

        with (root / "output.log").open("a+b", buffering=0) as output:
            child = subprocess.Popen(
                ["/bin/bash", "-c", request["command"]],
                cwd=request["work_directory"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                env=os.environ | {"PYTHONUNBUFFERED": "1"},
            )
            console = ConsoleLog(child.stdout, output, root)
            identity = read_process_identity(child.pid)
            if identity:
                put(root / "child.json", identity.model_dump(mode="json"))
            while child.poll() is None:
                if stopped or read(root / "control.json").get("command") == "cancel":
                    state["status"] = "cancelled"
                    break
                if time.time() >= deadline:
                    state["status"] = "timed_out"
                    break
                if console.error:
                    state.update(
                        status="failed", error=f"Cannot retain console output: {console.error}"
                    )
                    break
                wait_for = min(0.2, max(0.0, deadline - time.time()))
                try:
                    child.wait(timeout=wait_for)
                    break
                except subprocess.TimeoutExpired:
                    pass
            terminate_process_group(child, timeout=3.0)
            state["returncode"] = child.returncode
            console.join()
            if console.error:
                state.update(
                    status="failed", error=f"Cannot retain console output: {console.error}"
                )
            if state["status"] == "running":
                state["status"] = "succeeded" if child.returncode == 0 else "failed"
    except Exception as error:
        state.update(status="failed", error=str(error))
    finally:
        if child is not None:
            kill_process_group(child)
        state.update(finished_at=time.time(), updated_at=time.time())
        put(root / "state.json", state)
    return 0 if state["status"] == "succeeded" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path)
    parser.add_argument("--project-dir", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--command")
    parser.add_argument("--timeout-seconds", type=float, default=3600)
    args = parser.parse_args()
    if args.run:
        return run(args.run)
    if not args.project_dir or not args.command:
        parser.error("Supply --project-dir and --command")
    print(
        json.dumps(
            launch(
                args.project_dir,
                dict(name=args.name, command=args.command, timeout_seconds=args.timeout_seconds),
            )
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
