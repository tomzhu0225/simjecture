"""Benchmark campaign metadata, agent CLI command construction, and feedback."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Campaign:
    root: Path
    work: Path
    numerical_python: Path
    workspace: Path | None
    workers: int
    harness_version: str

    @property
    def hardware(self) -> str:
        metadata = {
            "machine": platform.machine(),
            "cpus": os.cpu_count(),
            "workers": self.workers,
            "numeric_versions": {
                k: importlib.metadata.version(k) for k in ["numpy", "h5py", "matplotlib"]
            },
        }
        return (
            "linux-"
            + hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:12]
        )


def command(
    campaign: Campaign,
    config: dict[str, Any],
    prompt: str,
    prompt_path: Path,
    cursor: str | None,
    remaining: float,
) -> list[str]:
    del campaign
    backend = config["backend"]
    model = config["model"]
    effort = config.get("effort")
    if backend in ["codex", "codex-glm"]:
        result = [backend, "exec"] + (["resume", cursor] if cursor else [])
        result += [
            "--model",
            model,
            "--json",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        if backend == "codex":
            result += ["-c", 'service_tier="default"']
        if effort:
            result += ["-c", f'model_reasoning_effort="{effort}"']
        return result + [prompt]
    if backend == "grok":
        result = [
            "grok",
            "--oauth",
            "--prompt-file",
            str(prompt_path),
            "--model",
            model,
            "--output-format",
            "streaming-messages-json",
            "--always-approve",
        ]
        if effort:
            result += ["--reasoning-effort", effort]
        if cursor:
            result += ["--resume", cursor]
        return result
    if backend == "agy":
        result = [
            "agy",
            "--print",
            prompt,
            "--model",
            model,
            "--output-format",
            "stream-json",
            "--print-timeout",
            "0",
            "--dangerously-skip-permissions",
        ]
        result += ["--conversation", cursor] if cursor else ["--new-project"]
        return result
    return [
        sys.executable,
        "-m",
        "conjecture_solver.workspace_agent",
        "--provider-config",
        str(Path(config["provider_config"]).resolve()),
        "--prompt-file",
        str(prompt_path),
        "--cwd",
        str(prompt_path.parent.parent / "work"),
        "--model",
        model,
        "--wall-seconds",
        str(max(1, int(remaining))),
    ]


def agent_version(backend: str) -> str:
    if backend == "builtin":
        return "simjecture-smolagents-" + importlib.metadata.version("smolagents")
    if backend == "agy":
        path = Path(subprocess.check_output(["which", "agy"], text=True).strip()).resolve()
        return "agy-cli-sha256-" + hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return (
        subprocess.check_output([backend, "--version"], text=True, timeout=10)
        .strip()
        .splitlines()[0]
    )


def public_feedback(report: dict[str, Any] | None) -> str:
    """Uniform labels only: no expected values or hidden-fixture contents."""
    failed = [
        c["metric"]
        for c in (report or {}).get("checks", [])
        if not c["passed"] and not c["metric"].startswith("holdout")
    ]
    if report and not report.get("findings_present"):
        failed.append("FINDINGS.md missing or empty")
    if report and not report.get("intact_inputs"):
        failed.append("Raw inputs changed")
    if report and report.get("error"):
        failed.append("Reducer could not be independently reexecuted")
    return (
        "Continue the same TASK.md using saved PROGRESS.md and outputs. "
        "The host has not verified the required contract. Preserve the original "
        "deadline. Failed public-case fields: "
        + ", ".join(failed[:30])
        + ". Check all required deliverables and implement the stated definitions. "
        "No expected answers or hidden-fixture data are supplied."
    )
