"""Autonomous multi-agent swarm orchestration inside research studies.

Swarm workers run in isolated ``swarms/<swarm_id>/workers/<member_id>/workspace/``
directories with frozen ``0o444`` inputs, restricted ``swarm_lab.py`` access
(``stage="exploration"``, depth=0), shared locked ``board.jsonl``, live mid-turn
steering, SHA-256 deliverables, and explicit Leader-side imports.
"""

from __future__ import annotations

import subprocess
import time

from .research_helper_runtime import owned_alive, stop_native
from .research_swarm_common import (
    MAX_STEERING_ROUNDS,
    RESERVED_IMPORT_PATHS,
    RESERVED_IMPORT_TOP_LEVEL,
    RESERVED_WORKER_OUTPUTS,
    SWARM_WORKER_ACTIVE,
    _effective_swarm_limits,
    _read_json_safe,
)
from .research_swarm_control import SwarmControlMixin
from .research_swarm_projection import active_swarm_usage_overlay, read_swarm_status
from .research_swarm_scheduler import SwarmSchedulerMixin
from .research_swarm_staging import _build_worker_prompt
from .research_swarm_worker import execute_swarm_worker, finish_swarm_worker, main


class SwarmService(SwarmControlMixin, SwarmSchedulerMixin):
    """Mixin on ResearchService for autonomous multi-agent swarm orchestration."""


__all__ = [
    "MAX_STEERING_ROUNDS",
    "RESERVED_IMPORT_PATHS",
    "RESERVED_IMPORT_TOP_LEVEL",
    "RESERVED_WORKER_OUTPUTS",
    "SWARM_WORKER_ACTIVE",
    "SwarmService",
    "_build_worker_prompt",
    "_effective_swarm_limits",
    "_read_json_safe",
    "active_swarm_usage_overlay",
    "execute_swarm_worker",
    "finish_swarm_worker",
    "main",
    "owned_alive",
    "read_swarm_status",
    "stop_native",
    "subprocess",
    "time",
]

if __name__ == "__main__":
    main()
