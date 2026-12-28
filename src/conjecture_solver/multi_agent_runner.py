"""Heterogeneous dual-agent orchestration runner for Simjecture turns.

Supports three collaboration modes across two independently configured agents:
  1. adversarial    : Generate -> Critique -> Revise (1..5 rounds)
  2. parallel_judge : Independent parallel runs -> Judge synthesis
  3. pipeline       : Frontend (derivation/design) -> Backend (code/run) -> Review (verify/conclude)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from .web.workspace_io import SWARM_MODES, swarm_coordination_prompt
from .workspace_paths import emit

_PREFERENCE_LIMIT = 2000
_EMIT_LOCK = threading.Lock()
_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: dict[int, Any] = {}
_CANCEL_EVENT = threading.Event()
_CLOSING_DETAILS_RE = re.compile(r"</\s*details\s*>", re.IGNORECASE)
_FORWARDED_EVENTS = frozenset(
    {"tool", "observation", "usage", "brief", "simulation", "file_edit", "swarm"}
)


def _emit(kind: str, **fields: Any) -> None:
    with _EMIT_LOCK:
        emit(kind, **fields)


def _terminate_proc(proc: Any) -> None:
    poll = getattr(proc, "poll", None)
    if callable(poll) and poll() is not None:
        return
    terminate = getattr(proc, "terminate", None)
    if callable(terminate):
        with contextlib.suppress(OSError):
            terminate()


def _terminate_active_procs() -> None:
    with _PROC_LOCK:
        procs = list(_ACTIVE_PROCS.values())
    for proc in procs:
        _terminate_proc(proc)
    for proc in procs:
        poll = getattr(proc, "poll", None)
        kill = getattr(proc, "kill", None)
        if not (callable(poll) and callable(kill)):
            continue
        if poll() is None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired, TypeError):
                proc.wait(timeout=2)
        if poll() is None:
            with contextlib.suppress(OSError):
                kill()


def _preference_text(preferences: object, slot: str) -> str:
    value = preferences.get(slot) if isinstance(preferences, dict) else None
    if not isinstance(value, str):
        return ""
    # Match textarea maxlength (UTF-16 code units) without splitting an emoji.
    raw = value[:_PREFERENCE_LIMIT].encode("utf-16-le", errors="ignore")
    text = raw[: 2 * _PREFERENCE_LIMIT].decode("utf-16-le", errors="ignore")
    return text.replace("\x00", "").strip()


def collaboration_options(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep only recognized controls in the turn record and validate before spawning."""
    mode = raw.get("mode", "adversarial")
    if mode not in ("adversarial", "parallel_judge", "pipeline"):
        raise ValueError("Unknown collaboration mode")
    result: dict[str, Any] = {"enabled": True, "mode": mode}
    for name, defaults in (
        ("adversarial", {"first": "1"}),
        ("parallel", {"judge": "2"}),
        ("pipeline", {"frontend": "1", "backend": "2", "review": "1"}),
    ):
        source = raw.get(name, {})
        if not isinstance(source, dict):
            raise ValueError("Invalid collaboration settings")
        result[name] = {}
        for role, default in defaults.items():
            slot = str(source.get(role, default))
            if slot not in ("1", "2"):
                raise ValueError("Choose Agent 1 or Agent 2")
            result[name][role] = slot
    rounds = raw.get("adversarial", {}).get("rounds", 2)
    if str(rounds) not in ("1", "2", "3", "4", "5"):
        raise ValueError("Choose between one and five review rounds")
    result["adversarial"]["rounds"] = int(rounds)
    preferences = {
        slot: value
        for slot in ("1", "2")
        if (value := _preference_text(raw.get("preferences"), slot))
    }
    if preferences:
        result["preferences"] = preferences
    return result


def _preference_block(preferences: object, slot: str) -> str:
    text = _preference_text(preferences, slot)
    if not text:
        return ""
    return (
        f"\n\n[User preferences for Agent {slot}]\n"
        "Follow these preferences when consistent with the current request and stage role; "
        "do not repeat them verbatim.\n"
        f"{text}\n"
        "[End preferences]"
    )


def _run_stage(
    *,
    slot: str,
    stage_index: int,
    stage_title: str,
    connection_path: str,
    prompt_text: str,
    cwd: str,
    workspace: str,
    project: str,
    turn_dir: Path,
) -> str:
    if _CANCEL_EVENT.is_set():
        raise InterruptedError("Dual-agent collaboration was stopped.")
    stage_dir = turn_dir / f"dual-stage-{stage_index}"
    stage_dir.mkdir()
    stage_prompt = stage_dir / "prompt.txt"
    stage_prompt.write_text(prompt_text, encoding="utf-8")
    _emit("activity", state="working", label=f"Dual-agent · {stage_title}", detail="Running stage")

    cmd = [
        sys.executable,
        "-m",
        "conjecture_solver.workspace_agent",
        "--provider-config",
        connection_path,
        "--session-dir",
        str(stage_dir),
        "--prompt-file",
        str(stage_prompt),
        "--cwd",
        cwd,
        "--workspace",
        workspace,
        "--project",
        project,
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env={**os.environ, "SIMJECTURE_DUAL_COORDINATOR": f"{project}/{turn_dir.name}/{slot}"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    proc_key = id(proc)
    with _PROC_LOCK:
        _ACTIVE_PROCS[proc_key] = proc
    if _CANCEL_EVENT.is_set():
        _terminate_proc(proc)

    failed = False
    final_result = ""
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            ev_type = event.get("type")
            if ev_type == "result":
                failed = bool(event.get("is_error") or event.get("subtype") == "error")
                final_result = str(event.get("result") or "")
            elif ev_type == "activity":
                _emit(
                    "activity",
                    state=str(event.get("state") or "working"),
                    label=f"{stage_title}: {event.get('label') or 'Working'}",
                    detail=str(event.get("detail") or ""),
                )
            elif ev_type == "progress" and event.get("text"):
                progress_fields = {k: v for k, v in event.items() if k not in {"type", "text"}}
                _emit("progress", text=f"[{stage_title}] {event['text']}", **progress_fields)
            elif ev_type == "status" and event.get("message"):
                _emit("activity", state="working", label=stage_title, detail=str(event["message"]))
            elif ev_type in _FORWARDED_EVENTS:
                _emit(ev_type, **{k: v for k, v in event.items() if k != "type"})
        code = proc.wait()
    finally:
        with _PROC_LOCK:
            _ACTIVE_PROCS.pop(proc_key, None)
    if _CANCEL_EVENT.is_set():
        raise InterruptedError("Dual-agent collaboration was stopped.")
    if failed or code or not final_result.strip():
        reason = final_result.strip() if failed else ""
        raise RuntimeError(
            f"{stage_title} failed (exit code {code}): {reason or 'no valid result received'}"
        )
    return final_result.strip()


def _format_transcript(mode_label: str, stages: list[tuple[str, str]], final_text: str) -> str:
    parts = [f"> **Dual-agent collaboration complete** · {mode_label}\n"]
    if len(stages) > 1:
        for title, body in stages[:-1]:
            safe_title = html.escape(title)
            safe_body = _CLOSING_DETAILS_RE.sub("&lt;/details&gt;", body)
            parts.append(
                f"<details>\n<summary>{safe_title}</summary>\n\n{safe_body}\n\n</details>\n"
            )
    parts.append(final_text)
    return "\n\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run dual-agent collaboration turn")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)

    _CANCEL_EVENT.clear()
    workspace = ""
    project = ""
    clean_completion = False
    is_main_thread = threading.current_thread() is threading.main_thread()
    prev_sigterm = None
    prev_sigint = None

    def _on_stop(_signum: int, _frame: object) -> None:
        _CANCEL_EVENT.set()
        _terminate_active_procs()
        raise KeyboardInterrupt("Dual-agent collaboration was stopped.")

    if is_main_thread:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_stop)
        prev_sigint = signal.signal(signal.SIGINT, _on_stop)

    try:
        cfg: dict[str, Any] = json.loads(args.config.read_text(encoding="utf-8"))
        base_prompt = Path(cfg["prompt_file"]).read_text(encoding="utf-8")
        cwd = str(cfg["cwd"])
        workspace = str(cfg["workspace"])
        project = str(cfg["project"])
        turn_dir = Path(cfg["turn_dir"])
        agents = {
            "1": cfg["agent1"],
            "2": cfg["agent2"],
        }
        dual = cfg["dual_agent"]
        mode = str(dual.get("mode") or "adversarial")
        preferences = dual.get("preferences")

        def run_for(which: str, idx: int, role_label: str, stage: str = "") -> tuple[str, str]:
            info = agents[which]
            title = f"{info['label']} · {role_label}"
            strategy = info.get("swarm_mode", "off")
            if strategy not in SWARM_MODES:
                raise ValueError("Unknown swarm mode")
            # Keep preferences local to this agent, before any quoted stage outputs.
            prompt_text = base_prompt + _preference_block(preferences, which)
            if stage:
                prompt_text += "\n\n" + stage
            if strategy != "off":
                prompt_text += "\n" + swarm_coordination_prompt(strategy)
            out = _run_stage(
                slot=which,
                stage_index=idx,
                stage_title=title,
                connection_path=str(info["connection"]),
                prompt_text=prompt_text,
                cwd=cwd,
                workspace=workspace,
                project=project,
                turn_dir=turn_dir,
            )
            return title, out

        stages: list[tuple[str, str]] = []

        if mode == "parallel_judge":
            judge = "1" if str(dual.get("parallel", {}).get("judge")) == "1" else "2"
            _emit(
                "activity",
                state="working",
                label="Dual-agent · Parallel answers",
                detail=f"{agents['1']['label']} ∥ {agents['2']['label']}",
            )
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
            try:
                f1 = pool.submit(run_for, "1", 1, "Independent answer A")
                f2 = pool.submit(run_for, "2", 2, "Independent answer B")
                results: dict[
                    concurrent.futures.Future[tuple[str, str]], tuple[str, str]
                ] = {}
                for done in concurrent.futures.as_completed((f1, f2)):
                    results[done] = done.result()
                t1, out1 = results[f1]
                t2, out2 = results[f2]
            except BaseException:
                _CANCEL_EVENT.set()
                _terminate_active_procs()
                pool.shutdown(wait=True, cancel_futures=True)
                raise
            else:
                pool.shutdown(wait=True)
            stages.extend([(t1, out1), (t2, out2)])

            judge_prompt = (
                "---\n"
                "[Dual-agent collaboration · Judge synthesis]\n"
                "Below are two independent candidate responses. As the judge:\n"
                "1. Compare their correctness, completeness, and trade-offs;\n"
                "2. Point out any errors, missing edge cases, or contradictions;\n"
                "3. Synthesize the best parts into a clear, authoritative final answer "
                "(respond in the same language as the user's request).\n\n"
                f"### Candidate A ({t1})\n{out1}\n\n"
                f"### Candidate B ({t2})\n{out2}\n"
            )
            tj, final_out = run_for(judge, 3, "Judge synthesis", judge_prompt)
            stages.append((tj, final_out))
            answer = _format_transcript(
                f"Parallel + judge (judge: {agents[judge]['label']})", stages, final_out
            )

        elif mode == "pipeline":
            pipe = dual.get("pipeline") or {}
            front = "2" if str(pipe.get("frontend")) == "2" else "1"
            back = "2" if str(pipe.get("backend")) == "2" else "1"
            rev = "2" if str(pipe.get("review")) == "2" else "1"

            p1 = (
                "---\n"
                "[Dual-agent collaboration · Stage 1/3: Plan (derivation & design)]\n"
                "Focus on problem analysis, physical/mathematical derivation, and an actionable "
                "implementation plan for the next stage (respond in the same language as the "
                "user's request)."
            )
            t1, out1 = run_for(front, 1, "Plan", p1)
            stages.append((t1, out1))

            p2 = (
                "---\n"
                "[Dual-agent collaboration · Stage 2/3: Code & run]\n"
                "Implement the plan below, run the required code/experiments, and report the "
                "actual outputs and results (respond in the same language as the user's "
                "request):\n\n"
                f"### Plan ({t1})\n{out1}\n"
            )
            t2, out2 = run_for(back, 2, "Code & run", p2)
            stages.append((t2, out2))

            p3 = (
                "---\n"
                "[Dual-agent collaboration · Stage 3/3: Verify]\n"
                "Check the implementation and execution results against the original request and "
                "plan, flag any discrepancies or omissions, and deliver the final conclusion "
                "(respond in the same language as the user's request):\n\n"
                f"### Plan ({t1})\n{out1}\n\n"
                f"### Execution results ({t2})\n{out2}\n"
            )
            t3, out3 = run_for(rev, 3, "Verify", p3)
            stages.append((t3, out3))
            answer = _format_transcript(
                f"Relay ({agents[front]['label']} → {agents[back]['label']} "
                f"→ {agents[rev]['label']})",
                stages,
                out3,
            )

        else:
            adv = dual.get("adversarial") or {}
            first = "2" if str(adv.get("first")) == "2" else "1"
            second = "1" if first == "2" else "2"
            rounds = max(1, min(5, int(adv.get("rounds") or 2)))

            t0, prev_out = run_for(first, 0, "Draft")
            stages.append((t0, prev_out))

            for r in range(1, rounds + 1):
                who = second if r % 2 == 1 else first
                if r % 2 == 1:
                    role_label = f"Round {r}/{rounds} · Review"
                    final_clause = (
                        " Since this is the final round, also provide the complete corrected "
                        "final answer."
                        if r == rounds
                        else ""
                    )
                    next_prompt = (
                        "---\n"
                        f"[Dual-agent collaboration · Round {r}/{rounds} (Review)]\n"
                        "Critically review the previous output for logical gaps, missing edge "
                        "cases, physical/mathematical errors, or possible improvements, and give "
                        f"concrete actionable feedback.{final_clause} Respond in the same "
                        "language as the user's request.\n\n"
                        f"### Previous output\n{prev_out}\n"
                    )
                else:
                    role_label = f"Round {r}/{rounds} · Revise"
                    next_prompt = (
                        "---\n"
                        f"[Dual-agent collaboration · Round {r}/{rounds} (Revise)]\n"
                        "Address each valid point from the critique below, fix defects in the "
                        "previous draft, and provide a complete, polished final answer in the "
                        "same language as the user's request.\n\n"
                        f"### Critique\n{prev_out}\n"
                    )
                tr, prev_out = run_for(who, r, role_label, next_prompt)
                stages.append((tr, prev_out))

            answer = _format_transcript(
                f"Review loop (starts with {agents[first]['label']}, {rounds} "
                f"{'round' if rounds == 1 else 'rounds'})",
                stages,
                prev_out,
            )

        clean_completion = True
        _emit("result", subtype="success", result=answer)
        return 0
    except KeyboardInterrupt as error:
        _CANCEL_EVENT.set()
        _terminate_active_procs()
        _emit(
            "result",
            subtype="error",
            is_error=True,
            result=str(error) or "Dual-agent collaboration was stopped.",
        )
        return 124
    except Exception as error:
        _emit(
            "result",
            subtype="error",
            is_error=True,
            result=f"Dual-agent collaboration failed: {error}",
        )
        return 1
    finally:
        _terminate_active_procs()
        _CANCEL_EVENT.clear()
        if is_main_thread:
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
        if workspace and project:
            from .web.workspace import Workspace

            ws = Workspace(Path(workspace))
            with contextlib.suppress(OSError, ValueError):
                ws.write_conversation(project)
            if clean_completion:
                with contextlib.suppress(OSError, ValueError):
                    ws.dispatch_queued_steering(project, excluding_pid=os.getpid())


if __name__ == "__main__":
    raise SystemExit(main())
