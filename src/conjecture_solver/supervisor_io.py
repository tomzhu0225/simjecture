"""I/O, stream parsing, boundary checks, and assignment helpers for AgentSupervisor."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .autonomous_flags import unhobble_core_safe_enabled

GROK_JUDGE_DISABLED_TOOLS = ",".join(
    [
        "run_terminal_command",
        "read_file",
        "search_replace",
        "list_dir",
        "grep",
        "kill_command_or_subagent",
        "todo_write",
        "get_command_or_subagent_output",
        "spawn_subagent",
        "scheduler_create",
        "scheduler_delete",
        "scheduler_list",
        "monitor",
        "search_tool",
        "use_tool",
        "workflow",
        "enter_plan_mode",
        "exit_plan_mode",
        "ask_user_question",
        "send_feedback",
        "image_gen",
        "image_edit",
        "image_to_video",
        "reference_to_video",
        "write",
    ]
)

# Read-only AGY inspection tools allowed when a reviewer opts into
# allow_readonly_tools=True. Any mutating, command-execution, or subagent tool
# remains strictly rejected.
AGY_READONLY_JUDGE_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "list_dir",
        "find_by_name",
        "grep_search",
        "read_resource",
        "list_resources",
        "search_web",
        "read_url_content",
    }
)


AGY_READONLY_KB_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "knowledge_search",
        "knowledge_read",
        "knowledge_outline",
        "knowledge_find_in_doc",
        "knowledge_status",
    }
)
_ACP_MUTATING_TOOL_KINDS: frozenset[str] = frozenset({"execute", "edit", "delete", "move"})
_ACP_READONLY_TOOL_KINDS: frozenset[str] = frozenset({"read", "search", "fetch"})
_ACP_MUTATING_TITLE_TOKENS: tuple[str, ...] = (
    "run_command",
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file",
    "delete_file",
    "bash",
    "shell",
)


def is_agy_readonly_judge_tool(
    tool_name: Any,
    *,
    title: Any = None,
    kind: Any = None,
    raw_input: Any = None,
) -> bool:
    """Strict fail-closed allowlist for read-only AGY review + KB MCP tools."""
    raw_name = str(tool_name).strip() if isinstance(tool_name, str) else ""
    if raw_name == "call_mcp_tool":
        # AGY ACP dispatches MCP tools via name='call_mcp_tool' (often with kind='execute').
        # Permit strictly the 5 read-only simjecture-knowledge tools; reject all others.
        if isinstance(raw_input, dict):
            mcp_server = (
                raw_input.get("serverName")
                or raw_input.get("server_name")
                or raw_input.get("server")
            )
            if mcp_server is not None and str(mcp_server).strip() != "simjecture-knowledge":
                return False
            mcp_tool = (
                raw_input.get("toolName")
                or raw_input.get("tool_name")
                or raw_input.get("name")
            )
            if mcp_tool is not None:
                return str(mcp_tool).strip() in AGY_READONLY_KB_MCP_TOOLS
        title_str = str(title).strip() if isinstance(title, str) else ""
        for kb_tool in AGY_READONLY_KB_MCP_TOOLS:
            if title_str in {
                kb_tool,
                f"MCP Tool {kb_tool}",
                f"simjecture-knowledge:{kb_tool}",
                f"simjecture-knowledge/{kb_tool}",
            }:
                return True
        return False
    kind_low = str(kind).strip().lower() if isinstance(kind, str) else ""
    if kind_low in _ACP_MUTATING_TOOL_KINDS:
        return False
    if raw_name:
        if raw_name in AGY_READONLY_JUDGE_TOOLS or raw_name in AGY_READONLY_KB_MCP_TOOLS:
            return True
        for kb_tool in AGY_READONLY_KB_MCP_TOOLS:
            if raw_name.endswith((f"_{kb_tool}", f":{kb_tool}", f"/{kb_tool}")):
                prefix = raw_name[: -len(kb_tool) - 1].lower()
                if "simjecture-knowledge" in prefix or "knowledge" in prefix:
                    return True
        return False
    title_str = str(title).strip() if isinstance(title, str) else ""
    title_low = title_str.lower()
    if any(tok in title_low for tok in _ACP_MUTATING_TITLE_TOKENS):
        return False
    if any(kb_tool in title_str for kb_tool in AGY_READONLY_KB_MCP_TOOLS):
        return True
    return kind_low in _ACP_READONLY_TOOL_KINDS


def _extract_acp_message_text(content: Any) -> str:
    if isinstance(content, dict):
        ctype = str(content.get("type") or "").lower()
        if ctype in ("", "text") and isinstance(content.get("text"), str):
            return content["text"]
        return ""
    if isinstance(content, list):
        return "".join(_extract_acp_message_text(block) for block in content)
    return ""


if TYPE_CHECKING:

    class AgentSupervisorHost(Protocol):
        args: argparse.Namespace
        root: Path
        directory: Path
        path: Path
        cancelled: bool
        workflow: str
        state: dict[str, Any]
        handoff_grace_seconds: float
        launch_poll_seconds: float
        launch_deadline: float | None
        record_review_identity: bool
        _acp_worker_transport: Any
        _acp_worker_key: Any

        def save(self) -> None: ...
        def event(self, kind: str, **fields: Any) -> None: ...
        def review_backend(self) -> str: ...
        def boundary(self) -> str | None: ...
        def call(
            self,
            tool: str | None,
            arguments: dict[str, Any] | None = None,
            *,
            flags: Sequence[str] = (),
        ) -> Any: ...
        def launch(
            self,
            directory: Path,
            prompt: str,
            *,
            judge: bool = False,
            director: bool = False,
        ) -> int: ...
        def researcher_prompt(
            self, directory: Path, spec: dict[str, Any], script: Path
        ) -> str: ...
        def judge_case(
            self, directory: Path, packet: Any, schema: dict[str, Any], purpose: str
        ) -> tuple[dict[str, Any], Path]: ...
        def review(self, directory: Path, record: dict[str, Any]) -> None: ...


def resolve_agent_supervisor_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("conjecture_solver.agent_supervisor")
    return getattr(facade, name, default) if facade is not None else default


def atomic_json(path: Path, value: Any) -> None:
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def next_assignment(claims: list[dict[str, Any]]) -> tuple[str, str]:
    """Repairs follow falsification; uncertainty never becomes completion."""
    scientific = [c for c in claims if c["kind"] == "scientific"]
    parents = {c.get("parent_id") for c in scientific if c.get("relation") == "repairs"}
    frontier = [c for c in scientific if c["id"] not in parents]
    for c in frontier:
        if c["status"] == "falsified":
            return c["id"], "repair_scientist"
    for c in scientific:
        if c["status"] == "open":
            return c["id"], "falsifier"
    raise RuntimeError("No open claims remain to work on. Reopen or add a claim to continue.")


def _check_codex_tool_call(
    event_type: str, item: dict[str, Any], pending: dict[str, str]
) -> None:
    """Validate Codex CLI tool markers from an explicitly read-only judge."""
    # exec may wrap zero or several command_execution items. Check those items
    # separately as usual. The launch sandbox enforces read-only execution.
    tool = item.get("tool")
    call_id = item.get("id")
    if (
        set(item) != {"id", "type", "tool"}
        or tool not in ("exec", "view_image")
        or not isinstance(call_id, str)
        or not call_id.strip()
    ):
        raise ValueError("Independent judge used a tool; verdict rejected")
    if event_type == "item.started" and call_id not in pending:
        pending[call_id] = tool
    elif event_type == "item.completed" and pending.get(call_id) == tool:
        del pending[call_id]
    else:
        raise ValueError("Unmatched Codex judge tool call; verdict rejected")


def parse_judge_stream(
    path: Path, backend: str = "agy", *, allow_readonly_tools: bool = False
) -> dict[str, Any]:
    """Parse verdicts; native inspection requires an explicitly read-only launch."""
    result: str | None = None
    response_text: str | None = None
    acp_chunks: list[str] = []
    pending_calls: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if backend == "agy":
            method = event.get("method")
            if event.get("jsonrpc") == "2.0" or method in {
                "session/update",
                "session/prompt_result",
            }:
                raw_params = event.get("params")
                params = raw_params if isinstance(raw_params, dict) else {}
                if method == "session/update":
                    raw_upd = params.get("update")
                    upd = raw_upd if isinstance(raw_upd, dict) else {}
                    su = str(upd.get("sessionUpdate") or "")
                    if su == "tool_call":
                        if not (
                            allow_readonly_tools
                            and is_agy_readonly_judge_tool(
                                upd.get("name"),
                                title=upd.get("title"),
                                kind=upd.get("kind"),
                                raw_input=upd.get("rawInput"),
                            )
                        ):
                            raise ValueError("Independent judge used a tool; verdict rejected")
                    elif su == "agent_message_chunk":
                        chunk = _extract_acp_message_text(upd.get("content"))
                        if chunk:
                            acp_chunks.append(chunk)
                    terminal = False
                    success = False
                    response = None
                elif method == "session/prompt_result":
                    stop_reason = params.get("stopReason")
                    terminal = True
                    success = stop_reason not in {"cancelled", "error"}
                    response = "".join(acp_chunks)
                else:
                    terminal = False
                    success = False
                    response = None
            else:
                evt_name = event.get("event", "")
                raw_payload = event.get(evt_name)
                if not isinstance(raw_payload, dict) and evt_name == "step_update":
                    raw_payload = event.get("payload")
                payload = raw_payload if isinstance(raw_payload, dict) else {}
                if evt_name == "step_update" and payload.get("step_type") == "tool":
                    tool_info = payload.get("tool_info")
                    tool_name = (
                        payload.get("tool_name")
                        or (tool_info.get("name") if isinstance(tool_info, dict) else None)
                        or event.get("name")
                    )
                    if not (
                        allow_readonly_tools
                        and is_agy_readonly_judge_tool(tool_name)
                    ):
                        raise ValueError("Independent judge used a tool; verdict rejected")
                terminal = evt_name == "result"
                success = payload.get("status") == "SUCCESS"
                response = payload.get("response")
        elif backend in {"codex", "codex-glm"}:
            if not isinstance(event, dict):
                raise ValueError("Malformed Codex judge event; verdict rejected")
            event_type = event.get("type", "")
            item = event.get("item", {})
            if (
                not isinstance(item, dict)
                or (item and not isinstance(item.get("type"), str))
                or event_type == "tool_call"
            ):
                raise ValueError("Independent judge used a tool; verdict rejected")
            allowed = {"agent_message", "reasoning", "error"}
            if allow_readonly_tools:
                allowed.update({"command_execution", "web_search"})
            if item.get("type") == "tool_call" and allow_readonly_tools:
                _check_codex_tool_call(event_type, item, pending_calls)
            elif item and item.get("type") not in allowed:
                raise ValueError("Independent judge used a tool; verdict rejected")
            if (
                event_type == "item.completed"
                and item.get("type") == "agent_message"
                and item.get("phase") in (None, "final_answer")
            ):
                reply = item.get("text", "")
                if isinstance(reply, str) and reply.strip():
                    response_text = reply
            if event_type in {"error", "turn.failed"}:
                raise ValueError("Judge did not return a successful complete result")
            terminal = event_type == "turn.completed"
            if terminal and pending_calls:
                raise ValueError("Incomplete Codex judge tool call; verdict rejected")
            if result is not None and not terminal:
                raise ValueError("Unexpected event after Codex judge result")
            success = terminal
            response = response_text
        else:
            message = event.get("message", {})
            blocks = message.get("content", []) if isinstance(message, dict) else []
            if any(b.get("type") in {"tool_use", "tool_result"} for b in blocks):
                raise ValueError("Independent judge used a tool; verdict rejected")
            if event.get("type") in {"tool_use", "tool_result"}:
                raise ValueError("Independent judge used a tool; verdict rejected")
            terminal = event.get("type") == "result"
            success = not event.get("is_error", False) and event.get("subtype") == "success"
            response = event.get("result")
        if terminal:
            if result is not None:
                raise ValueError("Multiple judge results")
            if not success or not isinstance(response, str):
                raise ValueError("Judge did not return a successful complete result")
            result = response.strip()
    if result is None:
        raise ValueError("Judge did not return a successful complete result")
    return extract_judge_json_object(result, repair=unhobble_core_safe_enabled())


_JSON_VALID_ESCAPES = frozenset({'"', "\\", "/", "b", "f", "n", "r", "t", "u"})
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_FENCE_RE = re.compile(r"```(?:json)?\s*\r?\n(.*?)\r?\n```", re.DOTALL | re.IGNORECASE)


def _repair_json_syntax(raw: str) -> str:
    """Apply syntax-only repairs (unescaped quotes, escapes, control chars, trailing commas)."""
    out: list[str] = []
    n = len(raw)
    i = 0
    in_str = False
    expect_key = False
    stack: list[str] = []  # '{' or '['
    while i < n:
        ch = raw[i]
        if not in_str:
            if ch == '"':
                in_str = True
                out.append(ch)
            elif ch == "{":
                stack.append("{")
                expect_key = True
                out.append(ch)
            elif ch == "[":
                stack.append("[")
                expect_key = False
                out.append(ch)
            elif ch in "}]":
                if stack:
                    stack.pop()
                expect_key = False
                out.append(ch)
            elif ch == ":":
                expect_key = False
                out.append(ch)
            elif ch == ",":
                expect_key = bool(stack and stack[-1] == "{")
                out.append(ch)
            else:
                out.append(ch)
            i += 1
            continue
        if ch == "\\":
            if i + 1 < n:
                nxt = raw[i + 1]
                if nxt == "u" and i + 5 < n and all(c in _HEX_CHARS for c in raw[i + 2 : i + 6]):
                    out.append(raw[i : i + 6])
                    i += 6
                    continue
                if nxt in _JSON_VALID_ESCAPES and nxt != "u":
                    out.append(raw[i : i + 2])
                    i += 2
                    continue
            out.append("\\\\")
            i += 1
            continue
        if ch == "\n":
            out.append("\\n")
            i += 1
            continue
        if ch == "\r":
            out.append("\\r")
            i += 1
            continue
        if ch == "\t":
            out.append("\\t")
            i += 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and raw[j] in " \t\r\n":
                j += 1
            nxt = raw[j] if j < n else ""
            closes = False
            if expect_key:
                closes = nxt == ":"
            elif nxt in ("", "}", "]"):
                closes = True
            elif nxt == ",":
                k = j + 1
                while k < n and raw[k] in " \t\r\n":
                    k += 1
                after = raw[k] if k < n else ""
                if stack and stack[-1] == "{":
                    closes = after == "}" or (
                        after == '"' and bool(re.match(r'"(?:[^"\\]|\\.)*"\s*:', raw[k:]))
                    )
                elif stack and stack[-1] == "[":
                    closes = (
                        after in ("]", '"', "{", "[", "-", "t", "f", "n") or after.isdigit()
                    )
            if closes:
                in_str = False
                out.append('"')
            else:
                out.append('\\"')
            i += 1
            continue
        out.append(ch)
        i += 1
    repaired = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", repaired)


def extract_judge_json_object(text: str, *, repair: bool = True) -> dict[str, Any]:
    """Extract and validate a JSON object from judge text without inventing semantics."""
    stripped = text.strip()
    if stripped.startswith("```json\n") and stripped.endswith("\n```"):
        stripped = stripped[8:-4].strip()
    elif stripped.startswith("```\n") and stripped.endswith("\n```"):
        stripped = stripped[4:-4].strip()
    try:
        verdict = json.loads(stripped)
        if not isinstance(verdict, dict):
            raise ValueError("Judge verdict must be an object")
        return verdict
    except json.JSONDecodeError as initial_err:
        if not repair:
            raise initial_err
        candidates: list[str] = [stripped]
        for match in _FENCE_RE.finditer(text):
            candidates.append(match.group(1).strip())
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start != -1 and end > start:
            candidates.append(stripped[start : end + 1])
        seen: set[str] = set()
        for cand in candidates:
            if not cand or cand in seen:
                continue
            seen.add(cand)
            for variant in (cand, _repair_json_syntax(cand)):
                try:
                    parsed = json.loads(variant)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
        raise initial_err


def inspect_campaign(root: Path) -> tuple[str | None, list[dict[str, Any]], dict[str, Any]]:
    from .campaign_kernel import CampaignKernel
    from .mvp_launch import MVPOutputLock

    with MVPOutputLock(root):
        kernel = CampaignKernel.open_existing(root=root)
        if not kernel.host.config.enforce_repair_loop:
            raise RuntimeError("Persistent supervision requires enforce_repair_loop=true")
        if not kernel.host.config.require_independent_contract_review:
            raise RuntimeError(
                "New persistent runs require independent contract review enabled"
            )
        snapshot = kernel.snapshot()
        return (
            kernel.host._finish_gate_error(),
            [c.model_dump(mode="json") for c in kernel.claim_store.ledger.claims],
            snapshot,
        )


def call_oneshot(
    root: Path,
    directory: Path,
    tool: str | None,
    arguments: dict[str, Any] | None = None,
    *,
    flags: Sequence[str] = (),
) -> Any:
    import asyncio

    path = directory / "host-arguments.json"
    resolve_agent_supervisor_attr("atomic_json", atomic_json)(path, arguments or {})
    argv = [
        "--workspace",
        str(root.parent),
        "--campaign",
        root.name,
        *flags,
    ]
    if tool:
        argv += [tool, "--arguments-file", str(path)]
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        from .mcp_server import MCPBridgeError
        from .oneshot import _run, build_parser

        parsed = build_parser().parse_args(argv)
        try:
            result = asyncio.run(_run(parsed))
        except (MCPBridgeError, ValueError, OSError, json.JSONDecodeError) as error:
            raise RuntimeError(str(error)) from error
        # Round-trip through JSON to match the subprocess wire contract (including allow_nan=False).
        return json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
    command = [sys.executable, "-m", "conjecture_solver.oneshot", *argv]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=60)
    payload = json.loads(completed.stdout)
    if completed.returncode or not payload.get("ok"):
        raise RuntimeError(str(payload.get("error") or completed.stderr or payload))
    return payload["result"]


def check_boundary(supervisor: AgentSupervisorHost) -> str | None:
    heartbeat_at = float(supervisor.state.get("heartbeat_at", 0) or 0)
    if time.time() - heartbeat_at >= 5:
        supervisor.state["heartbeat_at"] = time.time()
        supervisor.save()
    if supervisor.cancelled:
        return "cancelled"
    control = supervisor.directory / "control.json"
    if control.exists():
        action = json.loads(control.read_text()).get("command")
        if action in {"pause", "cancel"}:
            return "paused" if action == "pause" else "cancelled"
    deadline = supervisor.state.get("deadline")
    if deadline is not None and time.time() >= float(deadline):
        return "budget_exhausted"
    return None


def assign_worker(
    supervisor: AgentSupervisorHost, claims: list[dict[str, Any]]
) -> dict[str, Any]:
    from .mvp_launch import MVPOutputLock
    from .role_assignments import AssignmentStore

    with MVPOutputLock(supervisor.root):
        store = AssignmentStore(supervisor.root)
        current = supervisor.state.get("assignment_id")
        record = store.data["assignments"].get(current)
        next_fn = resolve_agent_supervisor_attr("next_assignment", next_assignment)
        claim, role = (
            ("claim_root", "researcher")
            if supervisor.workflow == "frontier"
            else next_fn(claims)
        )
        if record and not record.get("handoff"):
            if (
                len(record["operations"]) < record["spec"]["max_operations"]
                and record["spec"]["claim_id"] == claim
                and record["spec"]["role"] == role
            ):
                return record
            store.handoff(
                record,
                dict(
                    assignment_id=current,
                    claim_id=record["spec"]["claim_id"],
                    outcome="inconclusive",
                    evidence_paths=[],
                    next_test="Continue from receipts after the local worker allowance.",
                ),
                claims,
            )
        if record and record.get("handoff"):
            supervisor.state["next_test"] = "\n".join(
                filter(None, [supervisor.state.get("next_test"), record["handoff"]["next_test"]])
            )[-12000:]
            supervisor.event("handoff_continuation", handoff=record["handoff"])
        assignment = f"persistent-{supervisor.state['run_id']}-{supervisor.state['round']}"
        record = store.issue(
            dict(
                assignment_id=assignment,
                agent_id=f"{getattr(supervisor.args, 'backend', 'agy')}-persistent",
                role=role,
                claim_id=claim,
                max_operations=80,
            )
        )
        # A new operation allowance must not discard established instrument ownership.
        # Carry only grants from the same claim/role; unrelated branches remain private.
        owned = {claim}
        for previous in store.data["assignments"].values():
            if (previous["spec"]["claim_id"], previous["spec"]["role"]) == (claim, role):
                owned.update(previous["children"])
        while True:
            expanded = owned | {
                c["id"]
                for c in claims
                if c.get("parent_id") in owned
                and (role == "researcher" or c.get("kind") != "scientific")
            }
            if expanded == owned:
                break
            owned = expanded
        record["children"] = sorted(owned - {claim})
        store.save()
        supervisor.state["assignment_id"] = assignment
        supervisor.save()
        return record


def _launch_role(
    directory: Path, *, judge: bool, split_report_reviewer: bool = False
) -> str:
    if directory.name.startswith("journal-summary-"):
        return "memory"
    if directory.name.startswith("director-"):
        return "director"
    if split_report_reviewer and directory.name.startswith("judge-report-"):
        return "report_reviewer"
    if judge:
        return "reviewer"
    return "worker"


def _usage_directory_key(supervisor: AgentSupervisorHost, directory: Path) -> str:
    try:
        return directory.relative_to(supervisor.directory).as_posix()
    except ValueError:
        return directory.name


def record_launch_usage(
    supervisor: AgentSupervisorHost,
    directory: Path,
    backend: str,
    *,
    judge: bool,
    child_returncode: int | None,
    turn_timed_out: bool,
    interruption_reason: str | None,
) -> None:
    can_resume = supervisor.workflow == "frontier" or getattr(
        supervisor.args, "interactive_activity", False
    )
    if backend in {"codex", "codex-glm"}:
        thread_id: str | None = None
        usage: dict[str, Any] | None = None
        for line in (directory / "response.json").read_text().splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "thread.started" and event.get("thread_id"):
                thread_id = event["thread_id"]
            if event.get("type") == "turn.completed":
                usage = event.get("usage")
        if thread_id and not judge:
            supervisor.state["worker_cursor"] = thread_id
        if not usage:
            supervisor.state["usage_incomplete_turns"] = (
                int(supervisor.state.get("usage_incomplete_turns", 0) or 0) + 1
            )
        if thread_id and usage:
            supervisor.state.setdefault("usage_by_thread", {})[thread_id] = usage
            supervisor.state.setdefault("usage_roles_by_thread", {})[thread_id] = _launch_role(
                directory, judge=judge
            )
            supervisor.state["usage_updated_at"] = time.time()
        from .provider_usage import invocation_accounting

        invocation_accounting(
            supervisor.state,
            directory,
            role=_launch_role(directory, judge=judge, split_report_reviewer=True),
            thread_id=thread_id,
            usage=usage,
            backend=backend,
            returncode=child_returncode,
            effective_returncode=124 if turn_timed_out else child_returncode,
            interruption_reason=interruption_reason,
        )
    elif backend == "agy":
        from .provider_usage import (
            _is_zero_usage,
            agy_stream_accounting_ex,
            invocation_accounting,
            merge_agy_step_usage,
        )

        conversation_id, result_usage, step_usage, is_acp = agy_stream_accounting_ex(
            directory / "response.json"
        )
        if conversation_id and not judge and can_resume:
            supervisor.state["worker_cursor"] = conversation_id
        if is_acp:
            usage_key = _usage_directory_key(supervisor, directory)
            if result_usage is not None and not _is_zero_usage(result_usage):
                usage = result_usage
            elif step_usage is not None and not _is_zero_usage(step_usage):
                usage = step_usage
            else:
                usage = None
        else:
            usage_key = conversation_id or _usage_directory_key(supervisor, directory)
            prior = (
                supervisor.state.get("usage_by_thread", {}).get(usage_key)
                if conversation_id
                else None
            )
            if result_usage is not None and not _is_zero_usage(result_usage):
                usage = result_usage
            elif step_usage is not None and not _is_zero_usage(step_usage):
                usage = merge_agy_step_usage(prior, step_usage)
            else:
                usage = None
        if not usage:
            supervisor.state["usage_incomplete_turns"] = (
                int(supervisor.state.get("usage_incomplete_turns", 0) or 0) + 1
            )
        else:
            supervisor.state.setdefault("usage_by_thread", {})[usage_key] = usage
            supervisor.state.setdefault("usage_roles_by_thread", {})[usage_key] = _launch_role(
                directory, judge=judge
            )
            supervisor.state["usage_updated_at"] = time.time()
        invocation_accounting(
            supervisor.state,
            directory,
            role=_launch_role(directory, judge=judge, split_report_reviewer=True),
            thread_id=conversation_id,
            usage=usage,
            backend=backend,
            returncode=child_returncode,
            effective_returncode=124 if turn_timed_out else child_returncode,
            interruption_reason=interruption_reason,
            scope="acp_turn" if is_acp else None,
        )
    elif backend == "grok":
        from .provider_usage import grok_stream_accounting, invocation_accounting

        session_id, usage = grok_stream_accounting(directory / "response.json")
        if session_id and not judge and can_resume:
            supervisor.state["worker_cursor"] = session_id
        if not usage:
            supervisor.state["usage_incomplete_turns"] = (
                int(supervisor.state.get("usage_incomplete_turns", 0) or 0) + 1
            )
        else:
            usage_key = _usage_directory_key(supervisor, directory)
            supervisor.state.setdefault("usage_by_thread", {})[usage_key] = usage
            supervisor.state.setdefault("usage_roles_by_thread", {})[usage_key] = _launch_role(
                directory, judge=judge
            )
            supervisor.state["usage_updated_at"] = time.time()
        invocation_accounting(
            supervisor.state,
            directory,
            role=_launch_role(directory, judge=judge, split_report_reviewer=True),
            thread_id=session_id,
            usage=usage,
            backend=backend,
            returncode=child_returncode,
            effective_returncode=124 if turn_timed_out else child_returncode,
            interruption_reason=interruption_reason,
        )
    elif backend == "builtin":
        from .provider_usage import request_accounting

        usage = request_accounting(directory / "response.json")
        if usage is not None:
            usage_key = directory.relative_to(supervisor.directory).as_posix()
            supervisor.state.setdefault("usage_by_thread", {})[usage_key] = usage
            supervisor.state["usage_updated_at"] = time.time()
            role = (
                "director"
                if directory.name.startswith("director-")
                else "memory"
                if directory.name.startswith("journal-summary-")
                else "reviewer"
                if judge
                else "worker"
            )
            supervisor.state.setdefault("usage_roles_by_thread", {})[usage_key] = role
        if usage is None or usage.get("requests_without_usage", 0):
            supervisor.state["usage_incomplete_turns"] = (
                int(supervisor.state.get("usage_incomplete_turns", 0) or 0) + 1
            )
