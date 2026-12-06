"""Paid, operator-requested native-agent trials. Private traces stay here."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import random
import re
import sys
from pathlib import Path
from typing import Any

from conjecture_solver.llm_bench.leaderboard import public_grade, summarize
from conjecture_solver.llm_bench.pack import TASKS
from conjecture_solver.llm_bench.runner_backends import (
    Campaign,
    agent_version,
    command,
    public_feedback,
)
from conjecture_solver.llm_bench.runner_trial import VERSION, run_trial
from conjecture_solver.llm_bench.runner_usage import (
    availability_error,
    inference_observed,
    native_usage,
    read_events,
)
from conjecture_solver.worker_protocol import private_put

__all__ = [
    "VERSION",
    "Campaign",
    "agent_version",
    "availability_error",
    "cli",
    "command",
    "inference_observed",
    "native_usage",
    "public_feedback",
    "public_grade",
    "read_events",
    "run_campaign",
    "run_trial",
]


def run_campaign(
    configurations: list[dict[str, Any]],
    output: str | Path,
    *,
    repeats: int = 5,
    workers: int = 4,
    tasks: list[str] | None = None,
    numerical_python: str | Path | None = None,
    workspace: str | Path | None = None,
    task_repeats: dict[str, int] | None = None,
) -> dict[str, Any]:
    if not 1 <= repeats <= 100 or not 1 <= workers <= 16:
        raise ValueError("Use 1-100 repetitions and 1-16 workers")
    if not configurations or len(configurations) > 100:
        raise ValueError("Provide 1-100 model configurations")
    identifiers: set[str] = set()
    for config in configurations:
        if not isinstance(config, dict) or config.get("backend") not in {
            "codex",
            "codex-glm",
            "grok",
            "agy",
            "builtin",
        }:
            raise ValueError("Unsupported coding-agent backend")
        if not re.fullmatch(r"[\w.-]{1,100}", config.get("id", "")):
            raise ValueError("Each configuration needs a safe id")
        if config["id"] in identifiers:
            raise ValueError("Duplicate configuration id")
        identifiers.add(config["id"])
        if not isinstance(config.get("model"), str) or not config["model"].strip():
            raise ValueError("Each configuration needs a model identifier")
        if config["backend"] == "builtin" and (
            not isinstance(config.get("provider_config"), (str, Path))
            or not config.get("provider_config")
            or not Path(config["provider_config"]).is_file()
        ):
            raise ValueError("API coding agents need an existing private provider config")
    output_path = Path(output).resolve()
    output_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    configurations = [dict(config) for config in configurations]
    for config in configurations:
        if config["backend"] == "builtin":
            provider = json.loads(Path(config["provider_config"]).read_text())
            if not isinstance(provider, dict) or not provider.get("base_url"):
                raise ValueError("Provider configuration requires base_url")
            provider["model"] = config["model"]
            provider["backend"] = "builtin"
            if config.get("effort"):
                provider["reasoning_effort"] = config["effort"]
            config["effort"] = provider.get("reasoning_effort") or None
            frozen = output_path / "provider-configs" / (config["id"] + ".json")
            private_put(frozen, provider)
            config["provider_config"] = str(frozen)
    # Resolving a virtualenv's Python symlink discards its dependency environment.
    numeric = Path(numerical_python or sys.executable).expanduser().absolute()
    hasher = hashlib.sha256()
    for name in ("runner.py", "runner_usage.py", "runner_backends.py", "runner_trial.py"):
        part = Path(__file__).with_name(name)
        if part.is_file():
            hasher.update(part.read_bytes())
    source = hasher.hexdigest()[:12]
    campaign = Campaign(
        output_path,
        output_path / "work",
        numeric,
        Path(workspace).resolve() if workspace else None,
        workers,
        "simjecture-runner-" + source,
    )
    selected_tasks = tasks or list(TASKS)
    if any(task not in TASKS for task in selected_tasks):
        raise ValueError("Unknown benchmark task")
    overrides = task_repeats or {}
    if any(
        task not in selected_tasks or type(count) is not int or not 1 <= count <= 100
        for task, count in overrides.items()
    ):
        raise ValueError("Task repetitions must be 1-100 for selected tasks")
    repetitions = {task: overrides.get(task, repeats) for task in selected_tasks}
    jobs: list[tuple[dict[str, Any], str, int]] = []
    rng = random.Random(61001)
    for repetition in range(1, max(repetitions.values()) + 1):
        group = list(configurations)
        rng.shuffle(group)
        for task in selected_tasks:
            if repetition <= repetitions[task]:
                jobs.extend((config, task, repetition) for config in group)
    # Paths and keys stay private. The progress manifest only contains identity.
    identities = [
        {k: c.get(k) for k in ("id", "backend", "model", "effort")} for c in configurations
    ]
    private_put(
        output_path / "plan.json",
        {
            "version": VERSION,
            "hardware": campaign.hardware,
            "repeats": repeats,
            "workers": workers,
            "configurations": identities,
            "trials": len(jobs),
            "tasks": selected_tasks,
            "task_repeats": repetitions,
            "policy": (
                "fresh native sessions; uniform public-field feedback; original deadlines; "
                "independent numerical grading; private traces excluded"
            ),
        },
    )
    failures: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_trial, campaign, *job): job for job in jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as error:
                failures.append(
                    {
                        "id": futures[future][0]["id"],
                        "task": futures[future][1],
                        "error_type": type(error).__name__,
                    }
                )
                print(json.dumps({"event": "runner_error", **failures[-1]}), flush=True)
    reports = [
        json.loads(p.read_text())
        for p in sorted((output_path / "trials").glob("*/public-grade.json"))
    ]
    private_put(output_path / "leaderboard.json", summarize(reports))
    private_put(output_path / "runner-errors.json", failures)
    print(
        json.dumps(
            {
                "event": "campaign_finished",
                "graded_trials": len(reports),
                "runner_errors": len(failures),
            }
        ),
        flush=True,
    )
    return {
        "output": str(output_path),
        "graded_trials": len(reports),
        "runner_errors": len(failures),
    }


def cli(args: Any) -> dict[str, Any]:
    configs = json.loads(args.config.read_text())
    task_repeats: dict[str, int] = {}
    for item in args.task_repeats or []:
        task, separator, count = item.partition("=")
        if not separator:
            raise ValueError("Use --task-repeats TASK=COUNT")
        task_repeats[task] = int(count)
    return run_campaign(
        configs,
        args.output,
        repeats=args.repeats,
        workers=args.workers,
        tasks=args.tasks,
        numerical_python=args.numerical_python,
        workspace=args.workspace,
        task_repeats=task_repeats,
    )
