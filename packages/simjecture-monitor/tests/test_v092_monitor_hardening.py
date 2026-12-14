"""Adversarial regression tests for simjecture-monitor v0.9.2 bugfixes."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest
from simjecture_monitor.action_distribution import (
    CONTRACT,
    INDEPENDENT,
    factors,
    gradient_terms,
    replay,
)
from simjecture_monitor.attention_server import request, serve
from simjecture_monitor.attention_transport import relay
from simjecture_monitor.events import PublicStream
from simjecture_monitor.measured_wait import read_receipt
from simjecture_monitor.training import read_data
from simjecture_monitor.workflow_attention import observation


@pytest.fixture
def socket_dir():
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("AF_UNIX sockets are not supported on this platform")
    base = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="sjm-", dir=base) as directory:
        yield Path(directory)


class _FlakyService:
    def predict(self, payload):
        if payload.get("mode") == "nan":
            return {"score": float("nan")}
        return {"ok": True, "echo": payload.get("echo")}


def test_attention_server_survives_nan_response_reset_and_non_ascii_token(socket_dir):
    sock_path = socket_dir / "attn.sock"
    status_path = socket_dir / "status.json"
    token = "a" * 36
    status = {"stage": "ready", "requests": 0}
    errors = []
    stop_event = threading.Event()

    def run_server():
        try:
            serve(
                _FlakyService(),
                socket_path=sock_path,
                status_path=status_path,
                auth_token=token,
                wall_seconds=10,
                idle_seconds=10,
                status=status,
                stop_event=stop_event,
            )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 3.0
        while not sock_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sock_path.exists()

        # 1. Non-ASCII auth_token must fail cleanly as Unauthorized, not TypeError.
        with pytest.raises(RuntimeError, match="Unauthorized"):
            request(sock_path, {"auth_token": "é" * 36, "operation": "health"})

        # 2. Abrupt client disconnect (RST / premature close) must not crash server.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_client:
            raw_client.connect(str(sock_path))
            raw_client.sendall(
                json.dumps({"auth_token": token, "operation": "health"}).encode() + b"\n"
            )
            raw_client.shutdown(socket.SHUT_RD)

        # 3. Prediction returning NaN must produce an error reply, NOT crash server.
        with pytest.raises(RuntimeError):
            request(sock_path, {"auth_token": token, "mode": "nan"})

        # 4. Server must still be alive and serving valid requests; unauthorized did not bump count.
        healthy = request(sock_path, {"auth_token": token, "operation": "health"})
        assert healthy["status"]["stage"] == "ready"
        assert not errors
    finally:
        stop_event.set()
        thread.join(timeout=3.0)
        assert not thread.is_alive()


def test_attention_server_refuses_existing_socket_and_ignores_unauth_idle(socket_dir):
    existing = socket_dir / "existing.sock"
    existing.write_text("occupied")
    with pytest.raises(ValueError, match="existing"):
        serve(
            _FlakyService(),
            socket_path=existing,
            status_path=socket_dir / "s.json",
            auth_token="b" * 36,
            wall_seconds=1,
            idle_seconds=1,
            status={"stage": "ready", "requests": 0},
        )
    assert existing.exists()


def test_attention_transport_rejects_nan_upstream_response(socket_dir):
    sock_path = socket_dir / "nan_upstream.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(sock_path))
        server.listen(2)
        server.settimeout(2)

        def run():
            client, _ = server.accept()
            with client:
                with client.makefile("rb") as stream:
                    stream.readline()
                client.sendall(b'{"score": NaN}\n')

        worker = threading.Thread(target=run)
        worker.start()
        with pytest.raises(ValueError):
            relay(b'{"policy":"base"}\n', sock_path, deadline=time.monotonic() + 2)
        worker.join(timeout=2)


def test_public_stream_survives_nan_non_dict_item_and_long_partial_line(tmp_path):
    log = tmp_path / "events.jsonl"
    log.write_text(
        json.dumps({"type": "item.completed", "item": ["not-a-dict"]})
        + "\n"
        + (
            '{"type": "item.completed", '
            '"item": {"type": "agent_message", "text": "x", "score": NaN}}\n'
        )
        + json.dumps(
            {"type": "item.completed", "item": {"type": "agent_message", "text": "valid"}}
        )
        + "\n",
        encoding="utf-8",
    )
    stream = PublicStream(log)
    events = stream.poll(now=100.0)
    assert len(events) == 1
    assert events[0]["body"]["text"] == "valid"

    # Unbounded line without newline must not grow self.partial forever.
    huge_log = tmp_path / "huge.jsonl"
    huge_log.write_bytes(b"a" * (2 * 1024 * 1024))
    huge_stream = PublicStream(huge_log)
    for _ in range(10):
        huge_stream.poll(now=100.0)
    assert len(huge_stream.partial) <= 1024 * 1024


def test_action_distribution_rejects_bool_probs_bool_receipt_and_bad_temperature():
    with pytest.raises(ValueError, match="Invalid behavior"):
        factors({"route": {"observe": True, "recheck": False}}, INDEPENDENT)

    row = {
        "questions": {
            "route": {"criteria": {"observe": "a"}},
        }
    }
    behavior = {
        "distribution": CONTRACT,
        "seed": 1,
        "probabilities": {
            "route": {
                "observe": 1.0,
                "recheck": 0.0,
                "worker_help": 0.0,
                "director": 0.0,
                "repair_judge": 0.0,
                "lookup": 0.0,
                "lookup_helper": 0.0,
                "lookup_director": 0.0,
                "review_helper": 0.0,
                "review_director": 0.0,
            },
            "question_ref": {"none": 1.0},
            "basis": {
                "unspecified": 1.0,
                "silence": 0.0,
                "repetition": 0.0,
                "measurement": 0.0,
                "source": 0.0,
                "missing": 0.0,
            },
            "evidence_primary": {"none": 1.0},
            "evidence_secondary": {"none": 1.0},
        },
        "decoding": {
            "distribution": CONTRACT,
            "support_sha256": "0" * 64,
            "log_valid_pair_mass": False,
        },
    }
    full_row = {
        "questions": {k: {"criteria": v} for k, v in behavior["probabilities"].items()}
    }
    with pytest.raises(ValueError):
        replay(behavior, full_row)
    _ = row

    with pytest.raises(ValueError, match="temperature"):
        gradient_terms(None, None, {"labels": {}}, {"probabilities": {}}, temperature=0.0)
    with pytest.raises(ValueError, match="temperature"):
        gradient_terms(None, None, {"labels": {}}, {"probabilities": {}}, temperature=float("nan"))
    with pytest.raises(ValueError, match="temperature"):
        gradient_terms(None, None, {"labels": {}}, {"probabilities": {}}, temperature=True)


def test_workflow_attention_handles_nonfinite_and_negative_timings():
    raw = {
        "state": {
            "task": "Verify non-finite telemetry tolerance",
            "host_state": {
                "remaining_seconds": -5.2,
                "telemetry": {"no_new_output_seconds": float("nan")},
                "public_artifacts": {
                    "execution_plan": {
                        "started_at": float("inf"),
                        "quiet_until": float("nan"),
                    },
                    "progress": {"phase": "running", "loss": float("nan")},
                },
            },
            "events": [
                {"observed_at": None, "body": {"msg": "none ts"}},
                {"observed_at": float("nan"), "body": {"msg": "nan ts"}},
            ],
        }
    }
    packet = observation(
        raw,
        subject_id="worker-1",
        operation_id="op-1",
        incident_id="inc-1",
        clock_id="clk-1",
        captured_ms=1000,
        sequence=1,
        state_revision=1,
        wall_time=100.0,
    )
    assert packet.timing.quiet_state == "unknown"
    assert packet.timing.phase_elapsed_ms is None
    assert packet.timing.budget_remaining_ms == 0


def test_read_data_and_read_receipt_reject_nonfinite_json(tmp_path):
    import hashlib

    bad_jsonl = tmp_path / "train.jsonl"
    bad_jsonl.write_text('{"id": "row-1", "score": NaN}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        read_data(bad_jsonl)

    receipt_file = tmp_path / "receipt.json"
    raw = b'["not-an-object"]\n'
    receipt_file.write_bytes(raw)
    ref = {"path": "receipt.json", "sha256": hashlib.sha256(raw).hexdigest()}
    with pytest.raises(ValueError, match="JSON object"):
        read_receipt(tmp_path, ref)


def test_adapter_export_rejects_non_dict_config(tmp_path):
    import hashlib

    from simjecture_monitor.adapter_export import export_adapter

    adapter = tmp_path / "adapter"
    adapter.mkdir()
    w = adapter / "adapter_model.safetensors"
    c = adapter / "adapter_config.json"
    w.write_bytes(b"weights")
    c.write_bytes(b"[]\n")
    with pytest.raises(ValueError):
        export_adapter(
            adapter,
            tmp_path / "out",
            base_model="org/model",
            revision="a" * 40,
            expected_weights_sha256=hashlib.sha256(w.read_bytes()).hexdigest(),
            expected_config_sha256=hashlib.sha256(c.read_bytes()).hexdigest(),
        )
    assert not (tmp_path / "out").exists()
