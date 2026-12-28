"""External native CLI supervision adapter for interactive workspace turns."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from .interactive_flags import lean_interactive_enabled
from .workspace_paths import emit_event


def _tools_reference_path(workspace: Any, conv_id: str, scratch_dir: Path) -> Path:
    directory_fn = getattr(workspace, "directory", None)
    if callable(directory_fn):
        with suppress(OSError, ValueError):
            candidate = directory_fn(conv_id)
            if isinstance(candidate, (str, Path)):
                return Path(candidate).resolve() / "WORKSPACE_TOOLS.md"
    return scratch_dir.parent / "WORKSPACE_TOOLS.md"


def _external_workspace_tools_reference(
    workspace: Any, conv_id: str, scratch_dir: Path
) -> str:
    return (
        "# Simjecture Workspace Tools Reference\n\n"
        f"Bridge interpreter: `{sys.executable}`\n"
        f"Project files directory: `{scratch_dir}`\n\n"
        "```python\n"
        "from conjecture_solver.web.workspace import Workspace\n"
        f"w = Workspace({str(workspace.root)!r})\n"
        "```\n\n"
        "## Study Briefs (`STUDY_BRIEF.json`)\n"
        f"Write a JSON object to `{scratch_dir / 'STUDY_BRIEF.json'}` with `question`, "
        "`success_criteria`, `constraints`, `hours` (0.01 to 168), and `completion_policy` "
        "('answer' or 'repair'). `question` must be a text string; `success_criteria` and "
        "`constraints` may be text strings or lists of text strings (<=20,000 chars joined). "
        "This prepares an editable brief; it does not launch a study. New studies automatically "
        "receive installed tools. Use `instrument` with its installed catalogue tool or variant ID "
        "only when a solver is an explicit scientific requirement. `capability_directory='auto'` "
        "exposes all available tools; a descriptor path restricts them; `''` selects Python only. "
        "Omitted tool fields preserve the saved brief's access setting. Include `machine_ids` "
        "when using prepared remote workers.\n\n"
        "## Research Software Catalogue & Custom Tools\n"
        "- `w.catalogue()` lists available and installed research tools.\n"
        "- `w.start_install({'name':'warpx-cpu','action':'install'})` starts a supported install.\n"
        "- For other user-requested software, install with native tools, write a Simjecture "
        "capability descriptor, then `w.register_tool({'name':'Tool name','path':'/cap/dir'})`.\n"
        "- Respect runtime metadata: a native-input-file binary does not imply Python bindings "
        "(do not search for `pywarpx` when `python_bindings` is false).\n\n"
        "## Remote SSH Machines\n"
        "- `w.machines()` lists saved SSH connections and hardware.\n"
        "- `w.prepare_machine('id')`, `w.check_machine('id')`, "
        "`w.machine_command('id', 'shell command', timeout_seconds=60)`, and "
        "`w.configure_machine('id', {'config': {'capabilities': ['/remote/descriptors']}})`.\n"
        "- Reprepare after changing machine configuration.\n\n"
        "## Long Simulations, Subagents, Swarms, Micro-Studies & Review\n"
        "- Long/monitored simulations (>30s): "
        f"`w.start_simulation({conv_id!r}, {{'name':'Run name','command':'python calculation.py',"
        "'timeout_seconds':3600})` (keep `kind='simulation'` for numerical runs; pass "
        "`input_files=[...]` or `input_files=[]` for large legacy projects; use `kind='command'` "
        "only for build/inspection) and "
        f"`w.simulation({conv_id!r}, 'run-id')`.\n"
        "- Save run-specific outputs in the returned `work_directory`; keep cross-run reports "
        "in project files. Link figures via relative paths or `simulation:<run-id>/figure.png`.\n"
        "- Parallel subagents: "
        f"`w.start_subagents({conv_id!r}, {{'tasks':[{{'name':'Grid check',"
        "'task':'Compare two grids.',"
        "'completion_criteria':'Save the measured errors.','outputs':['result.json'],"
        "'input_files':[]}],'wait':True})` and "
        f"`w.subagent_status({conv_id!r}, 'subagent-id', import_files=['result.json'])`.\n"
        "- Multi-agent swarms: "
        f"`w.launch_swarm({conv_id!r}, {{'title':'Exploration swarm',"
        "'strategy':'parallel_explore','members':[...],'wait':True})`, "
        f"`w.swarm_detail({conv_id!r}, 'swarm-id')`, "
        f"`w.swarm_message({conv_id!r}, {{'swarm':'swarm-id','recipient':'all',"
        "'message':'...'}})`, "
        f"`w.swarm_control({conv_id!r}, {{'swarm':'swarm-id','action':'add_worker|stop_worker|"
        "retry_worker|stop_swarm|set_max_concurrent'})`, and "
        f"`w.swarm_import({conv_id!r}, {{'swarm':'swarm-id','worker':'member-name'}})`.\n"
        "- Micro-study: "
        f"`w.run_micro_study({conv_id!r}, {{'question':'Is mass conserved?',"
        "'success_criteria':'Measure mass drift.','minutes':15,'wait':True})`.\n"
        "- Independent review: "
        f"`w.review_work({conv_id!r}, {{'claim':'Mass is conserved.',"
        "'evidence_files':['result.json']})` (optional `reviewer_model`).\n\n"
        "## External Browser / Computer Use (Permission-Gated)\n"
        "- When `playwright` MCP is attached, use browser_tabs(action='list') first. "
        "The user shares signed-in tabs through the extension. If the connection fails, "
        "report the problem and stop. Do not change profiles or use the browser CLI.\n"
        "- If the Playwright Extension is configured but its tools are missing, report "
        "that signed-in control requires a persistent session and stop.\n"
        "- Only when no extension is configured, use the browser CLI. The first command asks for "
        "permission in Simjecture and resumes after approval.\n"
        f"  `{sys.executable} -m conjecture_solver.cli computer browser "
        f"--workspace {str(workspace.root)!r} --project {conv_id!r} navigate <URL>`\n"
        f"  `{sys.executable} -m conjecture_solver.cli computer browser "
        f"--workspace {str(workspace.root)!r} --project {conv_id!r} snapshot`\n"
        f"  `{sys.executable} -m conjecture_solver.cli computer browser "
        f"--workspace {str(workspace.root)!r} --project {conv_id!r} click --ref e1`\n"
        "- Experimental Tier 2 Desktop control (Windows / WSL2 -> Windows via `windows-mcp`):\n"
        f"  `{sys.executable} -m conjecture_solver.cli computer desktop "
        f"--workspace {str(workspace.root)!r} --project {conv_id!r} snapshot`\n"
        "- When `playwright` or `windows-mcp` MCP is attached, call their tools directly.\n"
    )


def _lean_external_workspace_bridge(
    workspace: Any, conv_id: str, scratch_dir: Path, ref_path: Path
) -> str:
    return (
        f"\nSimjecture workspace bridge ({sys.executable}): "
        f"`from conjecture_solver.web.workspace import Workspace; "
        f"w = Workspace({str(workspace.root)!r})`.\n"
        f"- Project files: `{scratch_dir}`. Keep deliverables in project files (not `/tmp`).\n"
        "- Quick commands, analysis, and smoke checks (<30s): run directly with native tools.\n"
        "- Long or user-monitored background simulations (>30s): use "
        f"`w.start_simulation({conv_id!r}, "
        "{'name':'Run','command':'...','timeout_seconds':3600})` "
        f"and `w.simulation({conv_id!r}, 'run-id')`.\n"
        f"- Share milestones during extended work with `w.progress_update({conv_id!r}, '...')`.\n"
        "- Use Markdown, LaTeX equations, language-labeled code fences, and relative image links.\n"
        "- Advanced recipes (study briefs `STUDY_BRIEF.json`, `w.catalogue()` / tool install, "
        "SSH machines, subagents, swarms (`w.swarm_control`), micro-studies, `w.review_work`, "
        f"browser & desktop control): read `{ref_path}` on demand."
    )


def _legacy_external_workspace_bridge(workspace: Any, conv_id: str, scratch_dir: Path) -> str:
    bridge = (
        "\nWhen the user wants a study brief and the proposal is ready, write a JSON object "
        f"to STUDY_BRIEF.json in {scratch_dir}, with question, success_criteria, constraints, "
        "hours (0.01 to 168), completion_policy ('answer' or 'repair'). "
        "question must be a text string; success_criteria and constraints may be "
        "text strings or lists of text strings, joined with blank lines on import. "
        "Each text field must fit within 20,000 characters after joining. This prepares "
        "an editable brief; it does not launch a study. Existing project files are available. "
        "New studies automatically receive all available installed tools; the agent chooses "
        "the tools used for each experiment. Use instrument with its installed catalogue tool "
        "or variant ID only when a solver is an explicit scientific requirement. "
        "capability_directory='auto' exposes all available tools; a registered descriptor "
        "file/directory restricts them, and an empty string selects Python only. "
        "Omitted tool fields preserve the saved brief's access setting. "
        "Include machine_ids when using prepared remote workers."
    )
    bridge += (
        f"\nUse {sys.executable} for the workspace bridge and project file analysis. "
        "Scientific runtimes may have separate interpreters. "
        "For research software inventory, reuse the local Python bridge: "
        "from conjecture_solver.web.workspace import Workspace; "
        f"w = Workspace({str(workspace.root)!r}); "
        "w.catalogue() lists tools. "
        "w.start_install({'name':'warpx-cpu','action':'install'}) "
        "starts a requested supported installation. For other user-requested software, "
        "install it with your native tools, create a Simjecture capability descriptor, "
        "then w.register_tool({'name':'Tool name','path':'/capability/directory'}). "
        "Registered tools appear in the browser catalogue. "
        "For registered SSH machines, w.machines() lists saved connections and hardware; "
        "w.prepare_machine('id') installs the headless worker; w.check_machine('id') "
        "checks readiness. w.machine_command('id','shell command',timeout_seconds=60) "
        "runs an authorized setup command over its saved connection, "
        "returning a recorded result; credentials stay on the coordinator. "
        "w.configure_machine('id',{'config':{'capabilities':['/remote/descriptors']}}) "
        "registers that worker's instrument directories. "
        "Reprepare after changing configuration."
    )
    bridge += (
        "\nDuring extended work share public progress with w.progress_update("
        f"{conv_id!r}, 'Current stage, observed finding/blocker, and next action'). "
        "Use this at meaningful milestones; do not expose private reasoning. "
        "For interactive simulations use w.start_simulation("
        f"{conv_id!r}, {{'name':'Run name','command':'python calculation.py',"
        "'timeout_seconds':3600}). Run commands in foreground; this launches a background "
        "job with permanent inputs/outputs and a live browser monitor. "
        f"w.simulation({conv_id!r}, 'run-id') reads status, output and files. "
        "For parallel multi-task delegation in isolated workspaces use w.start_subagents("
        f"{conv_id!r}, {{'tasks':[{{'name':'Grid check','task':'Compare two grids.',"
        "'completion_criteria':'Save the measured errors.','outputs':['result.json'],"
        "'input_files':[]}],'wait':True}) and w.subagent_status("
        f"{conv_id!r}, 'subagent-id', import_files=['result.json']). "
        "For coordinated multi-agent swarms with roles, DAG stages (depends_on) and a shared "
        f"message board use w.launch_swarm({conv_id!r}, {{'title':'Exploration swarm',"
        "'strategy':'parallel_explore','members':[...],'wait':True}), "
        f"w.swarm_detail({conv_id!r}, 'swarm-id'), "
        f"w.swarm_message({conv_id!r}, {{'swarm':'swarm-id','recipient':'all',"
        "'message':'...'}), w.swarm_control("
        f"{conv_id!r}, {{'swarm':'swarm-id','action':'add_worker|stop_worker|"
        "retry_worker|stop_swarm|set_max_concurrent'}), and w.swarm_import("
        f"{conv_id!r}, {{'swarm':'swarm-id','worker':'member-name'}}). "
    )
    bridge += (
        "For a self-contained autonomous study inside a turn use w.run_micro_study("
        f"{conv_id!r}, {{'question':'Is mass conserved?',"
        "'success_criteria':'Measure mass drift.','minutes':15,'wait':True}), "
        f"or independently review files with w.review_work({conv_id!r}, "
        "{'claim':'Mass is conserved.','evidence_files':['result.json']}). "
        "If needed, set reviewer_model to a chat model ID at the review API endpoint. "
        "Use this for numerical runs instead of untracked background shell processes. "
        "Save run-specific analysis and figures in that run's returned work_directory; "
        "keep cross-run reports and comparisons in the shared project files directory. "
        "Copied project inputs are not outputs of the new run. "
        "Use Markdown, LaTeX equations, language-labeled code fences, and image links "
        "to saved relative file paths or simulation:<run-id>/figure.png. "
        "All numerical attempts, including smoke tests, belong in project files and "
        "must launch through start_simulation so their logs and outputs appear in the "
        "monitor. Never use /tmp for simulation inputs or outputs. The interface above "
        "is sufficient; inspect host implementation only after a concrete API error. "
        "Interactive work has no default time limit. Save a brief PROGRESS.md during "
        "long preparation or analysis and use progress_update to explain your current "
        "stage, findings and next action periodically. Launch simulation jobs "
        "so the user can follow them; return control once the requested work is ready. "
        "Numerical runs must keep kind='simulation'. For large legacy projects use "
        "input_files=['relative/input.par'] or input_files=[] in start_simulation; "
        "this retains a named isolated run folder without copying the entire project. "
        "Use kind='command' only for preparation/build/inspection commands. "
        "Do not let plotting setup block launching a valid pilot. Use runtime interface "
        "metadata: a native-input-file binary does not imply available Python bindings; "
        "do not search for pywarpx when python_bindings is false. For cross-solver work, "
        "reuse prior inputs/results and state model, forcing, unit and diagnostic "
        "differences before calling it a replication. Do not silently remove driving "
        "or change boundaries just to get a run."
    )
    return bridge


def _external_workspace_bridge(workspace: Any, conv_id: str, scratch_dir: Path) -> str:
    if not lean_interactive_enabled():
        return _legacy_external_workspace_bridge(workspace, conv_id, scratch_dir)
    ref_path = _tools_reference_path(workspace, conv_id, scratch_dir)
    with suppress(OSError):
        ref_path.parent.mkdir(parents=True, exist_ok=True)
        ref_path.write_text(
            _external_workspace_tools_reference(workspace, conv_id, scratch_dir),
            encoding="utf-8",
        )
    return _lean_external_workspace_bridge(workspace, conv_id, scratch_dir, ref_path)


COMPACT_EXTERNAL_BRIDGE_REMINDER = (
    "The Simjecture workspace Python bridge and simulation, subagent, swarm, "
    "and study tools from earlier turns still apply."
)


def build_external_bridge(
    workspace: Any,
    conv_id: str,
    scratch_dir: Path,
    *,
    session: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Return ``(bridge_text, bridge_hash)``, compacting unchanged resumed bridges."""
    from .workspace_sessions import context_hash

    full_bridge = _external_workspace_bridge(workspace, conv_id, scratch_dir)
    bridge_hash = context_hash(full_bridge)
    if session and session.get("cursor"):
        hashes = session.get("context_hashes")
        if isinstance(hashes, dict) and hashes.get("bridge") == bridge_hash:
            return COMPACT_EXTERNAL_BRIDGE_REMINDER, bridge_hash
    return full_bridge, bridge_hash


def run_external(
    prompt: str,
    root: Path,
    config: dict[str, Any],
    turn: Path,
    workspace: Any = None,
    *,
    wall_seconds: float | None = None,
    project: str | None = None,
    session_dir: Path | None = None,
) -> str:
    """Reuse the native CLI supervision adapter for an interactive turn."""
    from .agent_supervisor import AgentSupervisor

    project_dir = workspace.directory(project) if (workspace and project) else root.parent
    conv_id = project or root.parent.name
    scratch_dir = (project_dir / "files").resolve() if (workspace and project) else root.resolve()
    extra_dirs: list[str] = []
    if workspace and project:
        from .linked_folders import conversation_roots

        seen_dirs = {str(root.resolve())}
        for entry in conversation_roots(workspace, project):
            if entry.exists:
                p_str = str(entry.base_dir.resolve())
                if p_str not in seen_dirs:
                    seen_dirs.add(p_str)
                    extra_dirs.append(p_str)
    directory = turn / "cli"
    stable_add_dir: Path | None = None
    if workspace and project:
        stable_add_dir = (project_dir / "turns").resolve()
    elif turn.parent.name == "turns":
        stable_add_dir = turn.parent.resolve()
    args = argparse.Namespace(
        campaign=root,
        state_dir=directory,
        workflow="frontier",
        wall_seconds=wall_seconds or 0,
        turn_seconds=wall_seconds or 0,
        unbounded_interactive=wall_seconds is None,
        backend=config["backend"],
        model=config["model"],
        judge_model=config.get("judge_model", config["model"]),
        executable=config["backend"],
        reasoning_effort=config.get("reasoning_effort") or None,
        interactive_activity=True,
        extra_dirs=extra_dirs,
        stable_add_dir=stable_add_dir,
    )
    supervisor: Any = AgentSupervisor(args)
    # An isolated helper's controller also owns the native CLI's separate session.
    if workspace is None:
        supervisor.record_review_identity = True
    from .workspace_sessions import load_session, update_session

    session_root = session_dir or project_dir
    session = load_session(session_root, config) if workspace else {}
    if session.get("cursor"):
        supervisor.state["worker_cursor"] = session["cursor"]
    emit_event("session", resumed=bool(session.get("cursor")), backend=config["backend"])
    (directory / "research").symlink_to(root, target_is_directory=True)
    output = directory / "turn"
    output.mkdir()
    emit_event("tool", name=config["backend"], arguments={"task": "Working in project files"})
    emit_event("activity", state="connecting", label="Connecting to " + config["backend"])
    # Native CLI agents can access the same durable brief and installation bridge.
    bridge = ""
    bridge_hash = ""
    if workspace:
        bridge, bridge_hash = build_external_bridge(
            workspace, conv_id, scratch_dir, session=session
        )

    def _persist_external_session() -> None:
        if not (workspace and supervisor.state.get("worker_cursor")):
            return
        raw_hashes = session.get("context_hashes")
        existing_hashes = dict(raw_hashes) if isinstance(raw_hashes, dict) else {}
        if bridge_hash:
            existing_hashes["bridge"] = bridge_hash
        update_session(
            session_root,
            config,
            cursor=supervisor.state["worker_cursor"],
            context_hashes=existing_hashes,
        )
    from .web.steering import (
        consume_pending_steering,
        format_steering_injection,
        has_pending_steering,
    )

    steering_dir = turn
    supervisor.steering_requested = lambda: has_pending_steering(steering_dir)
    current_prompt = f"{bridge}\n\n{prompt}" if bridge else prompt
    initial_pending = consume_pending_steering(steering_dir)
    if initial_pending:
        emit_event(
            "activity",
            state="steering",
            label="Applying steering",
            detail=initial_pending[-1].get("message", "")[:240],
        )
        current_prompt = f"{current_prompt}\n\n{format_steering_injection(initial_pending)}"
    steer_round = 0
    try:
        while True:
            rc = supervisor.launch(output, current_prompt)
            _persist_external_session()
            pending = consume_pending_steering(steering_dir)
            if not pending or steer_round >= 24:
                break
            steer_round += 1
            prior = output / "response.json"
            if prior.is_file():
                prior.replace(output / f"response-steer-{steer_round}.json")
            emit_event(
                "activity",
                state="steering",
                label="Applying steering",
                detail=pending[-1].get("message", "")[:240],
            )
            injected = format_steering_injection(pending)
            if supervisor.state.get("worker_cursor"):
                current_prompt = injected
            else:
                current_prompt = (
                    f"{bridge}\n\n{prompt}\n\n{injected}" if bridge else f"{prompt}\n\n{injected}"
                )
    finally:
        _persist_external_session()
    messages: list[str] = []
    for line in (output / "response.json").read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("parent_tool_use_id"):
            continue
        item = event.get("item") or {}
        if config["backend"] in {"codex", "codex-glm"}:
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                reply = item.get("text", "")
                if isinstance(reply, str) and reply.strip():
                    # Earlier messages are progress previews, not the completed turn reply.
                    messages = [reply]
            continue
        if event.get("type") == "result" and isinstance(event.get("result"), str):
            messages.append(event["result"])
        if event.get("event") == "result":
            messages.append(event.get("result", {}).get("response", ""))
    if rc:
        raise ValueError(
            f"{config['backend']} exited with code {rc}. Check its login and model settings. "
            + (output / "stderr.log").read_text()[-1000:]
        )
    return (
        "\n\n".join(messages)
        or (
            "The agent finished without a text reply. "
            "Check your conversation files for saved output."
        )
    )
