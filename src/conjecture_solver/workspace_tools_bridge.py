"""Workspace bridge and swarm board tools for the built-in workspace agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .workspace_paths import _save_brief_with_inherited_fallback, emit_event, facade_attr


def workspace_bridge_tools(project: str, workspace: Any) -> list[Any]:
    from smolagents import tool

    @tool
    def progress_update(message: str) -> str:
        """Share a concise public progress update during an extended investigation.
        Explain the current stage, finding/blocker and next action, not private reasoning.

        Args:
            message: Short factual status update for the user.
        """
        return json.dumps(workspace.progress_update(project, message))

    @tool
    def run_command(name: str, command: str, timeout_seconds: int = 7200) -> str:
        """Start a long installation/build command with persistent live monitoring.
        Returns immediately; poll simulation_status with its ID until completion.
        Run the shell command in foreground, without nohup or a trailing ampersand.
        The job survives individual agent tool calls and appears in Commands.
        Shell pipefail is enabled so a failed compiler cannot be hidden by tail/tee.

        Args:
            name: Short descriptive build or installation name.
            command: Foreground shell command, run from the conversation files directory.
            timeout_seconds: Maximum job duration in seconds (up to seven days).
        """
        result = workspace.start_simulation(
            project,
            dict(
                name=name,
                command="set -o pipefail\n" + command,
                timeout_seconds=timeout_seconds,
                kind="command",
            ),
        )
        emit_event("command", id=result["id"], name=result["name"])
        return json.dumps({k: result[k] for k in ("id", "name", "status", "work_directory")})

    @tool
    def run_simulation(
        name: str,
        command: str,
        timeout_seconds: int = 3600,
        input_files: list[str] | None = None,
    ) -> str:
        """Launch an interactive simulation in a permanent named run folder.
        Selected project inputs are copied into its workspace; run the command in foreground.
        For large projects, provide only needed input_files, or [] for no copied inputs.
        Use absolute paths for installed runtimes. Do not use run_command for simulations.
        Returns immediately. The browser opens a side monitor with live logs and outputs.
        Save run-specific figures in the returned work_directory; keep cross-run reports
        in the conversation files directory. Copied project inputs are not run outputs.

        Args:
            name: Short human-readable simulation name.
            command: Shell command to run, using the copied project inputs.
            timeout_seconds: Maximum run time in seconds.
            input_files: Optional project-relative files to copy; omit to copy all, [] for none.
        """
        result = workspace.start_simulation(
            project,
            dict(
                name=name,
                command=command,
                timeout_seconds=timeout_seconds,
                input_files=input_files,
            ),
        )
        emit_event("simulation", id=result["id"], name=name)
        return json.dumps({k: result[k] for k in ("id", "name", "status", "work_directory")})

    @tool
    def simulation_status(identifier: str) -> str:
        """Read live logs, status and result files of an interactive simulation.

        Args:
            identifier: Simulation ID returned by run_simulation.
        """
        return json.dumps(workspace.simulation(project, identifier))

    @tool
    def draft_study(
        question: str,
        success_criteria: str,
        constraints: str,
        hours: float = 1,
        completion_policy: str = "answer",
        instrument: str = "",
        inherited_files: list[str] | None = None,
        machine_ids: list[str] | None = None,
        allow_solver_development: bool | None = None,
        capability_directory: str | None = None,
    ) -> str:
        """Prepare an editable autonomous study brief for the user to launch.
        Preserve their objective and ask about consequential missing information.

        Args:
            question: Precise claim to test, grounded in the user's objective.
            success_criteria: Measurements, evidence and counterexamples that answer it.
            constraints: Fixed assumptions, allowed changes and required tools or inputs.
            hours: Requested wall-time budget, between 0.01 and 168 hours.
            completion_policy: answer accepts a negative result; repair seeks a tested repair.
            instrument: Optional required installed solver, e.g. warpx-cpu.
                Available tools remain automatic unless explicitly restricted.
            inherited_files: Parent research-relative paths for a continuation.
                Omit to preserve the existing selection.
            machine_ids: Prepared execution worker IDs. Omit to preserve the current selection.
            allow_solver_development: Allow private solver forks; defaults true for new studies.
                Omit to preserve the user's current setting.
            capability_directory: auto exposes all available installed tools (the default).
                Use a descriptor file/directory to restrict access, or an empty string for
                Python only. Omit to preserve the current access setting.
        """
        save_brief_fn = facade_attr(
            "_save_brief_with_inherited_fallback", _save_brief_with_inherited_fallback
        )
        brief, note = save_brief_fn(
            workspace,
            project,
            dict(
                question=question,
                success_criteria=success_criteria,
                constraints=constraints,
                hours=hours,
                completion_policy=completion_policy,
                instrument=instrument,
                inherited_files=inherited_files,
                machine_ids=machine_ids,
                allow_solver_development=allow_solver_development,
                **(
                    {"capability_directory": capability_directory}
                    if capability_directory is not None
                    else {}
                ),
            ),
        )
        emit_event("brief", brief=brief)
        if note:
            return (
                f"{note} Explain this in your reply or call draft_study again with "
                "valid parent files."
            )
        return "Study brief prepared. The user can edit it and press Start research."

    @tool
    def research_tools(action: str = "list", name: str = "", path: str = "") -> str:
        """List, install, check, or register scientific software on this machine.
        Install only software requested by the user. Use terminal for custom setup,
        then register its existing tool directory path here. After registering, check
        the returned catalogue ID. Check and install run asynchronously: use list to
        follow their state and report. Wait until the capability check passes before
        reporting a tool as ready.

        Args:
            action: list, install, check or register.
            name: Catalogue tool ID or a descriptive name for a custom tool.
            path: Existing capability directory for register, or supplied source for install.
        """
        if action == "list":
            return json.dumps(workspace.catalogue())
        if action == "register":
            return json.dumps(workspace.register_tool(dict(name=name, path=path)))
        if action in {"install", "check"}:
            return json.dumps(
                workspace.start_install(dict(name=name, action=action, source=path))
            )
        raise ValueError("Unknown tool action")

    @tool
    def execution_machines(
        action: str = "list", machine: str = "", configuration: dict | None = None
    ) -> str:
        """Inspect or prepare registered execution workers through saved SSH connections.

        Args:
            action: list, status, prepare, check, or configure an authorized worker.
            machine: Worker ID for status; not an SSH address or a credential.
            configuration: Explicit changes for configure: config, root, run_as or label.
        """
        if action == "list":
            return json.dumps(workspace.machines())
        if action == "status":
            return json.dumps(workspace.machine_jobs(machine))
        if action == "prepare":
            return json.dumps(workspace.prepare_machine(machine))
        if action == "check":
            return json.dumps(workspace.check_machine(machine))
        if action == "configure":
            return json.dumps(workspace.configure_machine(machine, configuration or {}))
        raise ValueError("Use list, status, prepare, check or configure")

    @tool
    def execution_machine_command(machine: str, command: str, timeout_seconds: int = 60) -> str:
        """Run an authorized SSH setup command on a registered execution machine.

        Args:
            machine: Registered worker ID. Credentials remain on the coordinator.
            command: Shell command to inspect or prepare that machine's software.
            timeout_seconds: Timeout in seconds (1-7200). Output and logs are saved.
        """
        return json.dumps(workspace.machine_command(machine, command, timeout_seconds))

    @tool
    def run_subagents(tasks: list[dict], wait: bool = True) -> str:
        """Launch 1 to 4 parallel subagents in isolated workspaces with validated handoffs.
        Each task dict requires 'name', 'task', 'completion_criteria', 'outputs' (list of
        relative file paths to produce), and optional 'input_files' (list of project-relative
        files to copy) and 'timeout_seconds' (5..7200, default 600). Subagent outputs stay
        isolated until imported via subagent_status.

        Args:
            tasks: List of 1 to 4 task specification dictionaries.
            wait: Wait for all launched subagents to finish before returning.
        """
        result = workspace.start_subagents(project, dict(tasks=tasks, wait=wait))
        for item in result.get("tasks", []):
            emit_event("subagent", id=item["id"], name=item["name"], status=item.get("status"))
        return json.dumps(result)

    @tool
    def subagent_status(
        identifier: str = "",
        import_files: list[str] | None = None,
        overwrite: bool = False,
    ) -> str:
        """Inspect interactive subagent status, handoff results, and optionally import outputs.

        Args:
            identifier: Subagent run ID; omit to list all subagents in this conversation.
            import_files: Optional validated deliverable paths to copy into conversation files.
            overwrite: Allow replacing an existing conversation file when importing.
        """
        return json.dumps(
            workspace.subagent_status(
                project,
                identifier or None,
                import_files=import_files,
                overwrite=overwrite,
            )
        )

    @tool
    def run_micro_study(
        question: str,
        success_criteria: str,
        constraints: str = "",
        minutes: float = 15.0,
        completion_policy: str = "answer",
        instrument: str = "",
        input_files: list[str] | None = None,
        wait: bool = True,
    ) -> str:
        """Run a self-contained autonomous verification study within this turn.
        Exports a summary ledger file into the conversation files directory and returns
        the study status, recorded experiments, and study:<campaign> link.

        Args:
            question: Precise hypothesis or claim to test.
            success_criteria: Measurements and controls required to answer it.
            constraints: Fixed assumptions or required tools.
            minutes: Wall-clock budget in minutes (1 to 60, default 15).
            completion_policy: answer accepts a negative result; repair seeks a tested repair.
            instrument: Optional required installed solver capability ID.
            input_files: Optional project-relative input files to copy; omit for all.
            wait: Wait for completion and return the self-contained study summary.
        """
        result = workspace.run_micro_study(
            project,
            dict(
                question=question,
                success_criteria=success_criteria,
                constraints=constraints,
                minutes=minutes,
                completion_policy=completion_policy,
                instrument=instrument,
                input_files=input_files,
                wait=wait,
            ),
        )
        emit_event("micro_study", campaign=result["campaign"], status=result["status"])
        return json.dumps(result)

    @tool
    def review_work(
        claim: str,
        evidence_files: list[str],
        criteria: str = "",
        reviewer_model: str = "",
    ) -> str:
        """Run an on-demand independent skeptical review over frozen SHA-256 project files.
        Saves an immutable review packet and writes a REVIEW_<id>.md report in project files.

        Args:
            claim: The scientific or technical claim to audit against the evidence.
            evidence_files: Project-relative file paths (1 to 32) supporting the claim.
            criteria: Specific controls or assumptions the reviewer should verify.
            reviewer_model: Optional chat model ID at the configured API endpoint.
        """
        result = workspace.review_work(
            project,
            dict(
                claim=claim,
                evidence_files=evidence_files,
                criteria=criteria,
                reviewer_model=reviewer_model,
            ),
        )
        emit_event("review", review_id=result["review_id"], status=result["status"])
        return json.dumps(result)

    @tool
    def launch_swarm(
        title: str,
        members: list[dict],
        objective: str = "",
        strategy: str = "parallel_explore",
        max_concurrent: int | None = None,
        wait: bool = True,
    ) -> str:
        """Launch a coordinated multi-agent swarm with roles, optional DAG dependencies
        (depends_on), per-worker models, and a shared message board.

        Args:
            title: Short human-readable title for this swarm.
            members: Non-empty list of member specs with name, role, task,
                completion_criteria, outputs, optional input_files, depends_on,
                timeout_seconds, backend, model.
            objective: Shared research objective visible to all swarm workers.
            strategy: parallel_explore, divide_and_conquer, adversarial_verify, or custom.
            max_concurrent: Optional cap on simultaneously active workers (>= 1); omit or
                pass null for uncapped parallelism.
            wait: Wait for all swarm stages to complete before returning.
        """
        result = workspace.launch_swarm(
            project,
            dict(
                title=title,
                objective=objective,
                strategy=strategy,
                members=members,
                max_concurrent=max_concurrent,
                wait=wait,
            ),
        )
        emit_event("swarm", id=result["id"], title=result["title"], status=result.get("status"))
        return json.dumps(result)

    @tool
    def swarm_status(swarm_id: str = "", include_board: bool = True) -> str:
        """Inspect multi-agent swarm status, worker progress, deliverables, and board messages.

        Args:
            swarm_id: Swarm ID; omit to list all swarms in this conversation.
            include_board: Include shared message board entries when inspecting one swarm.
        """
        if not swarm_id:
            return json.dumps({"swarms": workspace.swarms(project)})
        return json.dumps(
            workspace.swarm_detail(project, swarm_id, include_board=include_board)
        )

    @tool
    def swarm_message(
        swarm_id: str,
        message: str,
        recipient: str = "all",
        kind: str = "steering",
    ) -> str:
        """Post a message on a swarm's shared board and steer live target worker(s).

        Args:
            swarm_id: Target swarm identifier.
            message: Finding, directive, or steering instruction.
            recipient: 'all' to broadcast, or a specific member name.
            kind: steering, finding, brief, question, or alert.
        """
        return json.dumps(
            workspace.swarm_message(
                project,
                dict(
                    swarm=swarm_id,
                    message=message,
                    recipient=recipient,
                    kind=kind,
                    sender="Coordinator",
                    sender_role="coordinator",
                ),
            )
        )

    @tool
    def swarm_import(
        swarm_id: str,
        worker_id: str,
        files: list[str] | None = None,
        overwrite: bool = False,
    ) -> str:
        """Import validated SHA-256 deliverables from a swarm worker into conversation files.

        Args:
            swarm_id: Swarm identifier.
            worker_id: Member name or worker job ID.
            files: Optional deliverable paths to import; omit to import all validated outputs.
            overwrite: Replace an existing conversation file when true.
        """
        return json.dumps(
            workspace.swarm_import(
                project,
                dict(swarm=swarm_id, worker=worker_id, files=files, overwrite=overwrite),
            )
        )

    @tool
    def swarm_control(
        swarm_id: str,
        action: str,
        worker_id: str = "",
        worker: dict | None = None,
        max_concurrent: int | None = None,
    ) -> str:
        """Control a swarm: stop_swarm, stop_worker, retry_worker, add_worker, or
        set_max_concurrent.

        Args:
            swarm_id: Swarm identifier.
            action: stop_swarm, stop_worker, retry_worker, add_worker, or set_max_concurrent.
            worker_id: Member name or job ID for stop_worker / retry_worker.
            worker: Member specification dictionary for add_worker.
            max_concurrent: New concurrency cap (>= 1) or null for uncapped when using
                set_max_concurrent.
        """
        payload: dict[str, Any] = dict(
            swarm=swarm_id, action=action, worker_id=worker_id, worker=worker
        )
        if action == "set_max_concurrent":
            payload["max_concurrent"] = max_concurrent
        return json.dumps(workspace.swarm_control(project, payload))

    @tool
    def knowledge_search(
        query: str,
        kind: str = "all",
        path_glob: str = "",
        sources: list[str] | None = None,
    ) -> str:
        """Search this conversation's connected local research sources.

        Args:
            query: Keywords, scientific terms, code identifiers or a research question.
            kind: all, code, papers, slides, documents, conversations, or studies.
            path_glob: Optional glob pattern filtering document paths (e.g. '*.tex', 'src/**/*.py').
            sources: Optional list of source IDs to restrict search to.
        """
        result = workspace.knowledge.search(
            query,
            kind=kind,
            sources=sources,
            path_glob=path_glob or None,
            conversation=project,
            limit=12,
        )
        return json.dumps(result, ensure_ascii=False)

    @tool
    def knowledge_read(
        id: str,
        revision: str = "",
        chunk: int = 0,
        chunk_end: int | None = None,
    ) -> str:
        """Read a source section or bounded chunk range and preserve its revision as context.

        Args:
            id: Document ID returned by knowledge_search.
            revision: Revision returned by search; empty selects the indexed current version.
            chunk: Starting section number returned by search.
            chunk_end: Optional inclusive end chunk (bounded to <= 8 chunks / 20k chars).
        """
        result = workspace.knowledge.read(
            id,
            revision=revision or None,
            chunk=chunk,
            chunk_end=chunk_end,
            conversation=project,
        )
        workspace.knowledge.receipt(project, result)
        return json.dumps(result, ensure_ascii=False)

    @tool
    def knowledge_outline(id: str, revision: str = "") -> str:
        """Return a structured table of contents mapping headings, pages, or symbols to chunks.

        Args:
            id: Document ID returned by knowledge_search.
            revision: Optional revision hash; empty selects the indexed current version.
        """
        result = workspace.knowledge.outline(
            id, revision=revision or None, conversation=project
        )
        return json.dumps(result, ensure_ascii=False)

    @tool
    def knowledge_find_in_doc(
        id: str,
        pattern: str,
        revision: str = "",
        limit: int = 20,
    ) -> str:
        """Search inside one indexed document by regex or substring and return chunk matches.

        Args:
            id: Document ID returned by knowledge_search.
            pattern: Regex or substring pattern to find inside the document.
            revision: Optional revision hash; empty selects the indexed current version.
            limit: Maximum number of matching lines to return (1..100).
        """
        result = workspace.knowledge.find_in_doc(
            id,
            pattern,
            revision=revision or None,
            limit=limit,
            conversation=project,
        )
        return json.dumps(result, ensure_ascii=False)

    from .computer_use.builtin_tools import computer_use_builtin_tools

    tools = [
        draft_study,
        research_tools,
        execution_machines,
        execution_machine_command,
        run_simulation,
        run_command,
        simulation_status,
        run_subagents,
        subagent_status,
        launch_swarm,
        swarm_status,
        swarm_message,
        swarm_import,
        swarm_control,
        run_micro_study,
        review_work,
        progress_update,
        knowledge_search,
        knowledge_read,
        knowledge_outline,
        knowledge_find_in_doc,
    ]
    tools.extend(computer_use_builtin_tools(project, workspace))
    return tools


def swarm_board_tools(
    swarm_dir: Path | str,
    *,
    swarm_member: str | None = None,
    swarm_role: str | None = None,
) -> list[Any]:
    from smolagents import tool

    from .swarm_core import append_board, read_board

    @tool
    def swarm_board_read(limit: int = 40, since_seq: int = 0) -> str:
        """Read shared messages, sibling findings, and steering on the swarm board.

        Args:
            limit: Maximum number of board entries to read (1..120).
            since_seq: Optional sequence cursor; values > 0 read entries strictly after it.
        """
        bounded = min(max(1, int(limit)), 120)
        cursor = max(0, int(since_seq))
        return json.dumps(
            read_board(Path(swarm_dir), since_seq=cursor, limit=bounded),
            ensure_ascii=False,
        )

    @tool
    def swarm_board_post(
        message: str,
        recipient: str = "all",
        kind: str = "finding",
    ) -> str:
        """Post a concise finding, question, or alert to the shared swarm board.

        Args:
            message: Concise discovery, result, or coordination note for peers.
            recipient: 'all' or a specific peer member name.
            kind: finding, question, alert, or handoff.
        """
        entry = append_board(
            Path(swarm_dir),
            sender=swarm_member or "worker",
            sender_role=swarm_role or "worker",
            recipient=recipient,
            kind=kind,
            content=message,
        )
        return json.dumps(entry, ensure_ascii=False)

    return [swarm_board_read, swarm_board_post]
