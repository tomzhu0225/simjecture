"""Private Unix-socket model server with idle and absolute shutdown bounds."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import time
from pathlib import Path

from .events import put


def _reject_nonfinite(constant):
    raise ValueError(f"Non-finite JSON constant: {constant}")


def request(path, packet, *, timeout=30):
    started = time.perf_counter()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(path))
        client.sendall(json.dumps(packet, allow_nan=False).encode() + b"\n")
        with client.makefile("rb") as stream:
            raw = stream.readline(1048577)
        if not raw or not raw.endswith(b"\n") or len(raw) > 1048576:
            raise ValueError("Missing or oversized monitor response")
        result = json.loads(raw, parse_constant=_reject_nonfinite)
    if not isinstance(result, dict):
        raise ValueError("Monitor response must be a JSON object")
    if result.get("error"):
        raise RuntimeError(result["error"])
    result["transport_seconds"] = time.perf_counter() - started
    result["client_received_at"] = time.time()
    return result


def main():
    from .model import MonitorModel

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--adapter")
    parser.add_argument("--kernel-profile", choices=["fla-prefill"])
    parser.add_argument("--wall-seconds", type=float, default=21600)
    parser.add_argument("--idle-seconds", type=float, default=1800)
    args = parser.parse_args()
    if args.socket.exists() or args.socket.is_symlink():
        raise ValueError("Socket already exists; do not replace another serving process")
    start = last = time.monotonic()
    status = dict(stage="loading", started_at=time.time(), pid=os.getpid())
    put(args.status, status)
    model = MonitorModel(args.checkpoint, adapter=args.adapter, kernel_profile=args.kernel_profile)
    status.update(
        stage="ready",
        load_seconds=time.monotonic() - start,
        calls=0,
        model_identity=model.identity,
    )
    put(args.status, status)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    args.socket.parent.mkdir(parents=True, exist_ok=True)
    bound = False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            if args.socket.exists() or args.socket.is_symlink():
                raise ValueError("Socket already exists; do not replace another serving process")
            server.bind(str(args.socket))
            bound = True
            args.socket.chmod(0o600)
            server.listen(8)
            server.settimeout(1)
            while (
                not stopped
                and time.monotonic() - start < args.wall_seconds
                and time.monotonic() - last < args.idle_seconds
            ):
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(5)
                    try:
                        with connection.makefile("rb") as stream:
                            line = stream.readline(1048577)
                        if not line or not line.endswith(b"\n") or len(line) > 1048576:
                            raise ValueError("Request missing terminator or too large")
                        packet = json.loads(line, parse_constant=_reject_nonfinite)
                        last = time.monotonic()
                        result = model.predict(packet)
                        encoded_reply = json.dumps(result, allow_nan=False).encode() + b"\n"
                        status.update(
                            calls=status["calls"] + 1, last_call_at=time.time(), last_result=result
                        )
                        put(args.status, status)
                    except Exception as error:
                        encoded_reply = (
                            json.dumps(
                                dict(error=f"{type(error).__name__}: {error}"),
                                allow_nan=False,
                            ).encode()
                            + b"\n"
                        )
                    with contextlib.suppress(OSError):
                        connection.sendall(encoded_reply)
    finally:
        if bound:
            args.socket.unlink(missing_ok=True)
        status.update(stage="stopped", ended_at=time.time())
        put(args.status, status)


if __name__ == "__main__":
    main()
