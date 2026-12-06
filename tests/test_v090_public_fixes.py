"""Regression tests for Simjecture v0.9.0 Wave 3A-1 public subsystem fixes."""

from __future__ import annotations

import ast
import base64
import io
import json
import resource
import socket
import stat
import struct
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from conjecture_solver.public import confinement, lab, lab_broker, lab_child, native
from conjecture_solver.public.lifecycle import GuestLifecycle
from conjecture_solver.public.oauth import GitHubLogin
from conjecture_solver.public.server import COOKIE, create_app
from conjecture_solver.public.store import Store

TestClient = pytest.importorskip("fastapi.testclient").TestClient


def _session(app, origin: str = "http://testserver"):
    client = TestClient(app, base_url=origin)
    response = client.post("/api/session", json={}, headers={"Origin": origin})
    assert response.status_code == 200
    client.headers.update({"Origin": origin, "X-CSRF-Token": response.json()["csrf_token"]})
    return client


def _forged_zip_bomb(
    payload_bytes: int, *, filename: str = "bomb.bin", claimed_size: int = 1
) -> bytes:
    """Create a valid DEFLATE ZIP whose headers lie about uncompressed size."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(filename, b"\x00" * payload_bytes)
    raw = bytearray(buf.getvalue())
    lfh = raw.index(b"PK\x03\x04")
    cdh = raw.index(b"PK\x01\x02")
    raw[lfh + 22 : lfh + 26] = struct.pack("<I", claimed_size)
    raw[cdh + 24 : cdh + 28] = struct.pack("<I", claimed_size)
    return bytes(raw)


# --- P0-47: Logout revokes server-side visitor session & matches cookie flags ---


def test_p0_47_logout_revokes_token_replays_and_preserves_account_ownership(tmp_path):
    app = create_app(tmp_path, dispatch=False, secure_cookies=True)
    client = _session(app, origin="https://simjecture.example")
    store = app.state.store
    old_guest_cookie = client.cookies.get(COOKIE)
    guest = store.visitor(old_guest_cookie)
    assert guest is not None
    project = store.create_project(guest["id"], "My Study")

    member_token, member = store.authorize_identity(guest["id"], 9001, "physicist", "Physicist")
    client.cookies.set(COOKIE, member_token)
    client.headers["X-CSRF-Token"] = member["csrf"]

    logout_resp = client.post("/api/auth/logout", json={})
    assert logout_resp.status_code == 200
    set_cookies = logout_resp.headers.get_list("set-cookie")
    visitor_cookie_hdr = next(h for h in set_cookies if h.startswith(f"{COOKIE}="))
    lower_hdr = visitor_cookie_hdr.lower()
    assert "httponly" in lower_hdr
    assert "secure" in lower_hdr
    assert "samesite=strict" in lower_hdr

    # Replaying the pre-logout cookie and CSRF token must be rejected server-side.
    assert store.visitor(member_token) is None
    replay = TestClient(app, base_url="https://simjecture.example")
    replay.cookies.set(COOKIE, member_token)
    replay.headers.update({"Origin": "https://simjecture.example", "X-CSRF-Token": member["csrf"]})
    assert replay.get("/api/me").status_code == 401
    assert replay.post("/api/jobs", json={"mode": "reproduce"}).status_code == 401

    # Re-logging in via a fresh session retains project ownership via preserved account_id.
    fresh = _session(app, origin="https://simjecture.example")
    fresh_guest = store.visitor(fresh.cookies.get(COOKIE))
    assert fresh_guest is not None and fresh_guest["id"] != guest["id"]
    new_token, new_member = store.authorize_identity(
        fresh_guest["id"], 9001, "physicist", "Physicist"
    )
    fresh.cookies.set(COOKIE, new_token)
    fresh.headers["X-CSRF-Token"] = new_member["csrf"]
    assert store.project(project["id"], new_member["id"]) is not None


# --- P0-48: strace trace file lives in 0o700 dir outside job workdir ---


def test_p0_48_strace_trace_path_outside_job_workdir_and_cleaned_up(tmp_path, monkeypatch):
    secret = tmp_path / "host-secret.txt"
    secret.write_text("TOP_SECRET_BROKER_DATA")
    work_root = tmp_path / "work_root"
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            captured["argv"] = list(argv)
            captured["cwd"] = Path(cwd)
            trace_file = Path(argv[argv.index("-o") + 1])
            captured["trace_file"] = trace_file
            captured["trace_dir_mode"] = stat.S_IMODE(trace_file.parent.stat().st_mode)
            # Simulate an adversarial job attempting a symlink swap inside workdir.
            (Path(cwd) / ".executor-trace").symlink_to(secret)
            # Simulate strace writing real trace output to its root-owned trace_file.
            trace_file.write_text("execve(\"/usr/bin/warpx\") = 0\n")
            stdout.write(b"ok\n")
            self.stdin = io.BytesIO()
            self.returncode = 0
            self.pid = 999999

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            pass

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", FakePopen)

    empty_zip = io.BytesIO()
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    req = {
        "command": "warpx input.txt",
        "inputs": base64.b64encode(empty_zip.getvalue()).decode(),
        "outputs": ["*"],
        "timeout": 10,
    }
    cfg = {
        "work_root": str(work_root),
        "path": "/usr/bin:/bin",
        "read_only": ["/usr"],
        "operator_trace": True,
        "cpus": 2,
    }
    res = lab_broker.execute(req, cfg, uid=60001)
    trace_file = captured["trace_file"]
    workdir = captured["cwd"]
    assert isinstance(trace_file, Path) and isinstance(workdir, Path)
    assert not trace_file.resolve().is_relative_to(workdir.resolve())
    assert captured["trace_dir_mode"] == 0o700
    assert "execve" in res["operator_trace"]
    assert "TOP_SECRET_BROKER_DATA" not in res["operator_trace"]
    assert not trace_file.parent.exists()


# --- P0-49: Forged-header ZIP bomb rejected by actual decompressed byte count ---


def test_p0_49_forged_header_zip_bomb_rejected_and_cleaned_up(tmp_path, monkeypatch):
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    # 1) Real forged-header ZIP (claims 1 byte, compresses 129 MiB) rejected & cleaned up.
    bomb = _forged_zip_bomb(129 * 1024 * 1024, filename="sub/bomb.bin", claimed_size=1)
    work = tmp_path / "work_forged"
    work.mkdir()
    with pytest.raises(ValueError):
        lab_broker.unpack(bomb, work, uid=60001)
    assert list(work.rglob("*")) == []

    # 2) Streaming byte counter enforces MAX_FILE_BYTES (128 MiB default) even if header lies.
    class ForgedStreamZip:
        def __init__(self, entries):
            self._entries = entries

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def infolist(self):
            return [e for e, _ in self._entries]

        def open(self, entry):
            for info, payload in self._entries:
                if info is entry:
                    return io.BytesIO(payload)
            raise KeyError(entry.filename)

    def _entry(name: str, claimed_size: int = 1) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name)
        info.file_size = claimed_size
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o100600 << 16
        return info

    monkeypatch.setattr(lab_broker, "MAX_FILE_BYTES", 192 * 1024)
    monkeypatch.setattr(lab_broker, "MAX_BYTES", 320 * 1024)

    # 2a) Single forged entry exceeding per-file limit (claimed=1, actual=256 KiB).
    monkeypatch.setattr(
        lab_broker.zipfile,
        "ZipFile",
        lambda _buf: ForgedStreamZip([(_entry("sub/huge.bin", 1), b"\x00" * (256 * 1024))]),
    )
    work_single = tmp_path / "work_single"
    work_single.mkdir()
    with pytest.raises(ValueError, match="Input size limit exceeded"):
        lab_broker.unpack(b"dummy", work_single, uid=60001)
    assert list(work_single.rglob("*")) == []

    # 2b) Multi-file forged entries exceeding total MAX_BYTES (each claimed=1, actual=180 KiB x 2).
    monkeypatch.setattr(
        lab_broker.zipfile,
        "ZipFile",
        lambda _buf: ForgedStreamZip(
            [
                (_entry("nested/a.bin", 1), b"\x00" * (180 * 1024)),
                (_entry("nested/b.bin", 1), b"\x00" * (180 * 1024)),
            ]
        ),
    )
    work_multi = tmp_path / "work_multi"
    work_multi.mkdir()
    with pytest.raises(ValueError, match="Input size limit exceeded"):
        lab_broker.unpack(b"dummy", work_multi, uid=60001)
    assert list(work_multi.rglob("*")) == []


# --- P0-50: outputs=["*"] excludes .executor-* internals & lab.PROGRAM rejects them ---


def test_p0_50_collect_and_program_exclude_executor_internal_files(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / ".executor-policy.json").write_text('{"uid": 60001}')
    (work / ".executor-stdout").write_text("console")
    (work / ".executor-stderr").write_text("errors")
    (work / ".executor-trace").write_text("trace")
    (work / "nested").mkdir()
    (work / "nested" / ".executor-hidden").write_text("secret")
    (work / "result.csv").write_text("x,y\n1,2\n")
    (work / "nested" / "plot.png").write_bytes(b"PNG")

    payload = lab_broker.collect(work, ["*"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = set(archive.namelist())
    assert names == {"result.csv", "nested/plot.png"}
    assert all(".executor-" not in name for name in names)
    assert 'part.startswith(".executor-")' in lab.PROGRAM


def test_p0_50_execute_unlinks_policy_before_collect(tmp_path, monkeypatch):
    work_root = tmp_path / "work_root"
    policy_seen_by_collect: list[bool] = []
    real_collect = lab_broker.collect

    def spy_collect(directory, outputs):
        policy_seen_by_collect.append((directory / ".executor-policy.json").exists())
        return real_collect(directory, outputs)

    class FakePopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            (Path(cwd) / "out.txt").write_text("hello")
            self.stdin = io.BytesIO()
            self.returncode = 0
            self.pid = 999998

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(lab_broker, "collect", spy_collect)

    empty_zip = io.BytesIO()
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    res = lab_broker.execute(
        {
            "command": "echo hi",
            "inputs": base64.b64encode(empty_zip.getvalue()).decode(),
            "outputs": ["*"],
            "timeout": 10,
        },
        {"work_root": str(work_root), "path": "/usr/bin:/bin", "read_only": ["/usr"]},
        uid=60001,
    )
    assert policy_seen_by_collect == [False]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(res["outputs"]))) as archive:
        assert archive.namelist() == ["out.txt"]


# --- P1: RLIMIT_CPU multiplied by max(1, cpus) in lab_child.py ---


@pytest.mark.parametrize("cpus,timeout,expected_cpu", [(4, 60, 250), (1, 30, 40), (0, 60, 70)])
def test_p1_lab_child_rlimit_cpu_scales_with_cpus(
    tmp_path, monkeypatch, cpus, timeout, expected_cpu
):
    policy = tmp_path / ".executor-policy.json"
    policy.write_text(
        json.dumps(
            {
                "uid": 60001,
                "work": str(tmp_path),
                "cpus": cpus,
                "timeout": timeout,
                "read_only": ["/usr"],
                "devices": ["/dev/null"],
                "environment": {"PATH": "/usr/bin"},
            }
        )
    )
    limits: dict[int, tuple[int, int]] = {}
    monkeypatch.setattr(lab_child.sys, "argv", ["lab_child.py", str(policy)])
    monkeypatch.setattr(lab_child.os, "getuid", lambda: 0)
    monkeypatch.setattr(lab_child.os, "setgroups", lambda groups: None)
    monkeypatch.setattr(lab_child.os, "setgid", lambda gid: None)
    monkeypatch.setattr(lab_child.os, "setuid", lambda uid: None)
    monkeypatch.setattr(lab_child.os, "umask", lambda mask: 0)
    monkeypatch.setattr(lab_child.os, "sched_getaffinity", lambda pid: {0, 1, 2, 3, 4, 5, 6, 7})
    monkeypatch.setattr(lab_child.os, "sched_setaffinity", lambda pid, aff: None)
    monkeypatch.setattr(
        lab_child.resource, "setrlimit", lambda kind, val: limits.__setitem__(kind, val)
    )
    monkeypatch.setattr(lab_child, "confine", lambda work, ro, dev: None)
    monkeypatch.setattr(lab_child.os, "execve", lambda *args: None)

    lab_child.main()
    assert limits[resource.RLIMIT_CPU] == (expected_cpu, expected_cpu)
    assert not policy.exists()


# --- P1: lab_broker psutil None-attr / NoSuchProcess races & early-stop root kill ---


def test_p1_lab_broker_psutil_races_and_early_stop_kills_root_child(tmp_path, monkeypatch):
    import psutil

    class VanishingProc:
        def __init__(self, uids, mem):
            self.info = {"pid": 4242, "uids": uids, "memory_info": mem, "create_time": 1.0}

        def kill(self):
            raise psutil.NoSuchProcess(4242)

        def status(self):
            raise psutil.NoSuchProcess(4242)

    valid_uids = SimpleNamespace(real=60001)
    procs = [
        VanishingProc(None, None),
        VanishingProc(valid_uids, None),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: iter(procs))
    monkeypatch.setattr(psutil, "wait_procs", lambda rows, timeout=5: ([], rows))
    found = lab_broker.processes(60001)
    assert len(found) == 1
    lab_broker.stop_uid(60001)  # Must not raise NoSuchProcess on kill() or status()

    # Verify lingering root child is killed when early stop fires.
    killed = {"kill": 0, "killpg": 0}

    class StubbornPopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            self.stdin = io.BytesIO()
            self.pid = 777777
            self.returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            killed["kill"] += 1
            self.returncode = -9

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [VanishingProc(valid_uids, None)])
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        lab_broker.os, "killpg", lambda pid, sig: killed.__setitem__("killpg", killed["killpg"] + 1)
    )
    monkeypatch.setattr(lab_broker.subprocess, "Popen", StubbornPopen)

    empty_zip = io.BytesIO()
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    res = lab_broker.execute(
        {
            "command": "sleep 10",
            "inputs": base64.b64encode(empty_zip.getvalue()).decode(),
            "outputs": [],
            "timeout": 0.01,
        },
        {"work_root": str(tmp_path / "wr"), "path": "/usr/bin:/bin", "read_only": ["/usr"]},
        uid=60001,
    )
    assert res["stop_reason"] == "time_limit"
    assert killed["kill"] >= 1 and killed["killpg"] >= 1


# --- P1: Landlock ABI >= 3 includes LANDLOCK_ACCESS_FS_TRUNCATE on device rules ---


@pytest.mark.parametrize("abi,expect_truncate", [(3, True), (4, True), (2, False)])
def test_p1_confinement_landlock_device_truncate_right(tmp_path, monkeypatch, abi, expect_truncate):
    recorded_rules: dict[int, int] = {}
    fd_to_path: dict[int, str] = {}
    next_fd = {"n": 100}

    def fake_open(path, flags):
        fd = next_fd["n"]
        next_fd["n"] += 1
        fd_to_path[fd] = str(path)
        return fd

    def fake_close(fd):
        pass

    class FakeLibc:
        def syscall(self, nr, *args):
            if nr == 444:
                return abi if args[2] == 1 else 55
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
    monkeypatch.setattr(confinement.os, "close", fake_close)
    monkeypatch.setattr(confinement, "syscall_policy", lambda: None)

    confinement.confine(tmp_path, ["/usr"], devices=["/dev/null"])
    dev_null_fd = next(fd for fd, p in fd_to_path.items() if p == "/dev/null")
    allowed = recorded_rules[dev_null_fd]
    assert bool(allowed & (1 << 14)) is expect_truncate
    assert (allowed & (2 | 4)) == (2 | 4)


# --- P1: native.py derives gpu.lock from root & remains strictly standalone ---


def test_p1_native_gpu_lock_derived_from_root_and_stays_standalone(tmp_path):
    source_path = Path(native.__file__)
    source_text = source_path.read_text()
    assert "/srv/simjecture-public/gpu.lock" not in source_text
    tree = ast.parse(source_text)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("conjecture_solver")
            assert node.level == 0
            assert "path_safety" not in node.module and "fs_atomic" not in node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("conjecture_solver")

    root = tmp_path / "custom-public-root"
    root.mkdir()
    binary = tmp_path / "warpx"
    template = tmp_path / "template.txt"
    binary.write_bytes(b"bin")
    template.write_text("cells = {{n}}\n")
    reg_file = root / "tools.json"
    reg_file.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "id": "warpx-1d",
                        "name": "WarpX 1D",
                        "family": "warpx",
                        "qualified": True,
                        "binary": str(binary),
                        "binary_sha256": native.digest(binary),
                        "template": str(template),
                        "template_sha256": native.digest(template),
                        "parameters": {"n": {"default": 32, "integer": True}},
                        "scope": "Test",
                        "qualification": "Test",
                    }
                ]
            }
        )
    )
    (root / "settings.json").write_text(json.dumps({"tools_registry": str(reg_file)}))

    entries = native.registry(root)
    assert len(entries) == 1
    assert entries[0]["gpu_lock"] == str(root.resolve() / "gpu.lock")

    dest = root / "jobs" / "j1" / "study" / "work"
    case = native.materialize(entries[0], {}, dest)
    assert case["gpu_lock"] == str(root.resolve() / "gpu.lock")

    with native.gpu_lease(case):
        assert (root / "gpu.lock").exists()

    alt_root = tmp_path / "alt-root"
    with native.gpu_lease({"family": "lbm"}, root=alt_root):
        assert (alt_root / "gpu.lock").exists()


# --- P1: OAuth inlet SO_PEERCRED OSError resilience & atomic oauth_consume+hold ---


def test_p1_oauth_inlet_survives_peercred_oserror(tmp_path, monkeypatch):
    store = Store(tmp_path)
    login = GitHubLogin(store, lambda: {"public_origin": "https://simjecture.example"})
    real_socket = socket.socket
    fail_once = {"armed": True}

    class FlakyAcceptSocket(real_socket):
        def accept(self):
            conn, addr = super().accept()
            if fail_once["armed"]:
                fail_once["armed"] = False

                class BrokenPeerConn:
                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        conn.close()

                    def settimeout(self, timeout):
                        pass

                    def getsockopt(self, *args):
                        raise OSError("simulated peer disconnect on SO_PEERCRED")

                return BrokenPeerConn(), addr
            return conn, addr

    monkeypatch.setattr(socket, "socket", FlakyAcceptSocket)
    login.start_inlet()
    sock_path = str(store.root / ".oauth-inlet.sock")
    try:
        # First connection triggers OSError on SO_PEERCRED, so thread must NOT die.
        with real_socket(socket.AF_UNIX, socket.SOCK_STREAM) as c1:
            c1.settimeout(3)
            c1.connect(sock_path)
        time.sleep(0.05)
        # Second valid connection must still be handled cleanly by the same inlet thread.
        with real_socket(socket.AF_UNIX, socket.SOCK_STREAM) as c2:
            c2.settimeout(3)
            c2.connect(sock_path)
            c2.sendall(b'{"client_id":"cid","client_secret":"csec"}\n')
            assert b"loaded in memory" in c2.recv(200)
        assert login.ready()
    finally:
        login.close()


def test_p1_oauth_consume_atomically_creates_handoff_lease(tmp_path):
    store = Store(tmp_path)
    _, guest = store.create_visitor("127.0.0.1")
    project = store.create_project(guest["id"], "In-flight OAuth study")
    gc = GuestLifecycle(store, lambda: {"guest_lease_seconds": 60})
    gc.lease(guest["id"], "tab-lease-1234567890")
    state, _ = store.oauth_start(guest["id"])

    # Simulate browser tab lease expiring while the user was completing GitHub 2FA.
    with store.connect(write=True) as db:
        db.execute(
            "UPDATE visitor_leases SET expires=? WHERE visitor=?",
            (time.time() - 5, guest["id"]),
        )
        db.execute("UPDATE visitors SET last_seen=? WHERE id=?", (time.time() - 500, guest["id"]))

    pending = store.oauth_consume(state)
    assert pending is not None and pending["visitor"] == guest["id"]
    # Immediately ticking GuestLifecycle without a separate oauth_hold() must NOT retire guest!
    gc.tick()
    assert store.project(project["id"], guest["id"]) is not None
    # Single-use replay of state is rejected.
    assert store.oauth_consume(state) is None
    # Retiring/expired visitors cannot consume OAuth states either.
    _, retiring = store.create_visitor("127.0.0.2")
    s2, _ = store.oauth_start(retiring["id"])
    with store.connect(write=True) as db:
        db.execute("UPDATE visitors SET retiring=1 WHERE id=?", (retiring["id"],))
    assert store.oauth_consume(s2) is None


def test_p0_50_program_runtime_rejects_executor_internal_archive_entry(tmp_path):
    """Execute lab.PROGRAM against a local UNIX socket returning a .executor-* output."""
    import subprocess
    import sys
    import threading

    sock_path = tmp_path / "broker.sock"
    evil_zip = io.BytesIO()
    with zipfile.ZipFile(evil_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(".executor-policy.json", '{"uid": 60001}')

    def serve_once():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(str(sock_path))
            srv.listen(1)
            conn, _ = srv.accept()
            with conn:
                conn.recv(65536)
                resp = {
                    "returncode": 0,
                    "stop_reason": None,
                    "seconds": 0.1,
                    "uid": 60001,
                    "landlock_abi": 3,
                    "stdout": "",
                    "stderr": "",
                    "outputs": base64.b64encode(evil_zip.getvalue()).decode(),
                    "missing": [],
                }
                conn.sendall(json.dumps(resp).encode() + b"\n")

    thread = threading.Thread(target=serve_once, daemon=True)
    thread.start()
    deadline = time.monotonic() + 3
    while not sock_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)

    run_dir = tmp_path / "run"
    (run_dir / "payload").mkdir(parents=True)
    (run_dir / "lab-request.json").write_text(
        json.dumps(
            {
                "command": "echo ok",
                "inputs": [],
                "modes": {},
                "outputs": ["*"],
                "timeout": 5,
                "name": "test",
                "kind": "command",
                "socket": str(sock_path),
                "runtime_index": [],
            }
        )
    )
    (run_dir / "lab-execute.py").write_text(lab.PROGRAM)
    proc = subprocess.run(
        [sys.executable, "lab-execute.py"], cwd=run_dir, capture_output=True, text=True, timeout=10
    )
    thread.join(timeout=5)
    assert proc.returncode != 0
    assert "Unsafe output" in proc.stderr
    assert not (run_dir / "generated" / ".executor-policy.json").exists()


def test_p1_lab_broker_rglob_toctou_file_not_found_does_not_crash(tmp_path, monkeypatch):
    """A vanishing file during storage check (rglob -> lstat TOCTOU) must not crash execute()."""
    ticks = {"n": 0}

    class DisappearingPath:
        def lstat(self):
            raise FileNotFoundError("vanished between rglob and lstat")

    real_rglob = Path.rglob

    def flaky_rglob(self, pattern):
        items = list(real_rglob(self, pattern))
        if self.name.startswith("lab-") and ticks["n"] == 1:
            return [DisappearingPath(), *items]
        return items

    class TwoTickPopen:
        def __init__(self, argv, cwd, stdout, stderr, **kwargs):
            self.stdin = io.BytesIO()
            self.pid = 888888
            self.returncode = 0

        def poll(self):
            ticks["n"] += 1
            return None if ticks["n"] == 1 else 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(lab_broker, "stop_uid", lambda uid: None)
    monkeypatch.setattr(lab_broker, "processes", lambda uid: [])
    monkeypatch.setattr(lab_broker, "landlock_abi", lambda: 3)
    monkeypatch.setattr(lab_broker.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(lab_broker.subprocess, "Popen", TwoTickPopen)
    monkeypatch.setattr(lab_broker.time, "sleep", lambda _: None)
    monkeypatch.setattr(Path, "rglob", flaky_rglob)

    empty_zip = io.BytesIO()
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    res = lab_broker.execute(
        {
            "command": "echo ok",
            "inputs": base64.b64encode(empty_zip.getvalue()).decode(),
            "outputs": [],
            "timeout": 10,
        },
        {"work_root": str(tmp_path / "wr"), "path": "/usr/bin:/bin", "read_only": ["/usr"]},
        uid=60001,
    )
    assert res["returncode"] == 0 and res["stop_reason"] is None
