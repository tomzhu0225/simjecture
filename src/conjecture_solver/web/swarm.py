"""Coordinated multi-agent swarm orchestration with DAG stages and shared message board.

Swarm workers run in isolated ``simulations/<id>/workspace/`` folders with frozen inputs,
validated ``HELPER_RESULT.json`` handoffs, SHA-256 deliverables, live mid-turn steering,
and an append-only shared board (``board.jsonl``). All swarm outputs remain tagged as
``exploration`` until explicitly reviewed through Simjecture's evidence gates.
"""

from __future__ import annotations

import subprocess as subprocess
import time as time

from ..process_identity import (
    ProcessIdentity as ProcessIdentity,
)
from ..process_identity import (
    process_identity_matches as process_identity_matches,
)
from ..process_identity import (
    read_process_identity as read_process_identity,
)
from ..research_storage import put as put
from ..swarm_core import (
    DEFAULT_MAX_CONCURRENT as DEFAULT_MAX_CONCURRENT,
)
from ..swarm_core import (
    MAX_BOARD_MESSAGE_CHARS as MAX_BOARD_MESSAGE_CHARS,
)
from ..swarm_core import (
    SWARM_ACTIVE_STATES as SWARM_ACTIVE_STATES,
)
from ..swarm_core import (
    SWARM_NON_SUCCESS_TERMINAL as SWARM_NON_SUCCESS_TERMINAL,
)
from ..swarm_core import (
    SWARM_ROLES as SWARM_ROLES,
)
from ..swarm_core import (
    SWARM_STRATEGIES as SWARM_STRATEGIES,
)
from ..swarm_core import (
    SwarmMemberSpec as SwarmMemberSpec,
)
from ..swarm_core import (
    SwarmSpec as SwarmSpec,
)
from ..swarm_core import (
    aggregate_swarm_status as aggregate_swarm_status,
)
from ..swarm_core import (
    append_board as append_board,
)
from ..swarm_core import (
    board_head_seq as board_head_seq,
)
from ..swarm_core import (
    read_board as read_board,
)
from ..swarm_core import (
    slugify as slugify,
)
from ..swarm_core import (
    summarize_member_counts as summarize_member_counts,
)
from ..swarm_core import (
    swarm_lock as swarm_lock,
)
from ..swarm_core import (
    validate_added_member as validate_added_member,
)
from ..swarm_core import (
    validate_swarm_spec as validate_swarm_spec,
)
from ._swarm_controller import (
    main as main,
)
from ._swarm_controller import (
    run_swarm_controller as run_swarm_controller,
)
from ._swarm_launch import (
    _launch_member_job as _launch_member_job,
)
from ._swarm_launch import (
    _member_connection as _member_connection,
)
from ._swarm_launch import (
    _member_task_spec as _member_task_spec,
)
from ._swarm_launch import (
    _start_controller as _start_controller,
)
from ._swarm_launch import (
    control_swarm as control_swarm,
)
from ._swarm_launch import (
    launch_swarm as launch_swarm,
)
from ._swarm_state import (
    _aggregate_status as _aggregate_status,
)
from ._swarm_state import (
    _collect_upstream_artifacts as _collect_upstream_artifacts,
)
from ._swarm_state import (
    _is_alive as _is_alive,
)
from ._swarm_state import (
    _refresh_member_state as _refresh_member_state,
)
from ._swarm_state import (
    _swarm_root as _swarm_root,
)
from ._swarm_state import (
    _upstream_handoff_summary as _upstream_handoff_summary,
)
from ._swarm_state import (
    import_swarm_deliverables as import_swarm_deliverables,
)
from ._swarm_state import (
    list_swarms as list_swarms,
)
from ._swarm_state import (
    post_board_message as post_board_message,
)
from ._swarm_state import (
    swarm_snapshot as swarm_snapshot,
)
from .jobs import (
    TERMINAL as TERMINAL,
)
from .jobs import (
    cancel as cancel,
)
from .jobs import (
    list_jobs as list_jobs,
)
from .jobs import (
    read as read,
)
from .jobs import (
    resolve as resolve,
)
from .jobs import (
    selected_inputs as selected_inputs,
)
from .jobs import (
    snapshot as snapshot,
)
from .steering import submit_worker_steering as submit_worker_steering
from .subagents import (
    SubagentTaskSpec as SubagentTaskSpec,
)
from .subagents import (
    import_subagent_outputs as import_subagent_outputs,
)
from .subagents import (
    launch_subagent as launch_subagent,
)
from .subagents import (
    subagent_snapshot as subagent_snapshot,
)

_slug = slugify
_swarm_lock = swarm_lock
_validate_swarm_spec = validate_swarm_spec

if __name__ == "__main__":
    raise SystemExit(main())
