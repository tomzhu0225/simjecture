"""Set up Linux service accounts and unit configuration for the hosted public executor."""

from __future__ import annotations

import argparse
import json
import os
import pwd
import subprocess
from pathlib import Path


def _env_path(*names: str, default: Path | None = None) -> Path | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--service-user",
        default=os.environ.get("SIMJECTURE_PUBLIC_USER", "simjecture-public"),
        help="Gateway service account name (env: SIMJECTURE_PUBLIC_USER).",
    )
    parser.add_argument(
        "--public-root",
        type=Path,
        default=_env_path("SIMJECTURE_PUBLIC_ROOT", default=Path("/opt/simjecture-public")),
        help="Hosted public runtime root (env: SIMJECTURE_PUBLIC_ROOT).",
    )
    parser.add_argument(
        "--tools-root",
        type=Path,
        default=_env_path("SIMJECTURE_TOOLS_ROOT"),
        help="Deployed tools directory (default: <public-root>/tools).",
    )
    parser.add_argument(
        "--work-root",
        type=Path,
        default=_env_path("SIMJECTURE_WORK_ROOT", default=Path("/var/lib/simjecture-labs")),
        help="Isolated executor work root (env: SIMJECTURE_WORK_ROOT).",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=_env_path("SIMJECTURE_LOG_DIR", default=Path("/var/log/simjecture-public")),
        help="Executor log directory (env: SIMJECTURE_LOG_DIR).",
    )
    parser.add_argument(
        "--socket",
        default=os.environ.get("SIMJECTURE_EXECUTOR_SOCKET", "/run/simjecture-executor/lab.sock"),
        help="Unix socket path for the lab broker (env: SIMJECTURE_EXECUTOR_SOCKET).",
    )
    parser.add_argument(
        "--flash-root",
        type=Path,
        default=_env_path("SIMJECTURE_FLASH_ROOT", "FLASH_ROOT"),
        help="Optional read-only FLASH checkout mount (env: SIMJECTURE_FLASH_ROOT or FLASH_ROOT).",
    )
    parser.add_argument(
        "--warpx-root",
        type=Path,
        default=_env_path("SIMJECTURE_WARPX_ROOT", "WARPX_ROOT"),
        help="Optional read-only WarpX checkout mount (env: SIMJECTURE_WARPX_ROOT or WARPX_ROOT).",
    )
    parser.add_argument(
        "--extra-read-only",
        action="append",
        default=[],
        help="Additional read-only path to expose inside the executor sandbox (repeatable).",
    )
    parser.add_argument(
        "--library-path",
        default=os.environ.get("SIMJECTURE_LIBRARY_PATH", "/usr/local/cuda/lib64"),
        help="LD_LIBRARY_PATH entry passed to executor jobs (env: SIMJECTURE_LIBRARY_PATH).",
    )
    parser.add_argument(
        "--supervisor-conf",
        type=Path,
        default=_env_path(
            "SIMJECTURE_SUPERVISOR_CONF",
            default=Path("/etc/supervisor/conf.d/simjecture-executor.conf"),
        ),
        help="Supervisord unit configuration output path.",
    )
    return parser


def build_executor_config(
    args: argparse.Namespace,
    *,
    gateway_uid: int,
    gateway_gid: int,
    uids: list[int],
) -> dict[str, object]:
    public_root = args.public_root
    tools_root = args.tools_root or (public_root / "tools")
    read_only = [
        "/usr",
        "/bin",
        "/lib",
        "/lib64",
        "/etc",
        "/proc",
        "/sys",
        str(tools_root),
        str(public_root / "venv"),
        str(public_root / "python"),
        str(public_root / "tool-sources"),
    ]
    for optional in (args.flash_root, args.warpx_root):
        if optional is not None:
            read_only.append(str(optional))
    read_only.extend(str(Path(item)) for item in args.extra_read_only if str(item).strip())
    return {
        "socket": args.socket,
        "gateway_uid": gateway_uid,
        "gateway_gid": gateway_gid,
        "uids": uids,
        "work_root": str(args.work_root),
        "cpus": 4,
        "memory_bytes": 4 * 1024**3,
        "gpu_ids": ["0", "1"],
        "path": (
            f"{tools_root / 'bin'}:{public_root / 'venv/bin'}:/usr/local/bin:/usr/bin:/bin"
        ),
        "library_path": args.library_path,
        "read_only": read_only,
    }


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    public_root = args.public_root
    tools_root = args.tools_root or (public_root / "tools")
    user = pwd.getpwnam(args.service_user)
    uids = [73000, 73001]
    for index, uid in enumerate(uids):
        name = "simjecture-lab-" + str(index)
        try:
            existing = pwd.getpwnam(name)
            if existing.pw_uid != uid:
                raise ValueError("Executor user identity changed")
        except KeyError:
            subprocess.run(["groupadd", "-g", str(uid), name], check=True)
            subprocess.run(
                [
                    "useradd",
                    "-M",
                    "-u",
                    str(uid),
                    "-g",
                    str(uid),
                    "-d",
                    "/nonexistent",
                    "-s",
                    "/usr/sbin/nologin",
                    name,
                ],
                check=True,
            )
    config = build_executor_config(
        args,
        gateway_uid=user.pw_uid,
        gateway_gid=user.pw_gid,
        uids=uids,
    )
    path = public_root / "executor.json"
    path.write_text(json.dumps(config, indent=2) + "\n")
    path.chmod(0o600)
    aliases = tools_root / "bin"
    aliases.mkdir(exist_ok=True)
    for name, binary in {
        "flash-1d": "flash-1d",
        "flash-2d": "flash-2d",
        "flash-rz": "flash-rz",
        "warpx-1d": "warpx-1d-cuda",
        "warpx-2d": "warpx-2d-cuda",
        "warpx-rz": "warpx-rz-cuda",
        "warpx-3d": "warpx-3d-cuda",
    }.items():
        link = aliases / name
        if not link.exists():
            link.symlink_to(aliases.parent / binary)
    conf = args.supervisor_conf
    command_line = (
        f"{public_root / 'venv/bin/python'} -I -m conjecture_solver.public.lab_broker "
        f"--config {path}"
    )
    conf.write_text(
        f"""[program:simjecture-executor]
command={command_line}
user=root
directory={public_root}
autostart=true
autorestart=true
startsecs=3
stopasgroup=true
killasgroup=true
stdout_logfile={args.log_dir / "executor.log"}
stderr_logfile={args.log_dir / "executor-error.log"}
stdout_logfile_maxbytes=10MB
stderr_logfile_maxbytes=10MB
"""
    )
    subprocess.run(["supervisorctl", "reread"], check=True)
    subprocess.run(["supervisorctl", "update"], check=True)
    print(
        "Dedicated executor configured; general tools await qualification "
        "and private gateway transport"
    )


if __name__ == "__main__":
    main()
