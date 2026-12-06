"""Single-trial execution and grading lifecycle for native-agent benchmarks."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from conjecture_solver.llm_bench.leaderboard import public_grade
from conjecture_solver.llm_bench.pack import TASKS, grade, prepare
from conjecture_solver.llm_bench.runner_backends import (
    Campaign,
    agent_version,
    command,
    public_feedback,
)
from conjecture_solver.llm_bench.runner_usage import (
    availability_error,
    inference_observed,
    native_usage,
)
from conjecture_solver.worker_protocol import private_put

VERSION = "native-public-feedback-v4"


def run_trial(
    campaign: Campaign,
    config: dict[str, Any],
    task: str,
    repetition: int,
) -> dict[str, Any]:
    identifier = config["id"] + "-" + task + "-" + str(repetition)
    directory = campaign.root / "trials" / identifier
    existing = directory / "public-grade.json"
    if existing.exists():
        return json.loads(existing.read_text())
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = campaign.work / "trials" / identifier
    if work.exists():
        raise RuntimeError("Interrupted trial requires explicit recovery: " + identifier)
    prepare(task, work)
    trial_id = json.loads((work / "benchmark.json").read_text())["trial_id"]
    (work / "ENVIRONMENT.md").write_text(
        f"Numerical Python interpreter: {campaign.numerical_python}. "
        "Work only on this task. Do not inspect any verifier, oracle, prior trial "
        "or another agent output.\n"
    )
    for p in (work / "raw").rglob("*"):
        if p.is_file():
            p.chmod(0o444)
    budget = TASKS[task]["seconds"]
    prompt = (
        f"Read TASK.md and ENVIRONMENT.md in your current directory. Complete the benchmark, "
        f"preserve the raw inputs, and deliver all requested code, numerical results and findings. "
        "Keep your native tools. Do not inspect a verifier, oracle, prior trial "
        "or another agent output. "
        f"The fixed budget is {budget} seconds including verification; "
        "finish when your files are ready."
    )
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
    version = agent_version(config["backend"])
    start = time.monotonic()
    deadline = start + budget
    turns: list[Path] = []
    cursor: str | None = None
    report: dict[str, Any] | None = None
    setup_error: str | None = None
    provider_interruption: str | None = None
    attempt = 0
    private_put(
        directory / "state.json",
        {
            "status": "running",
            "model": config["model"],
            "task": task,
            "repetition": repetition,
            "started_at": time.time(),
        },
    )
    print(
        json.dumps(
            {"event": "trial_started", "id": identifier, "model": config["model"], "task": task}
        ),
        flush=True,
    )
    while time.monotonic() < deadline - 10:
        turn = directory / ("turn-" + str(attempt))
        turn.mkdir(mode=0o700)
        turns.append(turn)
        current_prompt = prompt if attempt == 0 else public_feedback(report)
        prompt_path = turn / "prompt.txt"
        prompt_path.write_text(current_prompt)
        remaining = deadline - time.monotonic() - 10
        argv = command(campaign, config, current_prompt, prompt_path, cursor, remaining)
        env = dict(os.environ)
        env["PATH"] = str(campaign.numerical_python.parent) + os.pathsep + env.get("PATH", "")
        if config["backend"] == "builtin":
            argv[argv.index("--cwd") + 1] = str(work)
        with (turn / "events.jsonl").open("w") as out, (turn / "stderr.log").open("w") as err:
            (turn / "events.jsonl").chmod(0o600)
            (turn / "stderr.log").chmod(0o600)
            child = subprocess.Popen(
                argv, cwd=work, stdout=out, stderr=err, env=env, start_new_session=True
            )
            try:
                child.wait(timeout=max(1, remaining))
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
        usage, cursor = native_usage(config["backend"], turns)
        grade_report: dict[str, Any] = grade(
            task,
            work,
            timeout=max(1, min(120, deadline - time.monotonic())),
            metadata={"trial_id": trial_id},
        )
        report = grade_report
        elapsed = time.monotonic() - start
        if grade_report["passed"] and elapsed <= budget:
            break
        unavailable = availability_error(turn)
        if unavailable:
            if inference_observed(turns, usage):
                provider_interruption = unavailable
            else:
                setup_error = unavailable
            break
        attempt += 1
        if child.returncode:
            time.sleep(min(5, max(0, deadline - time.monotonic() - 10)))
    elapsed = time.monotonic() - start
    final_report: dict[str, Any] = (
        report
        if report is not None
        else grade(task, work, timeout=30, metadata={"trial_id": trial_id})
    )
    usage, cursor = native_usage(config["backend"], turns)
    metadata = {
        "model": config["model"],
        "agent": config["backend"],
        "agent_version": version,
        "settings": {
            "reasoning_effort": config.get("effort"),
            "service_tier": "standard",
            "tool_profile": "native-default-cooperative",
        },
        "comparison": {
            "protocol": "controlled",
            "budget_seconds": budget,
            "hardware": campaign.hardware,
            "harness_version": campaign.harness_version,
            "runner_version": VERSION,
            "prompt_sha256": prompt_hash,
            "continuation_policy": "public-field-labels-original-deadline",
        },
        "wall_seconds": elapsed,
        "first_verified_completion_seconds": elapsed if final_report["passed"] else None,
        **usage,
    }
    final_report["trial"].update(metadata)
    if setup_error:
        final_report["trial"]["invalidated_reason"] = setup_error + " - no successful inference"
        final_report["trial"]["comparison"]["protocol"] = "exploratory"
    if provider_interruption:
        final_report["trial"]["provider_interruption"] = provider_interruption
    private_put(directory / "grade.json", final_report)
    public = public_grade(final_report)
    if setup_error:
        private_put(
            directory / "availability.json",
            {"status": "blocked", "reason": setup_error, "model": config["model"]},
        )
    if provider_interruption:
        private_put(directory / "provider-interruption.json", {"reason": provider_interruption})
    private_put(existing, public)
    from conjecture_solver.web.workspace import Workspace

    if campaign.workspace:
        Workspace(campaign.workspace).import_benchmark_reports({"reports": [public]})
    private_put(
        directory / "state.json",
        {
            "status": "blocked"
            if setup_error
            else "passed"
            if final_report["passed"] and elapsed <= budget
            else "failed",
            "elapsed_seconds": elapsed,
            "model": config["model"],
            "task": task,
        },
    )
    print(
        json.dumps(
            {
                "event": "trial_finished",
                "id": identifier,
                "passed": final_report["passed"] and elapsed <= budget,
                "wall_seconds": round(elapsed, 2),
                "blocked": bool(setup_error),
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
            }
        ),
        flush=True,
    )
    return public
