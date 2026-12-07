"""Performance tests for lab broker, child affinity, archive IPC, and native GPUs."""

from __future__ import annotations

import base64
import io
import json
import socket
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.public import confinement, lab, lab_archive, lab_broker, lab_child, native
from tests._runtime_guards import short_unix_socket_dir


def _empty_zip_b64() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED):
        pass
    return base64.b64encode(buf.getvalue()).decode()


def _base_request(command: str = "echo ok", outputs: list[str] | None = None) -> dict[str, Any]:
    return {
        "command": command,
        "inputs": _empty_zip_b64(),
        "outputs": [] if outputs is None else outputs,
        "timeout": 10,
    }


def _base_config(work_root: Path, **extra: Any) -> dict[str, Any]:
    return {
        "work_root": str(work_root),
        "path": "/usr/bin:/bin",
        "read_only": ["/usr"],
        "cpus": 2,
        **extra,
    }


def test_execute_fast_short_command_finishes_without_sleep_penalty(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    real_sleep = time.sleep
    sleep_calls: list[float] = []

    def fast_real_popen(argv, cwd, stdout, stderr, **kwargs):
        return real_popen(
            ["/bin/sh", "-c", "sleep 0.01; echo fast"],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
        )

    def spy_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        real_sleep(seconds)

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [])
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", fast_real_popen)
    monkeypatch.setattr(lab_broker.time, "sleep", spy_sleep)

    started = time.monotonic()
    res = lab_broker.execute(_base_request(), _base_config(tmp_path / "wr"), uid=60001)
    elapsed = time.monotonic() - started

    assert res["returncode"] == 0
    assert res["stop_reason"] is None
    assert "fast" in res["stdout"]
    assert all(seconds < 0.1 for seconds in sleep_calls)
    assert elapsed < 0.1


def test_execute_caches_executor_revision_and_landlock_abi(tmp_path, monkeypatch):
    abi_calls = 0
    broker_files = {"lab_broker.py", "lab_archive.py", "lab_child.py", "confinement.py"}
    hashed_reads = 0
    real_read_bytes = Path.read_bytes

    def counting_abi() -> int:
        nonlocal abi_calls
        abi_calls += 1
        return 4

    def counting_read_bytes(self: Path) -> bytes:
        nonlocal hashed_reads
        if self.name in broker_files and self.parent == Path(lab_broker.__file__).parent:
            hashed_reads += 1
        return real_read_bytes(self)

    class InstantPopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            self.stdin = io.BytesIO()
            self.pid = 42001
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    lab_broker.executor_revision.cache_clear()
    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [])
    monkeypatch.setattr(lab_broker, "landlock_abi", counting_abi)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", InstantPopen)
    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)

    cfg = _base_config(tmp_path / "wr")
    results = [lab_broker.execute(_base_request(), cfg, uid=60001) for _ in range(3)]
    assert all(r["landlock_abi"] == 4 for r in results)
    assert len({r["executor_revision"] for r in results}) == 1
    assert abi_calls == 1
    assert hashed_reads == 4


def test_broker_deduplicates_nvidia_rules_and_persists_per_uid_caches(tmp_path, monkeypatch):
    captured_policies: list[dict[str, Any]] = []
    real_glob = Path.glob

    def fake_glob(self: Path, pattern: str):
        if self == Path("/dev") and pattern == "nvidia[0-9]*":
            return [Path("/dev/nvidia0"), Path("/dev/nvidia1")]
        return real_glob(self, pattern)

    class InspectingPopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            policy = json.loads(Path(argv[-1]).read_text())
            captured_policies.append(policy)
            mpl = Path(policy["environment"]["MPLCONFIGDIR"])
            warp = Path(policy["environment"]["WARP_CACHE_PATH"])
            (mpl / "fontlist.json").write_text("cached-font")
            (warp / "kernel.cubin").write_text("cached-cubin")
            self.stdin = io.BytesIO()
            self.pid = 42002
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [])
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", InspectingPopen)
    monkeypatch.setattr(Path, "glob", fake_glob)

    work_root = tmp_path / "wr"
    cfg = _base_config(work_root, uids=[60001, 60002], gpu_ids=["0", "1"])
    lab_broker.execute(_base_request(), cfg, uid=60001)
    lab_broker.execute(_base_request(), cfg, uid=60001)
    lab_broker.execute(_base_request(), cfg, uid=60002)

    p0, p1, p2 = captured_policies
    assert p0["devices"].count("/dev/nvidia0") == 1
    assert p0["devices"].count("/dev/nvidia1") == 1
    assert "/dev/nvidia" not in p0["devices"]
    assert p0["slot_index"] == 0 and p2["slot_index"] == 1
    assert p0["environment"]["MPLCONFIGDIR"] == str(work_root / "cache-uid-60001" / "matplotlib")
    assert p0["environment"]["WARP_CACHE_PATH"] == str(work_root / "cache-uid-60001" / "warp")
    assert p0["read_write"] == [
        str(work_root / "cache-uid-60001" / "matplotlib"),
        str(work_root / "cache-uid-60001" / "warp"),
    ]
    assert p0["environment"]["MPLCONFIGDIR"] == p1["environment"]["MPLCONFIGDIR"]
    assert p2["environment"]["MPLCONFIGDIR"] == str(work_root / "cache-uid-60002" / "matplotlib")
    assert (work_root / "cache-uid-60001" / "matplotlib" / "fontlist.json").read_text() == (
        "cached-font"
    )
    assert (work_root / "cache-uid-60001" / "warp" / "kernel.cubin").read_text() == "cached-cubin"
    assert not list(work_root.glob("lab-*"))

    # Empty gpu_ids must never add bogus "/dev/nvidia" rule.
    captured_policies.clear()
    lab_broker.execute(_base_request(), _base_config(tmp_path / "wr_nogpu"), uid=60001)
    assert "/dev/nvidia" not in captured_policies[0]["devices"]

    # Symlinked UID cache directory is refused before chown/execution.
    sym_root = tmp_path / "wr_symlink"
    sym_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (sym_root / "cache-uid-60001").symlink_to(outside)
    with pytest.raises(RuntimeError, match="symlinked"):
        lab_broker.execute(_base_request(), _base_config(sym_root), uid=60001)


def test_broker_handler_json_before_slot_deferred_rmtree_and_clean_slots(tmp_path, monkeypatch):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("AF_UNIX sockets are unavailable")
    stop_calls: list[int] = []
    fail_stop_remaining = {"n": 0}

    def fake_stop_uid(uid: int) -> None:
        stop_calls.append(uid)
        if fail_stop_remaining["n"] > 0:
            fail_stop_remaining["n"] -= 1
            raise RuntimeError("transient stop_uid failure")

    class FastPopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            self.stdin = io.BytesIO()
            self.pid = 42003
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    in_rmtree = threading.Event()
    release_rmtree = threading.Event()
    pause_first_rmtree = {"armed": True}
    real_rmtree = lab_broker.shutil.rmtree

    def tracked_rmtree(path, *args, **kwargs):
        if Path(path).name.startswith("lab-") and pause_first_rmtree["armed"]:
            pause_first_rmtree["armed"] = False
            in_rmtree.set()
            assert release_rmtree.wait(timeout=5)
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(lab_broker, "stop_uid", fake_stop_uid)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [])
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", FastPopen)
    monkeypatch.setattr(lab_broker.shutil, "rmtree", tracked_rmtree)

    def send_raw(sock_path: Path, payload: bytes) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(str(sock_path))
            client.sendall(payload)
            with client.makefile("rb") as stream:
                return json.loads(stream.readline())

    with short_unix_socket_dir() as short_dir:
        sock_path = Path(short_dir) / "broker.sock"
        work_root = tmp_path / "broker_wr"
        cfg = _base_config(
            work_root,
            socket=str(sock_path),
            uids=[60001],
            gateway_uid=lab_broker.os.getuid(),
            gateway_gid=lab_broker.os.getgid(),
        )
        server = lab_broker.Broker(cfg, clean_uids=[60001])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1) Malformed JSON must fail immediately without acquiring a UID slot.
            with server.lock:
                held = server.slots.pop()
            try:
                err = send_raw(sock_path, b"{not-json\n")
                assert err["error_type"] == "JSONDecodeError"
            finally:
                with server.lock:
                    server.slots.append(held)
                    server.lock.notify()

            # 2) While Request 1 is paused in shutil.rmtree, Request 2 acquires the same slot!
            req_bytes = json.dumps(_base_request()).encode() + b"\n"
            r1_holder: list[dict[str, Any]] = []
            t1 = threading.Thread(target=lambda: r1_holder.append(send_raw(sock_path, req_bytes)))
            t1.start()
            assert in_rmtree.wait(timeout=5)
            r2 = send_raw(sock_path, req_bytes)
            assert r2["returncode"] == 0
            release_rmtree.set()
            t1.join(timeout=5)
            assert r1_holder[0]["returncode"] == 0

            # Clean slots: each of the 2 clean commands ran strictly ONE post-wait stop_uid!
            assert len(stop_calls) == 2

            # 3) If stop_uid fails, the slot is marked dirty so the next run calls pre-launch stop.
            stop_calls.clear()
            fail_stop_remaining["n"] = 2
            failed = send_raw(sock_path, req_bytes)
            assert "error" in failed
            assert 60001 not in server.clean_slots
            stop_calls.clear()
            ok = send_raw(sock_path, req_bytes)
            assert ok["returncode"] == 0
            assert len(stop_calls) == 2  # pre-launch stop_uid + post-wait stop_uid
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def test_collect_outputs_empty_skips_rglob_and_uses_zip_stored(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    (work / "scratch.dat").write_bytes(b"a" * 4096)

    def forbid_rglob(self: Path, pattern: str):
        raise AssertionError("collect_outputs must skip rglob when outputs is empty")

    monkeypatch.setattr(Path, "rglob", forbid_rglob)
    empty_payload = lab_archive.collect_outputs(work, [])
    with zipfile.ZipFile(io.BytesIO(empty_payload)) as archive:
        assert archive.namelist() == []

    monkeypatch.undo()
    payload = lab_archive.collect_outputs(work, ["scratch.dat"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        infos = archive.infolist()
        assert len(infos) == 1
        assert infos[0].filename == "scratch.dat"
        assert infos[0].compress_type == zipfile.ZIP_STORED

    assert "ZIP_STORED" in lab.PROGRAM
    assert "ZIP_DEFLATED" not in lab.PROGRAM


def test_hosted_lab_poll_backoff_uses_fast_initial_interval(tmp_path, monkeypatch):
    from conjecture_solver.public.store import Store
    from conjecture_solver.research_service import ResearchService

    (tmp_path / "settings.json").write_text(
        json.dumps({"executor_qualified": True, "executor_socket": "/tmp/fake.sock"})
    )
    store = Store(tmp_path)
    _, visitor = store.create_visitor("127.0.0.1")
    project = store.create_project(visitor["id"], "Poll Backoff")
    assert project is not None
    job = store.enqueue(visitor["id"], "interactive", "", project=project["id"], wall_seconds=60)
    service = ResearchService.create(tmp_path / "study", "Test study", wall_seconds=60)

    polls = {"n": 0}
    monotonic_times = iter([100.0, 100.1, 101.0, 102.5])
    sleeps: list[float] = []

    monkeypatch.setattr(
        service,
        "run",
        lambda *args, **kwargs: {"id": "exp_poll", "status": "running"},
    )

    def fake_read(kind: str, identifier: str):
        polls["n"] += 1
        status = "succeeded" if polls["n"] >= 3 else "running"
        return {"id": identifier, "status": status, "error": None, "execution": {}}

    monkeypatch.setattr(service, "_read", fake_read)
    monkeypatch.setattr("conjecture_solver.public.worker.check_running", lambda *args: None)
    monkeypatch.setattr(lab, "sync_journal", lambda svc: None)
    monkeypatch.setattr(lab.time, "monotonic", lambda: next(monotonic_times))
    monkeypatch.setattr(lab.time, "sleep", lambda seconds: sleeps.append(seconds))

    HostedLab = lab.HostedLab(store, job, service)
    HostedLab.run("echo ok", [])
    assert sleeps == [0.05, 0.05, 0.25]


def test_lab_child_disjoint_cpu_affinity_and_landlock_read_write(tmp_path, monkeypatch):
    available = {0, 1, 2, 3, 4, 5, 6, 7}
    assert lab_child.select_cpu_affinity(available, cpus=2, slot_index=0) == [0, 1]
    assert lab_child.select_cpu_affinity(available, cpus=2, slot_index=1) == [2, 3]
    assert lab_child.select_cpu_affinity(available, cpus=2, slot_index=2) == [4, 5]
    assert lab_child.select_cpu_affinity(available, cpus=2, slot_index=3) == [6, 7]
    # Wraps modulo available cores cleanly (both exact and non-divisible core counts).
    assert lab_child.select_cpu_affinity(available, cpus=2, slot_index=4) == [0, 1]
    assert lab_child.select_cpu_affinity({0, 1, 2, 3, 4, 5}, cpus=4, slot_index=1) == [4, 5, 0, 1]
    assert lab_child.select_cpu_affinity({0, 1}, cpus=4, slot_index=2) == [0, 1]
    assert lab_child.select_cpu_affinity({0, 2, 4, 6}, cpus=2, slot_index=1) == [4, 6]

    cache_mpl = tmp_path / "cache-uid-60002" / "matplotlib"
    cache_warp = tmp_path / "cache-uid-60002" / "warp"
    cache_mpl.mkdir(parents=True)
    cache_warp.mkdir(parents=True)
    policy = tmp_path / ".executor-policy.json"
    policy.write_text(
        json.dumps(
            {
                "uid": 60002,
                "slot_index": 2,
                "work": str(tmp_path),
                "read_write": [str(cache_mpl), str(cache_warp)],
                "cpus": 2,
                "timeout": 30,
                "read_only": ["/usr"],
                "devices": ["/dev/null"],
                "environment": {"PATH": "/usr/bin"},
            }
        )
    )
    recorded_affinity: list[list[int]] = []
    recorded_confine: list[tuple[Any, ...]] = []
    monkeypatch.setattr(lab_child.sys, "argv", ["lab_child.py", str(policy)])
    monkeypatch.setattr(lab_child.os, "getuid", lambda: 0)
    monkeypatch.setattr(lab_child.os, "setgroups", lambda groups: None)
    monkeypatch.setattr(lab_child.os, "setgid", lambda gid: None)
    monkeypatch.setattr(lab_child.os, "setuid", lambda uid: None)
    monkeypatch.setattr(lab_child.os, "umask", lambda mask: 0)
    monkeypatch.setattr(lab_child.os, "sched_getaffinity", lambda pid: available)
    monkeypatch.setattr(
        lab_child.os, "sched_setaffinity", lambda pid, aff: recorded_affinity.append(list(aff))
    )
    monkeypatch.setattr(lab_child.resource, "setrlimit", lambda kind, val: None)
    monkeypatch.setattr(lab_child, "confine", lambda *args: recorded_confine.append(args))
    monkeypatch.setattr(lab_child.os, "execve", lambda *args: None)

    lab_child.main()
    assert recorded_affinity == [[4, 5]]
    assert recorded_confine == [
        (str(tmp_path), ["/usr"], ["/dev/null"], [str(cache_mpl), str(cache_warp)])
    ]


def test_confinement_grants_rw_rights_to_read_write_cache_dirs(tmp_path, monkeypatch):
    work = tmp_path / "work"
    cache = tmp_path / "cache-uid-60001" / "warp"
    work.mkdir()
    cache.mkdir(parents=True)
    recorded_rules: dict[int, int] = {}
    fd_to_path: dict[int, str] = {}
    next_fd = {"n": 200}

    def fake_open(path, flags):
        fd = next_fd["n"]
        next_fd["n"] += 1
        fd_to_path[fd] = str(path)
        return fd

    class FakeLibc:
        def syscall(self, nr, *args):
            if nr == 444:
                return 3 if args[2] == 1 else 77
            if nr == 445:
                rule = args[2]._obj
                recorded_rules[rule.parent_fd] = int(rule.allowed_access)
                return 0
            if nr == 446:
                return 0
            raise AssertionError(f"Unexpected syscall {nr}")

        def prctl(self, *args):
            return 0

    monkeypatch.setattr(confinement.ctypes, "CDLL", lambda *args, **kwargs: FakeLibc())
    monkeypatch.setattr(confinement.os, "open", fake_open)
    monkeypatch.setattr(confinement.os, "close", lambda fd: None)
    monkeypatch.setattr(confinement, "syscall_policy", lambda: None)

    confinement.confine(work, ["/usr"], devices=["/dev/null"], read_write=[str(cache)])
    work_fd = next(fd for fd, p in fd_to_path.items() if p == str(work))
    cache_fd = next(fd for fd, p in fd_to_path.items() if p == str(cache))
    assert recorded_rules[cache_fd] == recorded_rules[work_fd]
    assert recorded_rules[cache_fd] & (1 << 5)  # MAKE_REG allowed


def test_native_persistent_warp_cache_and_multi_gpu_distribution(tmp_path, monkeypatch):
    root = tmp_path / "public-root"
    root.mkdir()
    binary = tmp_path / "fake_lbm.py"
    template = tmp_path / "lbm_template.py"
    binary.write_text("#!/usr/bin/env python3\n")
    template.write_text("# cylinder template {{re}}\n")
    reg_file = root / "tools.json"
    reg_file.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "id": "lbm-cyl",
                        "name": "Warp LBM",
                        "family": "lbm",
                        "qualified": True,
                        "binary": str(binary),
                        "binary_sha256": native.digest(binary),
                        "template": str(template),
                        "template_sha256": native.digest(template),
                        "parameters": {"re": {"default": 100, "integer": True}},
                        "scope": "Test",
                        "qualification": "Test",
                    }
                ]
            }
        )
    )
    (root / "settings.json").write_text(
        json.dumps({"tools_registry": str(reg_file), "gpus": [0, 1]})
    )

    entries = native.registry(root)
    assert entries[0]["gpus"] == ["0", "1"]
    assert entries[0]["warp_cache_path"] == str(root.resolve() / ".cache" / "warp")

    exp_dir = root / "jobs" / "j1" / "study" / "experiments" / "e1" / "workspace"
    case = native.materialize(entries[0], {}, exp_dir)
    assert case["gpus"] == ["0", "1"]
    assert case["warp_cache_path"] == str(root.resolve() / ".cache" / "warp")
    assert not Path(case["warp_cache_path"]).resolve().is_relative_to(exp_dir.resolve())

    # Env WARP_CACHE_PATH takes precedence when already set.
    monkeypatch.delenv("WARP_CACHE_PATH", raising=False)
    assert native.warp_cache_path(case) == root.resolve() / ".cache" / "warp"
    custom_cache = tmp_path / "operator-warp-cache"
    monkeypatch.setenv("WARP_CACHE_PATH", str(custom_cache))
    assert native.warp_cache_path(case) == custom_cache
    monkeypatch.delenv("WARP_CACHE_PATH", raising=False)

    # Multi-GPU lease distributes two concurrent jobs across gpu-0.lock and gpu-1.lock!
    both_entered = threading.Barrier(2, timeout=5)
    release_first_two = threading.Event()
    assigned: list[str] = []
    third_acquired = threading.Event()
    third_gpu: list[str] = []

    def hold_slot() -> None:
        with native.gpu_lease(case) as gpu:
            assigned.append(str(gpu))
            both_entered.wait()
            assert release_first_two.wait(timeout=5)

    t1 = threading.Thread(target=hold_slot)
    t2 = threading.Thread(target=hold_slot)
    t1.start()
    t2.start()
    deadline = time.monotonic() + 5
    while len(assigned) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert set(assigned) == {"0", "1"}
    assert (root / "gpu-0.lock").exists() and (root / "gpu-1.lock").exists()

    def wait_third() -> None:
        with native.gpu_lease(case) as gpu:
            third_gpu.append(str(gpu))
            third_acquired.set()

    t3 = threading.Thread(target=wait_third)
    t3.start()
    time.sleep(0.08)
    assert not third_acquired.is_set()
    release_first_two.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    t3.join(timeout=5)
    assert third_acquired.is_set() and third_gpu[0] in {"0", "1"}


def test_native_execute_case_sets_persistent_warp_cache_and_assigned_gpu(tmp_path, monkeypatch):
    root = tmp_path / "public-root"
    root.mkdir()
    binary = tmp_path / "lbm_runner"
    template = tmp_path / "lbm_template.py"
    binary.write_bytes(b"lbm binary")
    template.write_text("# lbm script\n")
    reg_file = root / "tools.json"
    reg_file.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "id": "lbm-cyl",
                        "name": "Warp LBM",
                        "family": "lbm",
                        "qualified": True,
                        "binary": str(binary),
                        "binary_sha256": native.digest(binary),
                        "template": str(template),
                        "template_sha256": native.digest(template),
                        "parameters": {},
                        "scope": "Test",
                        "qualification": "Test",
                    }
                ]
            }
        )
    )
    (root / "settings.json").write_text(
        json.dumps({"tools_registry": str(reg_file), "gpus": [0, 1]})
    )

    exp_dir = root / "jobs" / "j2" / "workspace"
    entry = native.registry(root)[0]
    native.materialize(entry, {}, exp_dir)
    (exp_dir / "public_native.py").write_bytes(Path(native.__file__).read_bytes())

    seen_env: dict[str, str] = {}

    def fake_run(command, env, stdout, stderr, timeout, check):
        seen_env.update(env)
        out = exp_dir / "lbm-output"
        out.mkdir(exist_ok=True)
        (out / "summary.json").write_text(json.dumps({"checks": {"ok": True}}))
        (out / "evolution.png").write_bytes(b"PNG")

    monkeypatch.delenv("WARP_CACHE_PATH", raising=False)
    monkeypatch.chdir(exp_dir)
    monkeypatch.setattr(native.subprocess, "run", fake_run)

    # Pre-lock gpu-0.lock so execute_case MUST schedule onto GPU "1" without blocking!
    import fcntl

    lock0 = (root / "gpu-0.lock").open("a")
    try:
        fcntl.flock(lock0, fcntl.LOCK_EX)
        native.execute_case()
    finally:
        fcntl.flock(lock0, fcntl.LOCK_UN)
        lock0.close()

    assert seen_env["CUDA_VISIBLE_DEVICES"] == "1"
    assert seen_env["WARP_CACHE_PATH"] == str(root.resolve() / ".cache" / "warp")
    assert (root / ".cache" / "warp").is_dir()
    assert not (exp_dir / ".warp-cache").exists()
