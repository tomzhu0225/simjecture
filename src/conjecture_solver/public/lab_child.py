"""Single-threaded, operator-owned privilege-drop entry point for the broker."""

import json
import math
import os
import resource
import sys
from pathlib import Path

from .confinement import confine


def select_cpu_affinity(available, cpus, slot_index=0):
    ordered = sorted(available)
    if not ordered:
        return []
    requested = max(1, int(cpus))
    count = min(requested, len(ordered))
    start = (max(0, int(slot_index)) * requested) % len(ordered)
    return [ordered[(start + offset) % len(ordered)] for offset in range(count)]


def main():
    policy = Path(sys.argv[1])
    config = json.loads(policy.read_text())
    policy.unlink()
    uid = config["uid"]
    if os.getuid() != 0 or not isinstance(uid, int) or uid < 60000:
        raise ValueError("The executor requires a dedicated unprivileged UID")
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)
    os.umask(0o077)
    cpus = max(1, int(config.get("cpus", 1)))
    slot_index = max(0, int(config.get("slot_index", 0)))
    os.sched_setaffinity(0, select_cpu_affinity(os.sched_getaffinity(0), cpus, slot_index))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 * 1024**2, 128 * 1024**2))
    seconds = math.ceil(config["timeout"] * cpus + 10)
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    read_write = config.get("read_write") or ()
    if read_write:
        confine(config["work"], config["read_only"], config["devices"], read_write)
    else:
        confine(config["work"], config["read_only"], config["devices"])
    os.execve("/bin/bash", ["bash", "--noprofile", "--norc"], config["environment"])


if __name__ == "__main__":
    main()
