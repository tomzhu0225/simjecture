"""Adversarial regression and stress tests for Simjecture v0.9.2 core bugfixes."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

from conjecture_solver import (
    cylinder_lbm,
    elmer,
    lean_check,
    mpi_launch,
    process_identity,
)
from conjecture_solver import writing_engine as we
from conjecture_solver.execution import local_compute_slot
from conjecture_solver.execution_registry import MachineRegistry
from conjecture_solver.execution_scheduler import select_worker
from conjecture_solver.execution_transport import Transport
from conjecture_solver.execution_worker import Worker
from conjecture_solver.llm import (
    IncompleteCompletion,
    MissingCredential,
    OpenAICompatibleClient,
)
from conjecture_solver.mvp_agent import BubblewrapSandbox, MVPAgentConfig
from conjecture_solver.mvp_schemas import MVPArtifactInput
from conjecture_solver.session_pool.acp_transport import (
    ACPPersistentTransport,
)
from conjecture_solver.session_pool.builtin_transport import BuiltinPersistentTransport
from conjecture_solver.session_pool.codex_transport import (
    CodexAppServerTransport,
    _sanitize_error_text,
)
from conjecture_solver.session_pool.manager import WorkspaceSessionPool
from conjecture_solver.session_pool.types import (
    PersistentFallbackError,
    SessionKey,
    TurnRequest,
    TurnResult,
)
from conjecture_solver.worker_protocol import (
    Experiment,
    WorkerConfig,
    fingerprint,
    private_put,
)

# ---------------------------------------------------------------------------
# A. Writing Engine & LaTeX Security / Correctness
# ---------------------------------------------------------------------------


def test_tectonic_cannot_read_or_write_outside_files_root(tmp_path: Path) -> None:
    tc = we.detect_writing_toolchain()
    if not tc["engines"]["tectonic"]["available"]:
        pytest.skip("Tectonic not installed")

    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOPSECRETLEAKTOKEN99999\n", encoding="utf-8")
    files = tmp_path / "files"
    files.mkdir()

    # 1. Path traversal \input{../host_secret.txt} and absolute \input{/etc/hostname}
    (files / "exfil.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "A: \\input{../host_secret.txt}\n"
        "B: \\input{/etc/hostname}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    res_read = we.compile_tex(files, "exfil.tex", engine="tectonic", render_pages=False)
    assert res_read["ok"] is False
    assert not (files / "exfil.pdf").exists()

    # 2. Macro-obfuscated traversal + \openout escape outside build dir
    (files / "write_escape.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\newwrite\\outf\n"
        "\\immediate\\openout\\outf=../escaped_write.txt\n"
        "\\immediate\\write\\outf{PWNED}\n"
        "\\immediate\\closeout\\outf\n"
        "Hello\n\\end{document}\n",
        encoding="utf-8",
    )
    we.compile_tex(files, "write_escape.tex", engine="tectonic", render_pages=False)
    assert not (tmp_path / "escaped_write.txt").exists()
    assert not (files / ".simjecture_writing" / "build" / "escaped_write.txt").exists()


def test_tex_live_and_bibtex_protect_leading_dash_filenames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = tmp_path / "files"
    files.mkdir()
    tex_file = files / "-shell-escape.tex"
    tex_file.write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
    build_dir = tmp_path / "build"
    build_dir.mkdir()

    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        seen_cmds.append(list(cmd))
        if cmd[0] == "/fake/pdflatex":
            (build_dir / "-shell-escape.aux").write_text("\\bibdata{refs}\n")
            (build_dir / "-shell-escape.log").write_text("Output written\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    tc = {
        "engines": {
            "pdflatex": {"available": True, "path": "/fake/pdflatex"},
            "bibtex": {"available": True, "path": "/fake/bibtex"},
        }
    }
    we._run_tex_engine("pdflatex", "/fake/pdflatex", tex_file, build_dir, timeout_seconds=10, tc=tc)
    assert len(seen_cmds) >= 2
    pdflatex_cmd = seen_cmds[0]
    assert "--" in pdflatex_cmd
    assert pdflatex_cmd[pdflatex_cmd.index("--") + 1] == "./-shell-escape.tex"
    bibtex_cmd = seen_cmds[1]
    assert "--" in bibtex_cmd
    assert bibtex_cmd[bibtex_cmd.index("--") + 1] == "./-shell-escape.aux"


def test_review_comment_newline_injection_and_reviewer2_paragraphs(tmp_path: Path) -> None:
    # 1. Newline in comment id must not inject raw LaTeX out of % BEGIN_COMMENT
    files = tmp_path / "files"
    files.mkdir()
    ledger = {
        "manuscript": "main.tex",
        "comments": [
            {
                "id": "R1-1\n\\input{/etc/passwd}",
                "reviewer": "Reviewer 1",
                "quote": "Please check convergence.",
                "notes": "Checked.",
            }
        ],
    }
    scaffold = we.scaffold_response_letter(files, ledger)
    for line in scaffold["content"].splitlines():
        assert not line.lstrip().startswith("\\input{"), f"Raw LaTeX injected: {line!r}"

    # 2. Reviewer 2 unnumbered multi-paragraph review must keep Reviewer 2 identity
    review_text = (
        "Reviewer 2:\n"
        "First unnumbered concern about boundary conditions.\n\n"
        "Second unnumbered concern about grid resolution.\n"
    )
    parsed = we.parse_review_comments(review_text)
    assert len(parsed) == 2
    assert all(item["reviewer"] == "Reviewer 2" for item in parsed)
    assert [item["id"] for item in parsed] == ["R2-1", "R2-2"]
    assert "Reviewer 2" not in parsed[0]["quote"]


def test_pdf_render_cache_respects_max_pages_increase_and_numeric_sort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = tmp_path / "files"
    files.mkdir()
    pdf_path = files / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%fake-content\n")

    render_calls: list[int] = []

    def fake_render_into_dir(
        _pdf: Path, out_dir: Path, *, dpi: int, max_pages: int, renderer: dict[str, Any]
    ) -> tuple[int, list[dict[str, Any]]]:
        del dpi, renderer
        render_calls.append(max_pages)
        out_dir.mkdir(parents=True, exist_ok=True)
        total = 5
        pages = []
        for idx in range(1, min(total, max_pages) + 1):
            p = out_dir / f"page_{idx:03d}.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([idx]))
            pages.append({"page": idx, "width": 100, "height": 100, "bytes": p.stat().st_size})
        return total, pages

    monkeypatch.setattr(we, "_render_pdf_into_dir", fake_render_into_dir)
    monkeypatch.setattr(
        we,
        "detect_writing_toolchain",
        lambda **_kw: {"pdf_renderer": {"available": True, "backend": "fake"}},
    )

    first = we._render_pdf_file_cached(files, pdf_path, dpi=150, max_pages=1)
    assert first["page_count"] == 1
    assert first["truncated"] is True

    second = we._render_pdf_file_cached(files, pdf_path, dpi=150, max_pages=5)
    assert second["page_count"] == 5
    assert second["truncated"] is False
    assert render_calls == [1, 5]


def test_latexdiff_timeout_degrades_gracefully_and_symlink_snapshot_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = tmp_path / "files"
    files.mkdir()
    old_f = tmp_path / "old.tex"
    new_f = tmp_path / "new.tex"
    old_f.write_text("\\documentclass{article}\\begin{document}A\\end{document}\n")
    new_f.write_text("\\documentclass{article}\\begin{document}B\\end{document}\n")

    def raise_timeout(*_a: Any, **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="latexdiff", timeout=30)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    tc = {
        "can_latexdiff": True,
        "diff_tools": {"perl": {"path": "/usr/bin/perl"}, "latexdiff": {"path": "/usr/bin/ld"}},
    }
    res = we._try_latexdiff_compile(files, old_f, new_f, "main.tex", tc)
    assert res["compiled"] is False
    assert "timed out" in res["reason"].lower()

    # Symlink snapshot dir must be rejected rather than deleted/followed
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    snaps = files / ".simjecture_writing" / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    (snaps / "evil-snap").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        we.create_snapshot(files, "evil-snap", overwrite=True)
    assert outside.is_dir()

    # Underscore font name in CJK template must be LaTeX-escaped inside \texttt{...}
    monkeypatch.setattr(
        we,
        "detect_writing_toolchain",
        lambda **_kw: {
            "cjk_fonts": ["AR_PL_UMing_CN"],
            "engines": {"tectonic": {"available": False}},
        },
    )
    tpl = we._template_contents()["chinese_report"]["content"]
    assert r"\texttt{AR\_PL\_UMing\_CN}" in tpl


# ---------------------------------------------------------------------------
# B. Session Pool Concurrency, Leak & Secret Redaction Bugs
# ---------------------------------------------------------------------------


def _make_turn_request(tmp_path: Path, name: str = "t1") -> TurnRequest:
    turn_dir = tmp_path / "projects" / "p1" / "turns" / name
    turn_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text("hello", encoding="utf-8")
    return TurnRequest(
        turn_dir=turn_dir,
        prompt="hello",
        prompt_file=prompt_file,
        events_path=turn_dir / "events.jsonl",
        native_log_path=turn_dir / "native.log",
        config={"api_key": "sk-secret-key-1234567890"},
        cwd=tmp_path,
        extra_dirs=(),
        workspace_root=tmp_path / "ws",
        project_id="p1",
    )


def test_session_pool_evict_during_warm_does_not_fallback_or_leak_transport(
    tmp_path: Path,
) -> None:
    warm_started = threading.Event()
    allow_warm_finish = threading.Event()
    fallback_calls: list[str] = []

    class SlowWarmTransport:
        backend = "codex"
        pid = 424242
        cursor = "cur-1"

        def __init__(self) -> None:
            self.closed_count = 0
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

        def warm(self) -> str | None:
            warm_started.set()
            allow_warm_finish.wait(timeout=3.0)
            # Simulate warm completing after evict closed the old handle
            self.alive = True
            return self.cursor

        def run_turn(self, *_a: Any, **_kw: Any) -> TurnResult:
            return TurnResult(answer="ok", cursor=self.cursor)

        def interrupt(self) -> None:
            pass

        def close(self) -> None:
            self.closed_count += 1
            self.alive = False

    created: list[SlowWarmTransport] = []

    def factory(_key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SlowWarmTransport:
        t = SlowWarmTransport()
        created.append(t)
        return t

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    ws = tmp_path / "ws"
    ws.mkdir()
    key = SessionKey(str(ws), "p1", "main", "codex", "m", "", str(tmp_path))
    req = _make_turn_request(tmp_path)
    try:
        pool.start_turn(
            None,
            "p1",
            key=key,
            request=req,
            on_fallback=lambda: (fallback_calls.append("fallback"), {"ok": True})[1],
        )
        assert warm_started.wait(timeout=2.0)
        pool.evict(ws, "p1")
        allow_warm_finish.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if (req.turn_dir / "process.json").exists():
                data = json.loads((req.turn_dir / "process.json").read_text())
                if data.get("completed"):
                    break
            time.sleep(0.02)
        assert fallback_calls == [], "Evicted turn must NOT trigger on_fallback!"
        assert len(created) == 1
        assert created[0].alive is False, "Transport leaked alive after evict-during-warm race!"
        assert created[0].closed_count >= 2
    finally:
        pool.shutdown()


def test_session_pool_evict_prewarming_turn_does_not_fallback(tmp_path: Path) -> None:
    warm_started = threading.Event()
    allow_warm = threading.Event()
    fallback_calls: list[str] = []

    class PrewarmTransport:
        backend = "agy"
        pid = 11111
        cursor = "c1"

        def __init__(self) -> None:
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

        def warm(self) -> str | None:
            warm_started.set()
            allow_warm.wait(timeout=3.0)
            raise PersistentFallbackError("closed during warm")

        def run_turn(self, *_a: Any, **_kw: Any) -> TurnResult:
            return TurnResult(answer="ok", cursor=self.cursor)

        def interrupt(self) -> None:
            pass

        def close(self) -> None:
            self.alive = False

    pool = WorkspaceSessionPool(
        reaper_interval_seconds=0,
        transport_factory=lambda *_: PrewarmTransport(),
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    key = SessionKey(str(ws), "p1", "main", "agy", "m", "", str(tmp_path))
    req = _make_turn_request(tmp_path, "t2")
    try:
        pool.prewarm(ws, "p1", key=key, config={})
        assert warm_started.wait(timeout=2.0)
        pool.start_turn(
            None,
            "p1",
            key=key,
            request=req,
            on_fallback=lambda: (fallback_calls.append("fallback"), {"ok": True})[1],
        )
        time.sleep(0.05)
        pool.evict(ws, "p1")
        allow_warm.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if (
                (req.turn_dir / "process.json").exists()
                and json.loads((req.turn_dir / "process.json").read_text()).get("completed")
            ):
                break
            time.sleep(0.02)
        assert fallback_calls == [], "Evicting a turn joining prewarm must NOT trigger fallback!"
    finally:
        pool.shutdown()


def test_builtin_transport_close_during_warm_cleans_secret_config_and_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    transport = BuiltinPersistentTransport(
        config={"api_key": "sk-top-secret-builtin-key-999"},
        cwd=tmp_path,
        workspace_root=ws,
        project_id="p1",
        warm_timeout=5.0,
    )
    spawned = threading.Event()
    killed: list[int] = []

    class FakeProc:
        pid = 555555
        returncode: int | None = None
        stdin = SimpleNamespace(write=lambda _s: None, flush=lambda: None, close=lambda: None)
        stdout = SimpleNamespace(__iter__=lambda self: iter([]), close=lambda: None)
        stderr = SimpleNamespace(__iter__=lambda self: iter([]), close=lambda: None)

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self.returncode = 0
            return 0

    def fake_popen(*_a: Any, **_kw: Any) -> FakeProc:
        spawned.set()
        # Simulate close() racing right while Popen is creating the child
        transport.close()
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(os, "killpg", lambda pid, _sig: killed.append(pid))

    with pytest.raises(PersistentFallbackError):
        transport.warm()
    assert spawned.is_set()
    assert not list((ws / "turn-connections").glob("warm-*.json")), "Secret config leaked on disk!"
    assert transport.is_alive() is False


def test_builtin_transport_stop_honored_under_continuous_events(tmp_path: Path) -> None:
    import queue as q_mod

    transport = BuiltinPersistentTransport(
        config={}, cwd=tmp_path, workspace_root=tmp_path, project_id="p1"
    )
    events_q: q_mod.Queue[dict[str, Any] | None] = q_mod.Queue()
    for i in range(50):
        events_q.put({"event": "heartbeat", "seq": i})

    interrupted = threading.Event()
    transport.interrupt = lambda: interrupted.set()  # type: ignore[method-assign]

    class DummyProc:
        pid = 12345
        returncode = None

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    # After 1st heartbeat, stop_requested() becomes True; interrupt() must be called promptly
    def stop_check() -> bool:
        return True

    def stopper() -> None:
        # Push EOF shortly after interrupt() is called so wait terminates
        if interrupted.wait(timeout=1.5):
            while not events_q.empty():
                events_q.get_nowait()
            events_q.put(None)

    t = threading.Thread(target=stopper, daemon=True)
    t.start()
    result = transport._wait_for_turn_done(DummyProc(), events_q, "turn-1", stop_check)  # type: ignore[arg-type]
    t.join(timeout=2.0)
    assert interrupted.is_set(), "stop_requested() starved by continuous stdout events!"
    assert result.interrupted is True


def test_acp_close_does_not_sigkill_already_reaped_pid_and_redacts_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = ACPPersistentTransport("agy", cwd=tmp_path)
    # 1. Redaction in stderr tail
    with transport._stderr_lock:
        transport._stderr_buf.extend(
            b'HTTP 401 {"api_key": "supersecretvalue123"} '
            b"Bearer tok_abcdefgh12345 sk-secret1234567890"
        )
    tail = transport._stderr_tail()
    assert "supersecretvalue123" not in tail
    assert "tok_abcdefgh12345" not in tail
    assert "sk-secret1234567890" not in tail

    # 2. Already-exited and reaped process must NOT get blind os.killpg(SIGKILL)
    reaped_proc = SimpleNamespace(
        pid=987654,
        returncode=0,
        stdin=None,
        stdout=None,
        stderr=None,
        poll=lambda: 0,
        wait=lambda timeout=None: 0,
    )
    transport._proc = reaped_proc  # type: ignore[assignment]
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killpg_calls.append((pid, int(sig))))
    transport.close()
    assert killpg_calls == [], f"Blind SIGKILL sent to already-reaped PID: {killpg_calls}"


def test_codex_secret_redaction_json_keys_and_zero_wall_seconds(tmp_path: Path) -> None:
    # 1. JSON-quoted secret keys must be redacted
    raw = '{"api_key": "my_real_secret_key_98765", "access_token": "tok_xyz123456789"}'
    sanitized = _sanitize_error_text(raw)
    assert "my_real_secret_key_98765" not in sanitized
    assert "tok_xyz123456789" not in sanitized

    # 2. wall_seconds=0 must mean unbounded, not instant timeout
    transport = CodexAppServerTransport("codex", cwd=tmp_path)
    transport._cursor = "thr-1"
    transport._proc = SimpleNamespace(poll=lambda: None, pid=12345)  # type: ignore[assignment]
    seen_deadlines: list[float | None] = []

    def fake_round(
        _tid: str,
        _prompt: str,
        _req: TurnRequest,
        *,
        deadline: float | None,
        **_kw: Any,
    ) -> tuple[str, dict[str, int], bool, list[str]]:
        seen_deadlines.append(deadline)
        return "done", {}, False, []

    transport._run_turn_round = fake_round  # type: ignore[method-assign]
    req = _make_turn_request(tmp_path, "t-codex-0")
    req.wall_seconds = 0.0
    res = transport.run_turn(
        req,
        emit_event_fn=lambda _e: None,
        emit_native_line=lambda _l: None,
        steering_requested=lambda: False,
        consume_steering=lambda: [],
        stop_requested=lambda: False,
    )
    assert seen_deadlines == [None]
    assert res.interrupted is False
    assert res.answer == "done"


# ---------------------------------------------------------------------------
# C. Execution Pool, Transport & Worker Protocol Bugs
# ---------------------------------------------------------------------------


def test_ssh_transport_rejects_option_injection_and_private_put_is_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. known_hosts with newline or double-quote must be rejected
    for bad_kh in ("/tmp/kh\nProxyCommand=id", '/tmp/kh" -o ProxyCommand=id'):
        t = Transport(
            {
                "id": "m1",
                "kind": "ssh",
                "host": "example.com",
                "root": "/tmp/worker",
                "known_hosts": bad_kh,
            }
        )
        with pytest.raises(ValueError):
            t.command(["echo", "hi"])

    # 2. identity_file / control_path with leading dash or newline must be rejected
    for field, bad_val in (
        ("identity_file", "-oProxyCommand=id"),
        ("control_path", "/tmp/sock\nProxyCommand=id"),
    ):
        t = Transport(
            {
                "id": "m2",
                "kind": "ssh",
                "host": "example.com",
                "root": "/tmp/worker",
                field: bad_val,
            }
        )
        with pytest.raises(ValueError):
            t.command(["echo", "hi"])

    # 3. Experiment.validate_files must raise ValueError/ValidationError, not TypeError, on bad hash
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Experiment.model_validate(
            {
                "id": "job_" + "a" * 40,
                "binding": {"source": "a.py", "inputs": {"a.py": None}, "args": []},
                "outputs": ["out.json"],
                "deadline": time.time() + 60,
                "timeout": 10,
                "config_sha256": "b" * 64,
            }
        )

    # 4. private_put must create file atomically with 0o600 (never via 0o644 put() + chmod())
    secret_path = tmp_path / "sec" / "creds.json"
    observed_modes: list[int] = []
    real_replace = os.replace

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst) == secret_path:
            observed_modes.append(Path(src).stat().st_mode & 0o777)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    private_put(secret_path, {"password": "secret"})
    assert (secret_path.stat().st_mode & 0o777) == 0o600
    assert observed_modes == [0o600], f"Temp file before replace was not 0o600: {observed_modes}"


def test_worker_queued_expiry_corrupt_staging_retry_and_scheduler_receipt(tmp_path: Path) -> None:
    worker = Worker(tmp_path / "worker")
    cfg = WorkerConfig().model_dump(mode="json")
    private_put(worker.root / "config.json", cfg)
    job_id = "job_" + "1" * 40
    source_bytes = b"print('ok')\n"
    expected_sha = checksum_bytes(source_bytes)
    worker.create(
        {
            "id": job_id,
            "binding": {"source": "run.py", "inputs": {"run.py": expected_sha}, "args": []},
            "outputs": ["out.json"],
            "deadline": time.time() + 60,
            "timeout": 10,
            "config_sha256": fingerprint(cfg),
        }
    )

    # 1. Corrupt partial upload must be cleaned up on hash mismatch so retry succeeds
    bad_b64 = base64.b64encode(b"corrupt_data").decode()
    with pytest.raises(ValueError, match="hash mismatch"):
        worker.stage(job_id, "run.py", 0, bad_b64, final=True)
    good_b64 = base64.b64encode(source_bytes).decode()
    ack = worker.stage(job_id, "run.py", 0, good_b64, final=True)
    assert ack["complete"] is True

    # 2. Non-string data must raise ValueError, not TypeError
    with pytest.raises(ValueError):
        worker.stage(job_id, "run.py", 0, 12345, final=False)  # type: ignore[arg-type]

    # 3. Queued job past deadline without a live process must expire in reconcile_locked
    state_path = worker.directory(job_id) / "state.json"
    st = json.loads(state_path.read_text())
    st.update(status="queued", process=None, deadline=time.time() - 5)
    state_path.write_text(json.dumps(st))
    reconciled = worker.status(job_id)
    assert reconciled["status"] == "timed_out"

    # 4. select_worker with receipt=None must not store literal string "None"
    reg = MachineRegistry(tmp_path / "reg")
    reg.save({"id": "local-node", "kind": "local", "root": str(worker.root)})
    pool = {
        "registry": str(reg.root),
        "workers": {
            "local-node": {
                "profile": reg.machine("local-node").model_dump(mode="json"),
                "probe": {"features": {"experiment_monitor": True}},
            }
        },
        "capabilities": {},
    }
    select_worker(
        pool,
        None,
        "local-node",
        {"cpus": 1},
        reservation="job_x",
        receipt=None,
        deadline=time.time() - 10,
        _preprobed={"local-node": []},
    )
    book = json.loads((reg.root / "allocations.json").read_text())
    assert book["job_x"]["receipt"] is None

    # Expired allocation must not block routing update in MachineRegistry.save()
    reg.save({"id": "local-node", "kind": "local", "root": str(tmp_path / "worker2")})

    # 5. local_compute_slot must reject symlinked lock file instead of truncating target
    lock_root = tmp_path / "locks"
    slot_dir = lock_root / "compute_slots"
    slot_dir.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("DO_NOT_TRUNCATE")
    (slot_dir / "cpu-0.lock").symlink_to(victim)
    with (
        pytest.raises((OSError, ValueError)),
        local_compute_slot(lock_root, job_id="j1", needs_gpu=False),
    ):
        pass
    assert victim.read_text() == "DO_NOT_TRUNCATE"


def checksum_bytes(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# D. Sandbox, Process Runner, Process Identity & MPI Bugs
# ---------------------------------------------------------------------------


def test_sandbox_root_mount_bypass_readonly_dir_cleanup_and_mpi_rss_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.execution import probe_execution_backend

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "secret.txt").write_text("UNDECLARED_SECRET")
    prog = ws / "prog.py"
    prog.write_text("print('hi')\n")

    sandbox = BubblewrapSandbox(ws, MVPAgentConfig(max_command_seconds=10))
    # 1. _regular_workspace_file must reject workspace root "." / ""
    for bad_rel in (".", "./", ""):
        with pytest.raises(ValueError):
            sandbox._regular_workspace_file(bad_rel, allow_directory=True)

    # 2. OpenMPI CPU capability must enable resident-memory guard in Bubblewrap
    mpi_cap = SimpleNamespace(
        assert_runtime_identity=lambda: None,
        runtime_root=tmp_path / "qe",
        container_root="/opt/acs-capabilities/qe",
        container_executable="/opt/acs-capabilities/qe/bin/python",
        read_only_mounts=[],
        device_paths=[],
        environment={"OPAL_PREFIX": "/opt/acs-capabilities/qe", "OMPI_MCA_btl": "self,tcp"},
    )
    sandbox.capabilities = SimpleNamespace(get=lambda _n: mpi_cap)  # type: ignore[assignment]
    guard_seen: list[bool] = []
    with monkeypatch.context() as mp:
        mp.setattr(
            sandbox,
            "_run_command",
            lambda *_a, **_kw: (guard_seen.append(sandbox._resident_memory_guard), None)[1],
        )
        sandbox.run_capability("qe", ("run.py",))
    assert guard_seen == [True], "OpenMPI capability should enable resident-memory guard!"

    # 3. Read-only directory created inside declared view must not crash cleanup
    if probe_execution_backend("bubblewrap")["available"]:
        ro_prog = ws / "make_ro.py"
        ro_prog.write_text(
            "import os\nfrom pathlib import Path\n"
            "d = Path('locked_dir')\nd.mkdir()\n(d / 'out.txt').write_text('ok')\n"
            "os.chmod(d, 0o500)\n"
        )
        res = sandbox.run_python(
            ("make_ro.py",),
            input_artifacts=(
                MVPArtifactInput(path="make_ro.py", sha256=sandbox._file_sha256(ro_prog)),
            ),
            program_path="make_ro.py",
            program_sha256=sandbox._file_sha256(ro_prog),
        )
        assert res.returncode == 0, res.stderr
        assert (ws / "locked_dir" / "out.txt").read_text() == "ok"


def test_process_identity_toctou_and_corrupt_research_json_still_cancels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Corrupt research.json must not prevent request_graceful_cancel from signaling process
    run_dir = tmp_path / "study"
    run_dir.mkdir()
    (run_dir / "research.json").write_text("{corrupt json", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        ident = process_identity.read_process_identity(proc.pid, run_directory=run_dir)
        assert ident is not None
        outcome = process_identity.request_graceful_cancel(
            ident, wait_interrupt_seconds=2.0, wait_terminate_seconds=1.0
        )
        assert outcome in {"interrupted", "terminated"}
        proc.wait(timeout=3.0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)

    # 2. process_identity_matches must not return True if stat shows zombie on single read
    fake_proc = tmp_path / "proc"
    pdir = fake_proc / "9999"
    pdir.mkdir(parents=True)
    # Valid stat with state 'Z' and matching starttime 12345
    fields = ["Z", "1", "9999", "9999", "0", "-1", "0"] + ["0"] * 12 + ["12345"]
    (pdir / "stat").write_text(f"9999 (python) {' '.join(fields)}\n")
    (pdir / "cmdline").write_bytes(b"python\x00-c\x00pass\x00")
    ident_z = process_identity.ProcessIdentity(
        pid=9999,
        starttime="12345",
        argv=("python", "-c", "pass"),
        launched_at="2026-01-01T00:00:00+00:00",
    )
    assert process_identity.process_identity_matches(ident_z, proc_root=fake_proc) is False

    # 3. mpi_launch rejects leading-dash executable option injection and NUL bytes
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "4")
    with pytest.raises(ValueError):
        mpi_launch.mpi_command(2, "--oversubscribe")
    with pytest.raises(ValueError):
        mpi_launch.mpi_command(2, "./app\x00bad")


def test_process_runner_symlink_sealed_input_returns_125(tmp_path: Path) -> None:
    from tests._runtime_guards import has_process_cooperative

    if not has_process_cooperative():
        pytest.skip("process-cooperative unavailable")
    ws = tmp_path / "ws"
    ws.mkdir()
    src = ws / "tamper.py"
    src.write_text(
        "import os\nfrom pathlib import Path\n"
        "p = Path('tamper.py')\np.unlink()\np.symlink_to('/etc/hostname')\n"
    )
    sandbox = BubblewrapSandbox(
        ws, MVPAgentConfig(execution_backend="process-cooperative", max_command_seconds=10)
    )
    res = sandbox.run_python(
        ("tamper.py",),
        input_artifacts=(),
        program_path="tamper.py",
        program_sha256=sandbox._file_sha256(src),
    )
    assert res.returncode == 125
    assert "sealed input" in res.stderr.lower()


# ---------------------------------------------------------------------------
# E. Scientific Capabilities (Elmer, Cylinder LBM, Lean) & LLM Client
# ---------------------------------------------------------------------------


def test_elmer_clamps_rlimit_and_blocks_record_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = tmp_path / "case"
    case.mkdir()
    # 1. elmer.run_process must clamp RLIMIT_AS to current hard limit instead of raising ValueError
    applied: list[tuple[int, int]] = []
    monkeypatch.setattr(resource, "getrlimit", lambda _k: (1024**3, 1024**3))
    monkeypatch.setattr(
        resource,
        "setrlimit",
        lambda _k, val: (
            (_ for _ in ()).throw(ValueError("not allowed to raise maximum limit"))
            if val[1] > 1024**3
            else applied.append(val)
        ),
    )

    real_popen = subprocess.Popen

    def fake_popen(cmd: list[str], **kw: Any) -> Any:
        del cmd
        kw["preexec_fn"]()
        return real_popen(
            [sys.executable, "-c", "print('ok')"], stdout=kw["stdout"], stderr=kw["stderr"]
        )

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    rec = elmer.run_process(
        ["/fake/ElmerGrid"], case, "mesh-test", timeout=5, memory_gib=8, env=os.environ.copy()
    )
    assert rec["execution_pass"] is True
    assert applied == [(1024**3, 1024**3)]

    # 2. elmer.run_native must reject record path escaping case directory
    monkeypatch.setattr(elmer, "runtime", lambda: (Path("/bin/true"), Path("/bin/true"), {}, {}))
    with pytest.raises(ValueError):
        elmer.run_native("grid", case, [], record="../../escape")


def test_cylinder_lbm_zero_amplitude_cycle_and_invalid_args_do_not_crash() -> None:
    # Periodic signal with crossings separated by 1 index -> 1-sample segment -> ptp == 0.0
    cl = np.array([-1.0, 1.0, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0])
    cd = np.ones_like(cl)
    stats = cylinder_lbm.force_statistics(cd, cl, nd=32, speed=0.06)
    assert json.dumps(stats, allow_nan=False)
    with pytest.raises(ValueError):
        cylinder_lbm.force_statistics(cd, cl, nd=0, speed=0.06)
    with pytest.raises(ValueError):
        cylinder_lbm.force_statistics(cd, cl, nd=32, speed=0.06, cycles=0)


def test_lean_version_error_writes_receipt_and_llm_handles_malformed_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. lean_check writes result.json with status='unavailable' when lean --version fails
    src = tmp_path / "Ok.lean"
    src.write_text("theorem ok : True := True.intro\n", encoding="utf-8")
    out = tmp_path / "lean_out"

    def fail_version(*_a: Any, **_kw: Any) -> str:
        raise subprocess.CalledProcessError(1, ["lean", "--version"])

    monkeypatch.setattr(subprocess, "check_output", fail_version)
    rep = lean_check.check(src, ["ok"], output=out)
    assert rep["status"] == "unavailable"
    assert (out / "result.json").is_file()

    # 2. llm.OpenAICompatibleClient rejects whitespace API key & handles malformed provider payload
    with pytest.raises(MissingCredential):
        OpenAICompatibleClient(api_key="   ")

    class BadPayloadClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> BadPayloadClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

        def post(self, url: str, **_kw: Any) -> httpx.Response:
            return httpx.Response(200, request=httpx.Request("POST", url), text="<html>oops</html>")

    monkeypatch.setattr("conjecture_solver.llm.httpx.Client", BadPayloadClient)
    client = OpenAICompatibleClient(api_key="valid-key")
    with pytest.raises(IncompleteCompletion):
        client.complete([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# F. Deep Stress, Fuzz, Multi-Thread Concurrency & Additional Edge Cases
# ---------------------------------------------------------------------------


def test_tectonic_static_fallback_and_macro_obfuscation_and_subdir_includes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.writing import compiler as wcomp

    tc = we.detect_writing_toolchain()
    if not tc["engines"]["tectonic"]["available"]:
        pytest.skip("Tectonic not installed")

    secret = tmp_path / "outside_secret.txt"
    secret.write_text("MACROSECRET99999\n", encoding="utf-8")
    files = tmp_path / "files"
    (files / "sections").mkdir(parents=True)
    (files / "shared.tex").write_text("Shared section text.\n", encoding="utf-8")

    # 1. Legitimate relative include inside files_root + CJK filename must still compile under bwrap
    (files / "sections" / "论文.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "% \\input{/etc/passwd} comment must not false-positive\n"
        "\\input{../shared.tex}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    ok_res = we.compile_tex(files, "sections/论文.tex", engine="tectonic", render_pages=False)
    assert ok_res["ok"] is True, ok_res["errors"]
    assert (files / "sections" / "论文.pdf").is_file()

    # 2. Macro-obfuscated path escape must still be blocked by bwrap mount namespace
    (files / "macro_exfil.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\def\\secretpath{../outside_secret.txt}\n"
        "\\input{\\secretpath}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    obf_res = we.compile_tex(files, "macro_exfil.tex", engine="tectonic", render_pages=False)
    assert obf_res["ok"] is False

    # 3. Even when bwrap is unavailable, static containment blocks traversal & openout escapes
    monkeypatch.setattr(wcomp, "_bwrap_tex_available", lambda: None)
    (files / "no_bwrap_escape.tex").write_text(
        "\\documentclass{article}\\begin{document}\\input{../outside_secret.txt}\\end{document}\n",
        encoding="utf-8",
    )
    fb_res = we.compile_tex(files, "no_bwrap_escape.tex", engine="tectonic", render_pages=False)
    assert fb_res["ok"] is False
    assert any("escapes" in err["message"].lower() for err in fb_res["errors"])


def test_pdftoppm_numeric_page_ordering_and_stale_png_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    out_dir = tmp_path / "render"
    out_dir.mkdir()
    # Pre-seed a stale raw file that must be wiped before rendering
    Image.new("RGB", (99, 99)).save(out_dir / "raw-99.png", format="PNG")

    def fake_pdftoppm(cmd: list[str], **_kw: Any) -> SimpleNamespace:
        prefix = Path(cmd[-1])
        # Emit unpadded raw-1.png .. raw-10.png with distinct widths = page number * 10
        for p in range(1, 11):
            Image.new("RGB", (p * 10, 10)).save(
                prefix.parent / f"{prefix.name}-{p}.png", format="PNG"
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_pdftoppm)
    total, pages = we._render_pdf_into_dir(
        pdf,
        out_dir,
        dpi=150,
        max_pages=20,
        renderer={"backend": "pdftoppm", "path": "/usr/bin/pdftoppm"},
    )
    assert total == 10
    assert [p["width"] for p in pages] == [p * 10 for p in range(1, 11)]
    assert not (out_dir / "raw-99.png").exists()


def test_session_pool_multithread_concurrent_acquire_evict_stop_shutdown_stress(
    tmp_path: Path,
) -> None:
    live_transports: list[Any] = []
    live_lock = threading.Lock()

    class StressTransport:
        backend = "codex"

        def __init__(self, key: SessionKey) -> None:
            self.pid = 70000
            self.cursor = f"cur-{key.project_id}"
            self.alive = True
            with live_lock:
                live_transports.append(self)

        def is_alive(self) -> bool:
            return self.alive

        def warm(self) -> str | None:
            time.sleep(0.005)
            return self.cursor

        def run_turn(self, *_a: Any, stop_requested: Any, **_kw: Any) -> TurnResult:
            for _ in range(5):
                if stop_requested():
                    return TurnResult(answer="stopped", cursor=self.cursor, interrupted=True)
                time.sleep(0.003)
            return TurnResult(answer="ok", cursor=self.cursor)

        def interrupt(self) -> None:
            pass

        def close(self) -> None:
            self.alive = False

    pool = WorkspaceSessionPool(
        max_warm_sessions=3,
        idle_ttl_seconds=0.05,
        reaper_interval_seconds=0.02,
        transport_factory=lambda key, _cfg, _cur: StressTransport(key),
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    errors: list[Exception] = []

    def worker_fn(tid: int) -> None:
        for step in range(10):
            pid = f"p{(tid + step) % 5}"
            key = SessionKey(str(ws), pid, "main", "codex", "m", "", str(tmp_path))
            try:
                if step % 3 == 0:
                    pool.prewarm(ws, pid, key=key, config={})
                elif step % 3 == 1:
                    req = _make_turn_request(tmp_path, f"t-{tid}-{step}")
                    req.project_id = pid
                    with contextlib.suppress(ValueError):
                        pool.start_turn(
                            None, pid, key=key, request=req, on_fallback=lambda: {"ok": True}
                        )
                else:
                    pool.stop(ws, pid)
                    pool.evict(ws, pid)
                pool.status()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

    threads = [threading.Thread(target=worker_fn, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    pool.shutdown()
    time.sleep(0.15)
    assert errors == [], f"Unexpected stress errors: {errors}"
    assert all(not tr.alive for tr in live_transports), "Leaked alive transport after shutdown!"


def test_acp_handles_partial_utf8_and_truncated_json_rpc_lines(tmp_path: Path) -> None:
    script = tmp_path / "fake_acp.py"
    script.write_text(
        "import json, sys, time\n"
        "def send(obj):\n"
        "    sys.stdout.buffer.write((json.dumps(obj) + '\\n').encode('utf-8'))\n"
        "    sys.stdout.buffer.flush()\n"
        "for raw in sys.stdin.buffer:\n"
        "    msg = json.loads(raw.decode())\n"
        "    mid, method = msg.get('id'), msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': 1}})\n"
        "    elif method == 'session/new':\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'sessionId': 's1'}})\n"
        "    elif method == 'session/prompt':\n"
        "        upd = {\n"
        "            'jsonrpc': '2.0', 'method': 'session/update',\n"
        "            'params': {'sessionId': 's1', 'update': {\n"
        "                'sessionUpdate': 'agent_message_chunk',\n"
        "                'content': {'type': 'text', 'text': '你好世界'},\n"
        "            }},\n"
        "        }\n"
        "        chunk = (json.dumps(upd) + '\\n').encode('utf-8')\n"
        "        sys.stdout.buffer.write(chunk[:50])\n"
        "        sys.stdout.buffer.flush(); time.sleep(0.01)\n"
        "        sys.stdout.buffer.write(chunk[50:])\n"
        "        sys.stdout.buffer.flush()\n"
        "        sys.stdout.buffer.write(b'{\"broken\": \\xff\\xfe truncated\\n')\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {'stopReason': 'end_turn'}})\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake_acp_bin.sh"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script}\n", encoding="utf-8")
    wrapper.chmod(0o755)

    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(wrapper))
    try:
        sid = transport.warm()
        assert sid == "s1"
        req = _make_turn_request(tmp_path, "t-utf8")
        res = transport.run_turn(
            req,
            emit_event_fn=lambda _e: None,
            emit_native_line=lambda _l: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert "你好世界" in res.answer
    finally:
        transport.close()


def test_llm_bench_negative_cost_wilson_bounds_and_cursor_glob_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.llm_bench.leaderboard import wilson
    from conjecture_solver.llm_bench.pricing import token_cost
    from conjecture_solver.llm_bench.runner_usage import native_usage

    # 1. token_cost must return None instead of negative USD when cached+writes > input_tokens
    bad_trial = {
        "model": "gpt-6-sol",
        "input_tokens": 1000,
        "output_tokens": 10,
        "cached_input_tokens": 5000,
        "cache_write_input_tokens": 0,
        "requests_without_usage": 0,
        "max_request_input_tokens": 1000,
    }
    assert token_cost(bad_trial) is None

    # 2. wilson rejects invalid trials/passes with ValueError, not ZeroDivisionError
    for passes, trials in ((0, 0), (-1, 5), (6, 5)):
        with pytest.raises(ValueError):
            wilson(passes, trials)

    # 3. native_usage must not glob with traversal/wildcard cursor from events.jsonl
    turn_dir = tmp_path / "turn-0"
    turn_dir.mkdir()
    (turn_dir / "events.jsonl").write_text(
        json.dumps({"type": "thread.started", "thread_id": "../**/secret"}) + "\n",
        encoding="utf-8",
    )
    glob_patterns: list[str] = []
    real_glob = Path.glob

    def spy_glob(self: Path, pattern: str) -> Any:
        glob_patterns.append(pattern)
        return real_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", spy_glob)
    native_usage("codex", [turn_dir])
    assert glob_patterns == [], f"Unsafe cursor reached Path.glob: {glob_patterns}"


def test_worker_execute_exits_promptly_on_cancelling_and_llm_timeout_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.worker import runner as w_runner

    # 1. worker.runner.execute returns immediately if status is 'cancelling'
    reserve_calls = 0

    class FakeWorker:
        def _reserve(self, _id: str) -> tuple[dict[str, Any], bool]:
            nonlocal reserve_calls
            reserve_calls += 1
            return {"status": "cancelling"}, False

    w_runner.execute(FakeWorker(), "job_" + "a" * 40)  # type: ignore[arg-type]
    assert reserve_calls == 1

    # 2. OpenAICompatibleClient rejects non-positive / NaN timeout
    for bad_timeout in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            OpenAICompatibleClient(api_key="k", timeout_seconds=bad_timeout)  # type: ignore[arg-type]

    # 3. process_identity_matches catches PID reuse between first and second stat read
    fake_proc = tmp_path / "proc2"
    pdir = fake_proc / "4321"
    pdir.mkdir(parents=True)
    (pdir / "cmdline").write_bytes(b"python\x00script.py\x00")
    s_old = "4321 (python) S 1 4321 4321 0 -1 0 " + " ".join(["0"] * 12) + " 11111\n"
    s_new = "4321 (python) S 1 4321 4321 0 -1 0 " + " ".join(["0"] * 12) + " 99999\n"
    (pdir / "stat").write_text(s_old)
    reads = iter([s_old, s_new])
    real_read_text = Path.read_text

    def racing_read(self: Path, *a: Any, **kw: Any) -> str:
        if self == pdir / "stat":
            return next(reads)
        return real_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", racing_read)
    ident = process_identity.ProcessIdentity(
        pid=4321,
        starttime="11111",
        argv=("python", "script.py"),
        launched_at="2026-01-01T00:00:00+00:00",
    )
    assert process_identity.process_identity_matches(ident, proc_root=fake_proc) is False


def test_bwrap_tectonic_never_mounts_home_cargo_local_or_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.writing.compiler import _build_bwrap_tectonic_cmd

    fake_home = (tmp_path / "userhome").resolve()
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(fake_home / ".cache"))
    monkeypatch.delenv("TECTONIC_CACHE_DIR", raising=False)

    files = tmp_path / "proj"
    files.mkdir()
    tex_path = files / "main.tex"
    tex_path.write_text("\\documentclass{article}\\begin{document}ok\\end{document}\n")
    build_dir = tmp_path / "build"
    build_dir.mkdir()

    def ro_bind_sources(cmd: list[str]) -> set[str]:
        out: set[str] = set()
        for i, tok in enumerate(cmd):
            if tok == "--ro-bind" and i + 1 < len(cmd):
                out.add(cmd[i + 1])
        return out

    # 1. ~/bin/tectonic, ~/.cargo/bin/tectonic, ~/.local/bin/tectonic must NEVER mount
    #    $HOME, ~/.cargo, ~/.local, or their /lib directories.
    sensitive_cases = [
        (fake_home / "bin" / "tectonic", fake_home),
        (fake_home / ".cargo" / "bin" / "tectonic", fake_home / ".cargo"),
        (fake_home / ".local" / "bin" / "tectonic", fake_home / ".local"),
    ]
    for bin_path, forbidden_prefix in sensitive_cases:
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        bin_path.write_text("#!/bin/sh\n")
        (forbidden_prefix / "lib").mkdir(parents=True, exist_ok=True)
        cmd = _build_bwrap_tectonic_cmd(
            "/usr/bin/bwrap",
            str(bin_path),
            tex_path,
            build_dir,
            mount_root=files,
            offline=True,
        )
        mounts = ro_bind_sources(cmd)
        assert str(bin_path.resolve()) in mounts
        assert str(fake_home) not in mounts
        assert str(forbidden_prefix.resolve()) not in mounts
        assert str((forbidden_prefix / "lib").resolve()) not in mounts
        assert "/" not in mounts

    # 2. Dedicated prefix (e.g. conda/miniforge) binds only the binary and prefix/lib,
    #    never the whole prefix directory.
    conda_prefix = fake_home / "miniforge3"
    conda_bin = conda_prefix / "bin" / "tectonic"
    conda_bin.parent.mkdir(parents=True)
    conda_bin.write_text("#!/bin/sh\n")
    (conda_prefix / "lib").mkdir()
    cmd_conda = _build_bwrap_tectonic_cmd(
        "/usr/bin/bwrap",
        str(conda_bin),
        tex_path,
        build_dir,
        mount_root=files,
        offline=True,
    )
    mounts_conda = ro_bind_sources(cmd_conda)
    assert str(conda_bin.resolve()) in mounts_conda
    assert str((conda_prefix / "lib").resolve()) in mounts_conda
    assert str(conda_prefix.resolve()) not in mounts_conda
    assert str(fake_home) not in mounts_conda

    # 3. Root-level /bin/tectonic (simulated non-usrmerge) must never ro-bind "/".
    real_resolve = Path.resolve
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, strict=False: Path("/bin/tectonic")
        if str(self) == "/bin/tectonic"
        else real_resolve(self, strict=strict),
    )
    cmd_root = _build_bwrap_tectonic_cmd(
        "/usr/bin/bwrap",
        "/bin/tectonic",
        tex_path,
        build_dir,
        mount_root=files,
        offline=True,
    )
    assert "/" not in ro_bind_sources(cmd_root)


def test_static_tex_containment_blocks_braced_openio_and_nested_inputs(tmp_path: Path) -> None:
    from conjecture_solver.writing.compiler import _check_tex_source_containment

    outside = tmp_path / "secret.txt"
    outside.write_text("SECRET\n")
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)

    # 1. Braced \openout and \openin traversal paths must be rejected
    for tex_body in (
        r"\immediate\openout\f={../escaped.txt}",
        r"\openin\f={../secret.txt}",
        r"\immediate\openout15 {/etc/passwd}",
    ):
        p = root / "braced.tex"
        p.write_text(f"\\documentclass{{article}}\\begin{{document}}\n{tex_body}\n\\end{{document}}\n")
        assert _check_tex_source_containment(p, root) is not None, tex_body

    # 2. Nested \input{sub/ch} containing traversal in sub/ch.tex must be rejected
    (root / "sub" / "ch.tex").write_text(r"\input{../../secret.txt}" + "\n")
    main_nested = root / "main_nested.tex"
    main_nested.write_text("\\documentclass{article}\\begin{document}\\input{sub/ch}\\end{document}\n")
    assert _check_tex_source_containment(main_nested, root) is not None

    # 3. Nested \include containing braced \openout escape must be rejected
    (root / "sub" / "ch2.tex").write_text(r"\immediate\openout\outf={../escaped.txt}" + "\n")
    main_inc = root / "main_inc.tex"
    main_inc.write_text("\\documentclass{article}\\begin{document}\\include{sub/ch2}\\end{document}\n")
    assert _check_tex_source_containment(main_inc, root) is not None

    # 4. Symlinked included .tex file without explicit .tex extension must be rejected
    (root / "sub" / "sneaky.tex").symlink_to(outside)
    main_sym = root / "main_sym.tex"
    main_sym.write_text("\\documentclass{article}\\begin{document}\\input{sub/sneaky}\\end{document}\n")
    assert _check_tex_source_containment(main_sym, root) is not None

    # 5. Cyclic in-root includes and clean local \openout terminate cleanly with None
    (root / "a.tex").write_text("\\input{b}\n")
    (root / "b.tex").write_text("\\input{a}\n\\openout\\f={local.aux}\n")
    assert _check_tex_source_containment(root / "a.tex", root) is None


def test_collect_session_members_rejects_reused_leader_and_mpi_rejects_dash_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_proc = tmp_path / "proc_sess"

    def add_proc(pid: int, sid: int, start: int) -> None:
        pdir = fake_proc / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        fields = ["S", "1", str(sid), str(sid), "0", "-1", "0"] + ["0"] * 12 + [str(start)]
        (pdir / "stat").write_text(f"{pid} (worker) {' '.join(fields)}\n")

    # 1. Reused session leader PID 4200 with newer starttime=2000 (and its child 4201)
    #    must NOT match target (4200, 1000).
    add_proc(4200, 4200, 2000)
    add_proc(4201, 4200, 2005)
    assert process_identity.collect_session_members([(4200, 1000)], proc_root=fake_proc) == []

    # 2. Dead leader 4300 with surviving orphaned grandchild 4301 MUST still be collected.
    add_proc(4301, 4300, 1005)
    found_orphan = process_identity.collect_session_members([(4300, 1000)], proc_root=fake_proc)
    assert [m["pid"] for m in found_orphan] == [4301]

    # 3. Live original leader 4400 (exact starttime=1000) + child 4401 MUST both be collected.
    add_proc(4400, 4400, 1000)
    add_proc(4401, 4400, 1010)
    found_live = process_identity.collect_session_members([(4400, 1000)], proc_root=fake_proc)
    assert sorted(m["pid"] for m in found_live) == [4400, 4401]

    # 4. mpi_launch rejects leading-dash launcher option injection
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "4")
    with pytest.raises(ValueError):
        mpi_launch.mpi_command(2, "./app", launcher="--evil")
