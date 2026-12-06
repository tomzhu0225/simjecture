"""Autonomous multi-agent swarm orchestration inside research studies.

Swarm workers run in isolated ``swarms/<swarm_id>/workers/<member_id>/workspace/``
directories with frozen ``0o444`` inputs, restricted ``swarm_lab.py`` access
(``stage="exploration"``, depth=0), shared locked ``board.jsonl``, live mid-turn
steering, SHA-256 deliverables, and explicit Leader-side imports.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

from .path_safety import resolve_contained_path
from .provider_retry import (
    ProviderFailure,
    jittered_retry_delay,
    provider_cooldown_remaining,
    record_provider_cooldown,
)
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import (
    owned_alive,
    recover_usage,
    regular_file,
    stop_native,
    supervisor_alive,
)
from .research_helpers import HelperResult, output_path, relative_path
from .swarm_core import (
    SWARM_ACTIVE_STATES,
    SWARM_NON_SUCCESS_TERMINAL,
    SWARM_SUCCESS_STATES,
    aggregate_swarm_status,
    append_board,
    board_head_seq,
    extract_mentions,
    read_board,
    slugify,
    summarize_member_counts,
    validate_added_member,
    validate_swarm_spec,
)

SWARM_WORKER_ACTIVE: frozenset[str] = SWARM_ACTIVE_STATES
MAX_STEERING_ROUNDS: int = 12
RESERVED_IMPORT_TOP_LEVEL: frozenset[str] = frozenset(
    {
        "RESULTS.md",
        "lab.py",
        "RESEARCH_GUIDE.md",
        "RESEARCH_BRIEF.md",
        "STUDY_LEDGER.md",
        "CONTINUATION.md",
        "inherited",
    }
)
RESERVED_IMPORT_PATHS: frozenset[str] = frozenset(
    {
        "RESULTS.md",
        "research/RESULTS.md",
        "lab.py",
        "RESEARCH_GUIDE.md",
        "RESEARCH_BRIEF.md",
        "STUDY_LEDGER.md",
        "CONTINUATION.md",
    }
)
RESERVED_WORKER_OUTPUTS: frozenset[str] = frozenset({"swarm_lab.py", "SWARM_GUIDE.md"})
_SWARM_ID_RE = re.compile(r"^swarm_[a-z0-9_-]{4,100}$")
_WORKER_ID_RE = re.compile(r"^sw_[a-z0-9_-]{4,100}$")


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _min_compute_admission_seconds() -> float:
    from . import research_limits

    return float(getattr(research_limits, "SWARM_MIN_COMPUTE_ADMISSION_SECONDS", 30.0))


def _effective_swarm_limits(
    root: Path, *, manifest: dict[str, Any] | None = None
) -> dict[str, Any]:
    from . import research_limits

    fn = getattr(research_limits, "effective_swarm_limits", None)
    if callable(fn):
        return fn(root, manifest=manifest)
    root_path = Path(root)
    if manifest is None:
        manifest = _read_json_safe(root_path / "research.json")
    policy = manifest.get("swarm_policy") if isinstance(manifest, dict) else None
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        return {
            "enabled": False,
            "max_workers": 0,
            "policy_cap": 0,
            "override": None,
            "default_timeout_seconds": 600.0,
        }
    policy_cap = policy.get("max_workers")
    limits = research_limits.operating_limits(root_path)
    override = limits.get("swarm_workers")
    max_workers = (
        policy_cap
        if override is None
        else (override if policy_cap is None else min(override, policy_cap))
    )
    timeout = limits.get("swarm_worker_timeout_seconds")
    return {
        "enabled": True,
        "max_workers": max_workers,
        "policy_cap": policy_cap,
        "override": override,
        "default_timeout_seconds": 600.0 if timeout is None else float(timeout),
    }


def _merge_usage(
    existing: dict[str, Any] | None, incoming: dict[str, Any] | None
) -> dict[str, Any]:
    old = existing if isinstance(existing, dict) else {}
    new = incoming if isinstance(incoming, dict) else {}
    threads = dict(old.get("usage_by_thread") or {})
    for key, counts in (new.get("usage_by_thread") or {}).items():
        if isinstance(key, str) and isinstance(counts, dict):
            threads[key] = counts
    unreported = dict(old.get("usage_unreported_threads") or {})
    for key, role in (new.get("usage_unreported_threads") or {}).items():
        if isinstance(key, str):
            unreported[key] = role
    for key in list(unreported):
        if key in threads:
            unreported.pop(key, None)
    incomplete = max(
        int(old.get("usage_incomplete_turns") or 0),
        int(new.get("usage_incomplete_turns") or 0),
    )
    unidentified = max(
        int(old.get("usage_unidentified_calls") or 0),
        int(new.get("usage_unidentified_calls") or 0),
    )
    merged: dict[str, Any] = {}
    if threads:
        merged["usage_by_thread"] = threads
    if unreported:
        merged["usage_unreported_threads"] = unreported
    if incomplete:
        merged["usage_incomplete_turns"] = incomplete
    if unidentified:
        merged["usage_unidentified_calls"] = unidentified
    return merged


def _make_writable(path: Path) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        with suppress(OSError):
            path.chmod(0o700)
        for child in path.rglob("*"):
            if not child.is_symlink():
                with suppress(OSError):
                    child.chmod(0o700 if child.is_dir() else 0o600)
    elif path.exists():
        with suppress(OSError):
            path.chmod(0o600)


def _validate_import_destination(service: Any, destination: str) -> Path:
    work_root = Path(service.work)
    resolved_target = resolve_contained_path(
        work_root,
        destination,
        allow_root=False,
        allow_symlinks=False,
    )
    resolved_rel = resolved_target.relative_to(work_root.resolve())
    posix = resolved_rel.as_posix()
    if posix in RESERVED_IMPORT_PATHS or resolved_rel.parts[0] in RESERVED_IMPORT_TOP_LEVEL:
        raise ValueError(f"Cannot import swarm artifact over protected path {posix!r}")
    guided = service.manifest.get("guided_commissioning") or {}
    anchor_paths = {
        Path(entry["path"]).as_posix()
        for entry in guided.get("files", [])
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    }
    if posix in anchor_paths:
        raise ValueError(f"Cannot import swarm artifact over guided anchor file {posix!r}")
    return resolved_rel


def _unique_member_slug(name: str, member_id: str, used_slugs: set[str]) -> str:
    base = slugify(name, "worker")
    if base not in used_slugs:
        used_slugs.add(base)
        return base
    suffix = member_id.removeprefix("sw_")[:6] or uuid.uuid4().hex[:6]
    candidate = f"{base[:41].rstrip('-')}-{suffix}"
    counter = 2
    while candidate in used_slugs:
        candidate = f"{base[:38].rstrip('-')}-{suffix}-{counter}"
        counter += 1
    used_slugs.add(candidate)
    return candidate


def _archive_worker_attempt_files(worker_dir: Path, prior_attempt_idx: int) -> None:
    sup_dir = worker_dir / "supervisor"
    if sup_dir.exists() and not sup_dir.is_symlink():
        archive = worker_dir / f"supervisor_attempt_{prior_attempt_idx}"
        if archive.exists():
            suffix = uuid.uuid4().hex[:6]
            archive = worker_dir / f"supervisor_attempt_{prior_attempt_idx}_{suffix}"
        sup_dir.rename(archive)
    (worker_dir / "steering.json").unlink(missing_ok=True)
    (worker_dir / ".steering.lock").unlink(missing_ok=True)


def _swarm_lab_source(root: Path, swarm_id: str, member_id: str) -> str:
    pkg_root = str(Path(__file__).resolve().parents[1])
    return (
        "# Generated restricted swarm worker client (stage='exploration', depth=0).\n"
        "import json, os, subprocess\n"
        "class SwarmClient:\n"
        "    def _call(self, operation, **arguments):\n"
        f"        cmd = [{sys.executable!r}, '-m', 'conjecture_solver.research_service',\n"
        f"            '--root', {str(root)!r}, '--swarm-call', operation,\n"
        f"            '--swarm-id', {swarm_id!r}, '--member', {member_id!r}]\n"
        f"        env = dict(os.environ, PYTHONPATH={pkg_root!r})\n"
        "        p = subprocess.run(cmd, input=json.dumps(arguments),\n"
        "            capture_output=True, text=True, env=env)\n"
        "        receipt = json.loads(p.stdout)\n"
        "        if not receipt.get('ok'):\n"
        "            raise RuntimeError(receipt.get('error') or p.stderr or 'Swarm call failed')\n"
        "        return receipt['result']\n"
        "    def status(self): return self._call('status', compact=True)\n"
        "    def machines(self): return self._call('machines')\n"
        "    def brief(self, **kw): return self._call('brief', **kw)\n"
        "    def notes(self, **kw): return self._call('notes', **kw)\n"
        "    def note(self, statement, **kw):\n"
        "        return self._call('note', statement=statement, **kw)\n"
        "    def compare(self, experiments, metrics):\n"
        "        return self._call('compare', experiments=experiments, metrics=metrics)\n"
        "    def read_instrument(self, capability, **kw):\n"
        "        return self._call('read_instrument', capability=capability, **kw)\n"
        "    def fetch_remote(self, **kw): return self._call('fetch_remote', **kw)\n"
        "    def run(self, source, args=(), **kw):\n"
        "        return self._call('run', source=source, args=args, **kw)\n"
        "    def analyze(self, source, args=(), **kw):\n"
        "        return self._call('analyze', source=source, args=args, **kw)\n"
        "    def read_board(self, *, since_seq=0, limit=40):\n"
        "        return self._call('swarm_read_board', since_seq=since_seq, limit=limit)\n"
        "    def post_board(self, message, *, recipient='all', kind='message'):\n"
        "        return self._call('swarm_post', message=message, recipient=recipient, kind=kind)\n"
        "    def swarm_read_board(self, **kw): return self.read_board(**kw)\n"
        "    def swarm_post(self, message, **kw): return self.post_board(message, **kw)\n"
        "lab = SwarmClient()\n"
        "def __getattr__(name): return getattr(lab, name)\n"
    )


def _swarm_guide_text(
    swarm: dict[str, Any], worker: dict[str, Any], workspace: Path
) -> str:
    return (
        f"# Swarm Worker Guide — {worker['name']} ({worker['role']})\n\n"
        f"- **Swarm:** `{swarm['id']}` — {swarm['title']} (`{swarm['strategy']}`)\n"
        f"- **Member ID:** `{worker['id']}` (stage {worker['stage']})\n"
        f"- **Private Workspace:** `{workspace}`\n"
        f"- **Required Deliverables:** {json.dumps(worker['outputs'])}\n\n"
        "## Rules\n"
        "- Read `CONTEXT.json` and frozen files under `inputs/` (including `inputs/upstream/`).\n"
        "- Never modify `CONTEXT.json` or anything inside `inputs/` (they are `0o444` frozen).\n"
        "- Never edit the parent study's `research/` folder or `RESULTS.md`.\n"
        "- Do not spawn sub-swarms, subagents, or detached background daemons.\n"
        "- Use `from swarm_lab import lab` (or `import swarm_lab as lab`) for exploratory\n"
        "  `lab.run(...)`, `lab.analyze(...)`, read-only study inspection (`lab.status()`,\n"
        "  `lab.brief()`, `lab.notes()`), and board coordination (`lab.read_board()`,\n"
        "  `lab.swarm_post(...)`). Pass a workspace-relative script path (not raw source text):\n"
        "```python\n"
        "import swarm_lab as lab\n"
        "receipt = lab.run('script.py', outputs=['metrics.json'], timeout=60)\n"
        "lab.swarm_post('Finished script.py check', kind='finding')\n"
        "```\n"
        "- **Sandbox warning:** Scripts passed to `lab.run()` execute inside an isolated\n"
        "  sandbox — do NOT `import swarm_lab` inside those scripts; call `swarm_lab` from\n"
        "  your main agent shell/commands.\n"
        "- **Deliverables rule:** List ONLY your new deliverable files in `outputs` and\n"
        "  `HELPER_RESULT.json['artifacts']` — do NOT list `HELPER_RESULT.json` or `inputs/...`.\n"
        "- Before exiting, write `HELPER_RESULT.json` matching:\n"
        f"```json\n{json.dumps(HelperResult.model_json_schema(), indent=2)}\n```\n"
    )


def _project_member_readonly(
    worker: dict[str, Any], *, now: float, compact: bool
) -> dict[str, Any]:
    raw_status = str(worker.get("status", "queued"))
    identity = worker.get("process_identity")
    alive = owned_alive(identity) if identity else False
    effective_status = raw_status
    if raw_status in {"queued", "running"} and identity and not alive:
        effective_status = "cancelled" if worker.get("cancel_requested") else "failed"
    live = effective_status == "running" and alive
    started = worker.get("started_at")
    finished = worker.get("finished_at")
    if isinstance(started, (int, float)):
        end = float(finished) if isinstance(finished, (int, float)) else now
        elapsed = max(0.0, end - float(started))
    else:
        elapsed = 0.0
    summary = worker.get("summary")
    error = worker.get("error")
    view: dict[str, Any] = {
        "id": worker["id"],
        "swarm_id": worker.get("swarm_id"),
        "name": worker.get("name", worker["id"]),
        "slug": worker.get("slug") or slugify(worker.get("name", worker["id"]), "worker"),
        "role": worker.get("role", "worker"),
        "stage": int(worker.get("stage", 0)),
        "status": effective_status,
        "live": live,
        "depends_on": list(worker.get("depends_on", [])),
        "elapsed_seconds": round(elapsed, 2),
        "timeout_seconds": float(worker.get("timeout_seconds", 600.0)),
        "created_at": worker.get("created_at"),
        "started_at": started,
        "finished_at": finished,
        "summary": (str(summary)[:300] if compact and summary else summary),
        "error": (str(error)[:300] if compact and error else error),
        "cancel_requested": bool(worker.get("cancel_requested", False)),
        "stopped_by": worker.get("stopped_by"),
        "deliverables": list(worker.get("deliverables", [])),
    }
    if not compact:
        view["task"] = worker.get("task", "")
        view["outputs"] = list(worker.get("outputs", []))
        view["retry_count"] = int(worker.get("retry_count", 0))
        view["backend"] = worker.get("backend")
        view["model"] = worker.get("model")
    return view


def _project_single_swarm_readonly(
    root: Path,
    swarm_dir: Path,
    record: dict[str, Any],
    *,
    now: float,
    board_limit: int,
    since_seq: int = 0,
    compact: bool = False,
) -> dict[str, Any]:
    members: list[dict[str, Any]] = []
    for member_id in record.get("member_ids", []):
        worker = _read_json_safe(root / "swarm_workers" / f"{member_id}.json")
        if worker and worker.get("id"):
            members.append(_project_member_readonly(worker, now=now, compact=compact))
    statuses = [m["status"] for m in members]
    saved_status = (
        "cancelled"
        if (swarm_dir / "control.json").is_file()
        else str(record.get("status", "running"))
    )
    agg_status = aggregate_swarm_status(statuses, saved_status=saved_status)
    counts = summarize_member_counts(statuses)
    head_seq = board_head_seq(swarm_dir)
    board = (
        read_board(swarm_dir, since_seq=since_seq, limit=board_limit)
        if board_limit > 0
        else []
    )
    return {
        "id": record["id"],
        "title": record.get("title", "Research swarm"),
        "objective": record.get("objective", ""),
        "strategy": record.get("strategy", "parallel_explore"),
        "status": agg_status,
        "max_concurrent": record.get("max_concurrent"),
        "created_at": record.get("created_at", 0.0),
        "updated_at": record.get("updated_at", record.get("created_at", 0.0)),
        "finished_at": record.get("finished_at"),
        "counts": counts,
        "head_seq": head_seq,
        "members": members,
        "board": board,
    }


def read_swarm_status(
    root: Path,
    *,
    manifest: dict[str, Any] | None = None,
    board_limit: int = 60,
    compact: bool = False,
) -> dict[str, Any]:
    """Pure read-only swarm status projection for study_status / Web API (no locks/writes)."""
    root_path = Path(root)
    if manifest is None:
        manifest = _read_json_safe(root_path / "research.json")
    limits = _effective_swarm_limits(root_path, manifest=manifest)
    now = time.time()
    swarms_root = root_path / "swarms"
    swarms: list[dict[str, Any]] = []
    all_statuses: list[str] = []
    active_workers: list[dict[str, Any]] = []
    terminal_workers: list[dict[str, Any]] = []
    board_entries: list[dict[str, Any]] = []
    if swarms_root.is_dir() and not swarms_root.is_symlink():
        for swarm_json in sorted(swarms_root.glob("*/swarm.json")):
            if swarm_json.is_symlink() or swarm_json.parent.is_symlink():
                continue
            record = _read_json_safe(swarm_json)
            if not record or not record.get("id"):
                continue
            proj = _project_single_swarm_readonly(
                root_path,
                swarm_json.parent,
                record,
                now=now,
                board_limit=board_limit,
                compact=compact,
            )
            swarms.append(proj)
            for member in proj["members"]:
                all_statuses.append(member["status"])
                if member["status"] in SWARM_WORKER_ACTIVE:
                    active_workers.append(member)
                else:
                    terminal_workers.append(member)
            for entry in proj["board"]:
                board_entries.append({**entry, "swarm_id": proj["id"]})
    swarms.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    terminal_workers.sort(
        key=lambda m: float(m.get("finished_at") or m.get("created_at") or 0.0), reverse=True
    )
    board_entries.sort(key=lambda e: (float(e.get("timestamp") or 0.0), int(e.get("seq") or 0)))
    return {
        "enabled": bool(limits["enabled"]),
        "effective_max_workers": limits["max_workers"],
        "policy_cap": limits["policy_cap"],
        "counts": summarize_member_counts(all_statuses),
        "swarms": swarms,
        "active_workers": active_workers,
        "recent_completed": terminal_workers[:8],
        "recent_board": board_entries[-12:],
    }


def active_swarm_usage_overlay(
    root: Path, collected_keys: set[str]
) -> dict[str, dict[str, Any]]:
    """Pure read-only live token usage overlay for active swarm workers (ZERO locks/writes)."""
    from .provider_usage import request_accounting

    root_path = Path(root)
    workers_root = root_path / "swarm_workers"
    if not workers_root.is_dir() or workers_root.is_symlink():
        return {}
    overlay: dict[str, dict[str, Any]] = {}
    for worker_file in sorted(workers_root.glob("*.json")):
        if worker_file.is_symlink():
            continue
        worker = _read_json_safe(worker_file)
        worker_id = worker.get("id")
        if not isinstance(worker_id, str):
            continue
        attempt_idx = int(worker.get("retry_count") or 0)
        attempt_marker = f"{worker_id}:attempt:{attempt_idx}"
        if attempt_marker in collected_keys or (attempt_idx == 0 and worker_id in collected_keys):
            continue
        if worker.get("status") not in {"queued", "running"}:
            continue
        rel_dir = worker.get("worker_dir")
        if not isinstance(rel_dir, str):
            continue
        sup_dir = root_path / rel_dir / "supervisor"
        if not sup_dir.is_dir() or sup_dir.is_symlink():
            continue
        state = _read_json_safe(sup_dir / "state.json")
        prefix = f"{worker_id}:a{attempt_idx}"
        for thread_key, counts in (state.get("usage_by_thread") or {}).items():
            if not isinstance(thread_key, str) or not isinstance(counts, dict):
                continue
            full_key = f"{prefix}:{thread_key}"
            if full_key not in collected_keys:
                overlay[full_key] = counts
        active_dir_raw = state.get("active_usage_directory")
        if isinstance(active_dir_raw, str) and active_dir_raw:
            active_dir = Path(active_dir_raw)
            with suppress(OSError, ValueError):
                if active_dir.resolve().is_relative_to(sup_dir.resolve()):
                    current = request_accounting(active_dir / "response.json")
                    if current is not None:
                        rel_key = active_dir.resolve().relative_to(sup_dir.resolve()).as_posix()
                        full_key = f"{prefix}:{rel_key}"
                        if full_key not in collected_keys:
                            overlay[full_key] = current
    return overlay


class SwarmService:
    """Mixin on ResearchService for autonomous multi-agent swarm orchestration."""

    def _swarm_dir(self, swarm_id: str) -> Path:
        if not isinstance(swarm_id, str) or not _SWARM_ID_RE.fullmatch(swarm_id):
            raise ValueError(f"Unknown swarm: {swarm_id!r}")
        directory = self.root / "swarms" / swarm_id
        if directory.is_symlink() or not (directory / "swarm.json").is_file():
            raise ValueError(f"Unknown swarm: {swarm_id!r}")
        return directory

    def _find_worker(
        self, worker_id: str, *, swarm_id: str | None = None
    ) -> dict[str, Any]:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("Specify a swarm worker ID or name")
        target = worker_id.strip()
        worker_path = self.root / "swarm_workers" / f"{target}.json"
        if _WORKER_ID_RE.fullmatch(target) and worker_path.is_file():
            record = self._read("swarm_workers", target)
            if swarm_id is not None and record.get("swarm_id") != swarm_id:
                raise ValueError("Swarm worker does not belong to the specified swarm")
            return record
        if swarm_id is not None:
            swarm_dir = self._swarm_dir(swarm_id)
            swarm = _read_json_safe(swarm_dir / "swarm.json")
            for mid in swarm.get("member_ids", []):
                record = _read_json_safe(self.root / "swarm_workers" / f"{mid}.json")
                if not record:
                    continue
                if target.lower() in {
                    str(record.get("id", "")).lower(),
                    str(record.get("name", "")).lower(),
                    str(record.get("slug", "")).lower(),
                }:
                    return record
        raise ValueError(f"Unknown swarm worker: {worker_id!r}")

    def _check_swarm_admission(self) -> dict[str, Any]:
        from .research_finalization import execution_deadline

        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        if not limits["enabled"]:
            raise ValueError("Autonomous swarm workers are disabled for this study")
        max_workers = limits["max_workers"]
        if max_workers is not None and max_workers <= 0:
            raise ValueError(
                "Autonomous swarm spawns are paused (operating_limits.swarm_workers=0)"
            )
        if self.campaign_closeout():
            raise ValueError("Investigation finished; use a continuation to spawn swarm workers")
        if hasattr(self, "check_director_swarm"):
            self.check_director_swarm()
        elif hasattr(self, "pending_director_replan") and self.pending_director_replan():
            raise ValueError(
                "Director requested a replan. Read lab.director_status(); record a "
                "next_test note and call lab.director_ack before spawning swarm work."
            )
        cutoff = execution_deadline(self.manifest)
        if cutoff - time.time() < _min_compute_admission_seconds():
            raise ValueError(
                "Insufficient compute time remaining before report deadline to spawn swarm work"
            )
        cooldown = provider_cooldown_remaining(self.root)
        if cooldown["fatal"]:
            raise ValueError(
                f"Provider {cooldown['category'] or 'fatal'} failure halted new swarm spawns"
            )
        return limits

    def _collect_study_inputs(
        self, names: list[str]
    ) -> tuple[dict[str, Path], dict[str, str]]:
        unique = list(dict.fromkeys(names))
        sources = {name: self._source(name) for name in unique}
        total_bytes = sum(path.stat().st_size for path in sources.values())
        if total_bytes > self.storage_limits()["max_experiment_bytes"]:
            raise ValueError("Swarm context inputs exceed the experiment storage allowance")
        hashes = {name: sha(path) for name, path in sources.items()}
        return sources, hashes

    def _make_worker_record(
        self,
        *,
        swarm_id: str,
        member_spec: Any,
        stage: int,
        member_inputs: list[str],
        input_hashes: dict[str, str],
        initial_status: str,
        now: float,
        error: str | None = None,
        used_slugs: set[str] | None = None,
    ) -> dict[str, Any]:
        from .research_service import fingerprint

        member_id = "sw_" + fingerprint({"swarm_id": swarm_id, "name": member_spec.name})[:24]
        worker_rel = f"swarms/{swarm_id}/workers/{member_id}"
        slug = (
            _unique_member_slug(member_spec.name, member_id, used_slugs)
            if used_slugs is not None
            else slugify(member_spec.name, "worker")
        )
        return {
            "id": member_id,
            "swarm_id": swarm_id,
            "name": member_spec.name,
            "slug": slug,
            "role": member_spec.role,
            "stage": stage,
            "task": member_spec.task,
            "completion_criteria": member_spec.completion_criteria,
            "outputs": list(member_spec.outputs),
            "depends_on": list(member_spec.depends_on),
            "input_files": list(member_inputs),
            "timeout_seconds": float(member_spec.timeout_seconds),
            "backend": member_spec.backend,
            "model": member_spec.model,
            "reasoning_effort": member_spec.reasoning_effort,
            "status": initial_status,
            "created_at": now,
            "started_at": None,
            "finished_at": now if initial_status == "skipped" else None,
            "updated_at": now,
            "deadline": None,
            "summary": None,
            "error": error,
            "returncode": None,
            "cancel_requested": False,
            "cancellation_reason": None,
            "stopped_by": None,
            "retry_count": 0,
            "history": [],
            "workspace": f"{worker_rel}/workspace",
            "worker_dir": worker_rel,
            "input_hashes": {k: input_hashes[k] for k in member_inputs},
            "upstream_input_hashes": {},
            "context_sha256": None,
            "process_identity": None,
            "result": None,
            "deliverables": [],
            "usage": {},
            "usage_attempts": [],
            "drain_notified": False,
            "scientific_status": "unreviewed",
        }

    def _prepare_worker_workspace(
        self,
        swarm_record: dict[str, Any],
        worker_record: dict[str, Any],
        member_by_name: dict[str, dict[str, Any]],
    ) -> None:
        from .research_service import put

        swarm_dir = self.root / "swarms" / swarm_record["id"]
        worker_dir = self.root / worker_record["worker_dir"]
        workspace = self.root / worker_record["workspace"]
        supervisor_dir = worker_dir / "supervisor"
        workspace.mkdir(parents=True, exist_ok=True)
        supervisor_dir.mkdir(parents=True, exist_ok=True)
        research_link = supervisor_dir / "research"
        if not research_link.exists() and not research_link.is_symlink():
            research_link.symlink_to(workspace.resolve(), target_is_directory=True)
        stale_paths = (
            workspace / "inputs",
            workspace / "CONTEXT.json",
            workspace / "HELPER_RESULT.json",
        )
        for stale in stale_paths:
            if stale.exists():
                _make_writable(stale)
                if stale.is_dir():
                    shutil.rmtree(stale)
                else:
                    stale.unlink()
        (workspace / "inputs").mkdir(parents=True, exist_ok=True)
        for name, expected in worker_record.get("input_hashes", {}).items():
            src = swarm_dir / "inputs" / relative_path(name)
            if src.is_symlink() or sha(src) != expected:
                raise ValueError(f"Frozen swarm input changed: {name}")
            dst = workspace / "inputs" / relative_path(name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with regular_file(src) as reader, dst.open("wb") as writer:
                shutil.copyfileobj(reader, writer)
            if sha(dst) != expected:
                raise ValueError(f"Swarm input changed during workspace staging: {name}")
            dst.chmod(0o444)
        upstream_hashes: dict[str, str] = {}
        upstream_handoffs: list[dict[str, Any]] = []
        used_dep_slugs: set[str] = set()
        for dep_name in worker_record.get("depends_on", []):
            dep = member_by_name.get(dep_name)
            if not dep:
                raise ValueError(f"Unknown upstream swarm dependency: {dep_name}")
            raw_slug = str(dep.get("slug") or slugify(dep_name, "upstream"))
            if raw_slug not in used_dep_slugs:
                used_dep_slugs.add(raw_slug)
                dep_slug = raw_slug
            else:
                dep_slug = _unique_member_slug(
                    raw_slug, str(dep.get("id") or dep_name), used_dep_slugs
                )
            dep_deliverables: list[str] = []
            for item in dep.get("deliverables", []):
                src = self.root / item["path"]
                if src.is_symlink() or sha(src) != item["sha256"]:
                    raise ValueError(f"Upstream deliverable changed: {dep_name}/{item['name']}")
                rel = Path("upstream") / dep_slug / relative_path(item["name"])
                dst = workspace / "inputs" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                with regular_file(src) as reader, dst.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
                if sha(dst) != item["sha256"]:
                    raise ValueError(
                        f"Upstream deliverable changed while staging: {rel.as_posix()}"
                    )
                dst.chmod(0o444)
                upstream_hashes[rel.as_posix()] = item["sha256"]
                dep_deliverables.append(rel.as_posix())
            upstream_handoffs.append(
                {
                    "name": dep["name"],
                    "slug": dep_slug,
                    "role": dep.get("role", "worker"),
                    "status": dep.get("status"),
                    "summary": dep.get("summary"),
                    "staged_files": dep_deliverables,
                }
            )
        (workspace / "swarm_lab.py").write_text(
            _swarm_lab_source(self.root, swarm_record["id"], worker_record["id"]),
            encoding="utf-8",
        )
        (workspace / "SWARM_GUIDE.md").write_text(
            _swarm_guide_text(swarm_record, worker_record, workspace),
            encoding="utf-8",
        )
        context_payload = {
            "swarm_id": swarm_record["id"],
            "swarm_title": swarm_record["title"],
            "swarm_objective": swarm_record["objective"],
            "swarm_strategy": swarm_record["strategy"],
            "member_id": worker_record["id"],
            "member_name": worker_record["name"],
            "member_role": worker_record["role"],
            "stage": worker_record["stage"],
            "task": worker_record["task"],
            "completion_criteria": worker_record["completion_criteria"],
            "outputs": worker_record["outputs"],
            "hypothesis": self.manifest["hypothesis"],
            "operator_protocol": self.manifest.get("operator_protocol"),
            "input_hashes": worker_record.get("input_hashes", {}),
            "upstream_input_hashes": upstream_hashes,
            "upstream_handoffs": upstream_handoffs,
            "recent_notes": sorted(
                self._all("notebook"), key=lambda r: r.get("created_at", 0)
            )[-12:],
            "evidence_records": [
                {k: row.get(k) for k in ("id", "status", "purpose", "stage")}
                for row in sorted(
                    self._all("experiments"), key=lambda r: r.get("created_at", 0)
                )[-32:]
            ],
            "authority": "Swarm worker context",
        }
        context_path = workspace / "CONTEXT.json"
        put(context_path, context_payload)
        context_path.chmod(0o444)
        worker_record["upstream_input_hashes"] = upstream_hashes
        worker_record["context_sha256"] = sha(context_path)

    def swarm_spawn(
        self,
        members: list[dict[str, Any]],
        *,
        title: str = "Research swarm",
        objective: str = "",
        strategy: str = "parallel_explore",
        max_concurrent: int | None = None,
        input_files: list[str] | None = None,
        key: str | None = None,
    ) -> dict[str, Any]:
        """Validate, freeze inputs, and enqueue a multi-agent DAG swarm."""
        from .research_service import fingerprint, put

        limits = self._check_swarm_admission()
        if not isinstance(members, list) or not members:
            raise ValueError("Provide a non-empty list of swarm member specifications")
        if input_files is not None and not isinstance(input_files, (list, tuple)):
            raise ValueError("input_files must be a list of research-relative file paths")
        default_timeout = float(limits.get("default_timeout_seconds", 600.0))
        prepared_members: list[dict[str, Any]] = []
        for raw in members:
            if not isinstance(raw, dict):
                raise ValueError("Each swarm member specification must be a JSON object")
            item = dict(raw)
            if "timeout_seconds" not in item:
                item["timeout_seconds"] = default_timeout
            prepared_members.append(item)
        spec, stages = validate_swarm_spec(
            {
                "title": title,
                "objective": objective,
                "strategy": strategy,
                "members": prepared_members,
                "max_concurrent": max_concurrent,
                "wait": False,
            }
        )
        all_inputs: list[str] = list(input_files or [])
        for member in spec.members:
            if member.input_files is not None:
                all_inputs.extend(member.input_files)
        sources, input_hashes = self._collect_study_inputs(all_inputs)
        request_body = {
            "spec": spec.model_dump(mode="json"),
            "input_files": sorted(input_hashes),
            "input_hashes": input_hashes,
        }
        request_sha = fingerprint(request_body)
        swarm_id = (
            "swarm_" + fingerprint({"key": key})[:24]
            if key is not None
            else "swarm_" + uuid.uuid4().hex[:20]
        )
        swarm_dir = self.root / "swarms" / swarm_id
        with self.lock():
            if (swarm_dir / "swarm.json").is_file():
                existing = _read_json_safe(swarm_dir / "swarm.json")
                if existing.get("request_sha256") != request_sha:
                    raise ValueError("Swarm key already belongs to a different specification")
                return self._swarm_status_single(
                    swarm_id, include_board=True, since_seq=0, limit=40
                )
            self._check_swarm_admission()
            (swarm_dir / "inputs").mkdir(parents=True, exist_ok=True)
            (swarm_dir / "workers").mkdir(parents=True, exist_ok=True)
            (self.root / "swarm_workers").mkdir(parents=True, exist_ok=True)
            for name, source_path in sources.items():
                target = swarm_dir / "inputs" / relative_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, target)
                if sha(target) != input_hashes[name]:
                    raise ValueError(f"Study input changed while snapshotting: {name}")
                target.chmod(0o444)
            now = time.time()
            worker_records: list[dict[str, Any]] = []
            used_slugs: set[str] = set()
            for member in spec.members:
                m_inputs = list(
                    dict.fromkeys(
                        member.input_files
                        if member.input_files is not None
                        else (input_files or [])
                    )
                )
                status = "waiting_deps" if member.depends_on else "queued"
                worker = self._make_worker_record(
                    swarm_id=swarm_id,
                    member_spec=member,
                    stage=stages[member.name],
                    member_inputs=m_inputs,
                    input_hashes=input_hashes,
                    initial_status=status,
                    now=now,
                    used_slugs=used_slugs,
                )
                put(self.root / "swarm_workers" / f"{worker['id']}.json", worker)
                worker_records.append(worker)
            swarm_record = {
                "id": swarm_id,
                "title": spec.title,
                "objective": spec.objective,
                "strategy": spec.strategy,
                "max_concurrent": spec.max_concurrent,
                "status": "running",
                "created_at": now,
                "updated_at": now,
                "finished_at": None,
                "request_sha256": request_sha,
                "input_files": sorted(input_hashes),
                "input_hashes": input_hashes,
                "member_ids": [w["id"] for w in worker_records],
                "scientific_status": "unreviewed",
            }
            put(swarm_dir / "swarm.json", swarm_record)
            brief_lines = [
                f"Swarm '{spec.title}' spawned ({spec.strategy}, {len(worker_records)} workers)."
            ]
            if spec.objective:
                brief_lines.append(f"Objective: {spec.objective}")
            for w in worker_records[:24]:
                deps = f" [after {', '.join(w['depends_on'])}]" if w["depends_on"] else ""
                first_line = w["task"].splitlines()[0][:120]
                brief_lines.append(f"- @{w['name']} ({w['role']}){deps}: {first_line}")
            if len(worker_records) > 24:
                brief_lines.append(f"... and {len(worker_records) - 24} more workers.")
            append_board(
                swarm_dir,
                sender="leader",
                sender_role="coordinator",
                recipient="all",
                kind="brief",
                content="\n".join(brief_lines)[:8000],
            )
        return self.swarm_status(swarm_id)

    def swarm_add(
        self,
        swarm_id: str,
        member: dict[str, Any] | None = None,
        *,
        members: list[dict[str, Any]] | None = None,
        input_files: list[str] | None = None,
    ) -> dict[str, Any]:
        """Dynamically add one or more members to an existing swarm (no member cap)."""
        from .research_service import put

        limits = self._check_swarm_admission()
        raw_list: list[dict[str, Any]] = []
        if member is not None:
            if not isinstance(member, dict):
                raise ValueError("member must be a JSON object")
            raw_list.append(dict(member))
        if members is not None:
            if not isinstance(members, list):
                raise ValueError("members must be a list of JSON objects")
            for item in members:
                if not isinstance(item, dict):
                    raise ValueError("Each swarm member must be a JSON object")
                raw_list.append(dict(item))
        if not raw_list:
            raise ValueError("Provide member or members to add to the swarm")
        if input_files is not None and not isinstance(input_files, (list, tuple)):
            raise ValueError("input_files must be a list of research-relative paths")
        default_timeout = float(limits.get("default_timeout_seconds", 600.0))
        extra_inputs: list[str] = list(input_files or [])
        for item in raw_list:
            if "timeout_seconds" not in item:
                item["timeout_seconds"] = default_timeout
            if item.get("input_files"):
                extra_inputs.extend(item["input_files"])
        sources, new_hashes = self._collect_study_inputs(extra_inputs)
        with self.lock():
            self._check_swarm_admission()
            swarm_dir = self._swarm_dir(swarm_id)
            swarm_record = _read_json_safe(swarm_dir / "swarm.json")
            existing = [
                self._read("swarm_workers", mid)
                for mid in swarm_record.get("member_ids", [])
                if (self.root / "swarm_workers" / f"{mid}.json").is_file()
            ]
            validated: list[tuple[Any, int]] = []
            existing_view = list(existing)
            for raw_item in raw_list:
                member_spec, stage = validate_added_member(existing_view, raw_item)
                validated.append((member_spec, stage))
                existing_view.append({"name": member_spec.name, "stage": stage, "status": "queued"})
            swarm_hashes = dict(swarm_record.get("input_hashes") or {})
            for name, source_path in sources.items():
                if name in swarm_hashes:
                    continue
                target = swarm_dir / "inputs" / relative_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, target)
                if sha(target) != new_hashes[name]:
                    raise ValueError(f"Study input changed while snapshotting: {name}")
                target.chmod(0o444)
                swarm_hashes[name] = new_hashes[name]
            now = time.time()
            by_name = {w["name"]: w for w in existing}
            used_slugs = {
                str(w.get("slug") or slugify(str(w.get("name") or ""), "worker"))
                for w in existing
            }
            added_records: list[dict[str, Any]] = []
            for member_spec, stage in validated:
                default_inputs = (
                    input_files
                    if input_files is not None
                    else swarm_record.get("input_files", [])
                )
                m_inputs = list(
                    dict.fromkeys(
                        member_spec.input_files
                        if member_spec.input_files is not None
                        else default_inputs
                    )
                )
                error = None
                if not member_spec.depends_on:
                    status = "queued"
                else:
                    dep_statuses = {dep: by_name[dep]["status"] for dep in member_spec.depends_on}
                    failed_dep = next(
                        (
                            (d, s)
                            for d, s in dep_statuses.items()
                            if s in SWARM_NON_SUCCESS_TERMINAL
                        ),
                        None,
                    )
                    if failed_dep:
                        status = "skipped"
                        error = (
                            f"Skipped because upstream dependency {failed_dep[0]!r} "
                            f"ended as {failed_dep[1]}"
                        )
                    elif all(s in SWARM_SUCCESS_STATES for s in dep_statuses.values()):
                        status = "queued"
                    else:
                        status = "waiting_deps"
                worker = self._make_worker_record(
                    swarm_id=swarm_id,
                    member_spec=member_spec,
                    stage=stage,
                    member_inputs=m_inputs,
                    input_hashes=swarm_hashes,
                    initial_status=status,
                    now=now,
                    error=error,
                    used_slugs=used_slugs,
                )
                put(self.root / "swarm_workers" / f"{worker['id']}.json", worker)
                by_name[worker["name"]] = worker
                added_records.append(worker)
            (swarm_dir / "control.json").unlink(missing_ok=True)
            swarm_record["input_hashes"] = swarm_hashes
            swarm_record["input_files"] = sorted(swarm_hashes)
            swarm_record["member_ids"] = list(swarm_record.get("member_ids", [])) + [
                w["id"] for w in added_records
            ]
            swarm_record["status"] = "running"
            swarm_record["finished_at"] = None
            swarm_record["updated_at"] = now
            put(swarm_dir / "swarm.json", swarm_record)
            names_text = ", ".join(f"@{w['name']} ({w['role']})" for w in added_records)
            append_board(
                swarm_dir,
                sender="leader",
                sender_role="coordinator",
                recipient="all",
                kind="brief",
                content=f"Added {len(added_records)} worker(s) to swarm: {names_text}."[:8000],
            )
        return self.swarm_status(swarm_id)

    def _swarm_status_single(
        self,
        swarm_id: str,
        *,
        include_board: bool = True,
        since_seq: int = 0,
        limit: int = 40,
        compact: bool = False,
    ) -> dict[str, Any]:
        swarm_dir = self._swarm_dir(swarm_id)
        record = _read_json_safe(swarm_dir / "swarm.json")
        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        proj = _project_single_swarm_readonly(
            self.root,
            swarm_dir,
            record,
            now=time.time(),
            board_limit=limit if include_board else 0,
            since_seq=since_seq,
            compact=compact,
        )
        proj["enabled"] = bool(limits["enabled"])
        proj["effective_max_workers"] = limits["max_workers"]
        proj["policy_cap"] = limits["policy_cap"]
        return proj

    def swarm_status(
        self,
        swarm_id: str | None = None,
        *,
        include_board: bool = True,
        since_seq: int = 0,
        limit: int = 40,
        compact: bool = False,
    ) -> dict[str, Any]:
        """Reconcile and return either one swarm or the full study swarm summary."""
        self.reconcile_swarms()
        if swarm_id is not None:
            return self._swarm_status_single(
                swarm_id,
                include_board=include_board,
                since_seq=since_seq,
                limit=limit,
                compact=compact,
            )
        return read_swarm_status(
            self.root,
            manifest=self.manifest,
            board_limit=limit if include_board else 0,
            compact=compact,
        )

    def swarm_post(
        self,
        swarm_id: str,
        message: str,
        *,
        recipient: str = "all",
        kind: str = "steering",
        steer_live: bool = True,
        sender: str = "leader",
        sender_role: str = "coordinator",
    ) -> dict[str, Any]:
        """Post to the shared locked swarm board and optionally steer live workers."""
        from .web.steering import MAX_STEER_CHARS, submit_worker_steering

        swarm_dir = self._swarm_dir(swarm_id)
        record = _read_json_safe(swarm_dir / "swarm.json")
        entry = append_board(
            swarm_dir,
            sender=sender,
            sender_role=sender_role,
            recipient=recipient,
            kind=kind,
            content=message,
        )
        steered: list[str] = []
        if steer_live and kind in {"steering", "message", "brief", "alert"}:
            target = str(recipient or "all").strip().lower()
            mentions = {m.lower() for m in extract_mentions(message)}
            sender_low = str(sender or "").strip().lower()
            prefix = f"[{str(sender)[:80]} -> @{str(recipient)[:80]}]: "
            max_body = max(1, MAX_STEER_CHARS - len(prefix))
            steer_body = entry["content"]
            if len(steer_body) > max_body:
                suffix = "... [truncated; read board.jsonl for full message]"
                keep = max(1, max_body - len(suffix))
                steer_body = steer_body[:keep].rstrip() + suffix
            steer_text = (prefix + steer_body)[:MAX_STEER_CHARS]
            for mid in record.get("member_ids", []):
                worker = _read_json_safe(self.root / "swarm_workers" / f"{mid}.json")
                if not worker or worker.get("status") != "running":
                    continue
                if not owned_alive(worker.get("process_identity")):
                    continue
                keys = {
                    str(worker.get("id", "")).lower(),
                    str(worker.get("name", "")).lower(),
                    str(worker.get("slug", "")).lower(),
                }
                if sender_low and sender_low in keys:
                    continue
                matched = target == "all" or target in keys or bool(mentions & keys)
                if not matched:
                    continue
                submit_worker_steering(
                    self.root / worker["worker_dir"],
                    steer_text,
                    sender=sender,
                    mode="steer",
                )
                steered.append(worker["id"])
        return {"message": entry, "steered_workers": steered}

    def swarm_read_board(
        self, swarm_id: str, *, since_seq: int = 0, limit: int = 40
    ) -> dict[str, Any]:
        """Read messages from a swarm's shared board with optional cursor pagination."""
        swarm_dir = self._swarm_dir(swarm_id)
        return {
            "swarm_id": swarm_id,
            "head_seq": board_head_seq(swarm_dir),
            "messages": read_board(swarm_dir, since_seq=since_seq, limit=limit),
        }

    def _cancel_worker_locked(
        self, worker: dict[str, Any], *, reason: str, actor: str
    ) -> bool:
        from .research_service import put

        if worker.get("status") not in SWARM_WORKER_ACTIVE:
            return False
        now = time.time()
        worker.update(
            cancel_requested=True,
            cancellation_reason=reason,
            stopped_by=actor,
            updated_at=now,
        )
        identity = worker.get("process_identity")
        worker_dir = self.root / worker["worker_dir"]
        if identity:
            if owned_alive(identity):
                sup_dir = worker_dir / "supervisor"
                if sup_dir.is_dir():
                    put(
                        sup_dir / "control.json",
                        {"command": "cancel", "reason": reason, "at": now},
                    )
                with suppress(ProcessLookupError):
                    os.kill(identity["pid"], signal.SIGTERM)
            else:
                stop_native(worker_dir)
                worker.update(
                    status="cancelled",
                    finished_at=now,
                    error=reason,
                    usage=_merge_usage(
                        worker.get("usage"),
                        recover_usage(worker_dir, role="swarm_worker"),
                    ),
                )
        else:
            worker.update(status="cancelled", finished_at=now, error=reason)
        put(self.root / "swarm_workers" / f"{worker['id']}.json", worker)
        return True

    def swarm_stop(
        self,
        *,
        swarm_id: str | None = None,
        worker_id: str | None = None,
        reason: str,
        actor: str = "leader",
    ) -> dict[str, Any]:
        """Stop one worker, one swarm, or all active swarms cleanly."""
        from .research_service import put

        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2400:
            raise ValueError("Provide a concise reason (1 to 2400 characters) to stop swarm work")
        cleaned_reason = reason.strip()
        if worker_id is not None:
            worker = self._find_worker(worker_id, swarm_id=swarm_id)
            target_swarm_id = worker["swarm_id"]
            with self.lock():
                current = self._read("swarm_workers", worker["id"])
                stopped = self._cancel_worker_locked(current, reason=cleaned_reason, actor=actor)
            if stopped:
                append_board(
                    self._swarm_dir(target_swarm_id),
                    sender=actor,
                    sender_role="coordinator",
                    recipient=worker["name"],
                    kind="alert",
                    content=f"Stop requested for @{worker['name']}: {cleaned_reason}",
                )
            self.reconcile_swarms()
            final = self._read("swarm_workers", worker["id"])
            return {
                "swarm_id": target_swarm_id,
                "worker_id": worker["id"],
                "stopped_workers": [worker["id"]] if stopped else [],
                "status": final["status"],
                "reason": cleaned_reason,
                "actor": actor,
            }
        if swarm_id is not None:
            swarm_dir = self._swarm_dir(swarm_id)
            stopped_ids: list[str] = []
            swarm_was_active = False
            with self.lock():
                swarm = _read_json_safe(swarm_dir / "swarm.json")
                member_ids = swarm.get("member_ids", [])
                for mid in member_ids:
                    path = self.root / "swarm_workers" / f"{mid}.json"
                    if not path.is_file():
                        continue
                    w = self._read("swarm_workers", mid)
                    if self._cancel_worker_locked(w, reason=cleaned_reason, actor=actor):
                        stopped_ids.append(mid)
                        swarm_was_active = True
                if swarm_was_active or (not member_ids and swarm.get("status") == "running"):
                    put(
                        swarm_dir / "control.json",
                        {
                            "command": "cancel",
                            "reason": cleaned_reason,
                            "actor": actor,
                            "at": time.time(),
                        },
                    )
                    swarm_was_active = True
            if swarm_was_active:
                append_board(
                    swarm_dir,
                    sender=actor,
                    sender_role="coordinator",
                    recipient="all",
                    kind="alert",
                    content=f"Swarm stop requested by {actor}: {cleaned_reason}",
                )
            self.reconcile_swarms()
            return {
                "stopped_swarms": [swarm_id] if swarm_was_active else [],
                "stopped_workers": stopped_ids,
                "reason": cleaned_reason,
                "actor": actor,
            }
        return self.cancel_swarms(cleaned_reason, actor=actor)

    def cancel_swarms(
        self, reason: str = "Cancelled", *, actor: str = "supervisor"
    ) -> dict[str, Any]:
        """Cancel all active swarms and workers in this study."""
        from .research_service import put

        cleaned_reason = str(reason or "Cancelled").strip()[:2400] or "Cancelled"
        swarms_root = self.root / "swarms"
        workers_root = self.root / "swarm_workers"
        if not swarms_root.is_dir() and not workers_root.is_dir():
            return {
                "stopped_swarms": [],
                "stopped_workers": [],
                "reason": cleaned_reason,
                "actor": actor,
            }
        stopped_swarms: list[str] = []
        stopped_workers: list[str] = []
        with self.lock():
            if swarms_root.is_dir():
                for swarm_json in sorted(swarms_root.glob("*/swarm.json")):
                    if swarm_json.is_symlink() or swarm_json.parent.is_symlink():
                        continue
                    swarm = _read_json_safe(swarm_json)
                    if not swarm or not swarm.get("id"):
                        continue
                    swarm_active = False
                    member_ids = swarm.get("member_ids", [])
                    for mid in member_ids:
                        if not (workers_root / f"{mid}.json").is_file():
                            continue
                        w = self._read("swarm_workers", mid)
                        if self._cancel_worker_locked(w, reason=cleaned_reason, actor=actor):
                            stopped_workers.append(mid)
                            swarm_active = True
                    if swarm_active or (not member_ids and swarm.get("status") == "running"):
                        put(
                            swarm_json.parent / "control.json",
                            {
                                "command": "cancel",
                                "reason": cleaned_reason,
                                "actor": actor,
                                "at": time.time(),
                            },
                        )
                        stopped_swarms.append(swarm["id"])
        for sid in stopped_swarms:
            with suppress(OSError, ValueError):
                append_board(
                    self._swarm_dir(sid),
                    sender=actor,
                    sender_role="coordinator",
                    recipient="all",
                    kind="alert",
                    content=f"Swarm cancelled by {actor}: {cleaned_reason}",
                )
        self.reconcile_swarms()
        return {
            "stopped_swarms": stopped_swarms,
            "stopped_workers": stopped_workers,
            "reason": cleaned_reason,
            "actor": actor,
        }

    def swarm_retry(
        self, swarm_id: str, worker_id: str, *, reason: str = "Retry swarm worker"
    ) -> dict[str, Any]:
        """Re-queue a finished/failed/cancelled swarm worker while preserving prior usage."""
        from .research_service import put

        self._check_swarm_admission()
        cleaned_reason = str(reason or "Retry swarm worker").strip()[:2400] or "Retry swarm worker"
        swarm_dir = self._swarm_dir(swarm_id)
        with self.lock():
            self._check_swarm_admission()
            worker = self._find_worker(worker_id, swarm_id=swarm_id)
            if worker["status"] in SWARM_WORKER_ACTIVE:
                raise ValueError("Stop the active swarm worker before retrying it")
            swarm_record = _read_json_safe(swarm_dir / "swarm.json")
            members = [
                self._read("swarm_workers", mid)
                for mid in swarm_record.get("member_ids", [])
                if (self.root / "swarm_workers" / f"{mid}.json").is_file()
            ]
            by_name = {m["name"]: m for m in members}
            dependents_by_name: dict[str, list[dict[str, Any]]] = {}
            for other in members:
                for dep_name in other.get("depends_on", []):
                    dependents_by_name.setdefault(dep_name, []).append(other)
            transitive_dependents: list[dict[str, Any]] = []
            seen_dep_ids: set[str] = set()
            dep_queue = list(dependents_by_name.get(worker["name"], []))
            while dep_queue:
                dep_worker = dep_queue.pop(0)
                if dep_worker["id"] in seen_dep_ids or dep_worker["id"] == worker["id"]:
                    continue
                seen_dep_ids.add(dep_worker["id"])
                transitive_dependents.append(dep_worker)
                dep_queue.extend(dependents_by_name.get(dep_worker["name"], []))
            running_dependents = [
                d["name"]
                for d in transitive_dependents
                if d["status"] == "running"
                or (d["status"] == "queued" and bool(d.get("process_identity")))
            ]
            if running_dependents:
                raise ValueError(
                    f"Cannot retry @{worker['name']}: dependent worker(s) still running: "
                    + ", ".join(sorted(running_dependents))
                )
            for dep_name in worker.get("depends_on", []):
                dep = by_name.get(dep_name)
                if not dep or dep["status"] in SWARM_NON_SUCCESS_TERMINAL:
                    raise ValueError(
                        f"Cannot retry @{worker['name']}: "
                        f"upstream dependency {dep_name!r} has not succeeded"
                    )
            now = time.time()
            prior_attempt_idx = int(worker.get("retry_count", 0))
            attempt_no = prior_attempt_idx + 1
            worker.setdefault("history", []).append(
                {
                    "attempt": attempt_no,
                    "status": worker["status"],
                    "error": worker.get("error"),
                    "returncode": worker.get("returncode"),
                    "finished_at": worker.get("finished_at"),
                }
            )
            worker.setdefault("usage_attempts", []).append(dict(worker.get("usage") or {}))
            _archive_worker_attempt_files(self.root / worker["worker_dir"], prior_attempt_idx)
            deps_done = all(
                by_name[d]["status"] in SWARM_SUCCESS_STATES for d in worker.get("depends_on", [])
            )
            worker.update(
                status="queued" if deps_done else "waiting_deps",
                retry_count=attempt_no,
                started_at=None,
                finished_at=None,
                updated_at=now,
                deadline=None,
                summary=None,
                error=None,
                returncode=None,
                cancel_requested=False,
                cancellation_reason=None,
                stopped_by=None,
                process_identity=None,
                result=None,
                deliverables=[],
                usage={},
                drain_notified=False,
            )
            (swarm_dir / "control.json").unlink(missing_ok=True)
            put(self.root / "swarm_workers" / f"{worker['id']}.json", worker)
            by_name[worker["name"]] = worker
            # Demote unlaunched queued transitive dependents back to waiting_deps.
            for other in transitive_dependents:
                if other["status"] != "queued":
                    continue
                prior_other_idx = int(other.get("retry_count") or 0)
                if other.get("usage"):
                    other.setdefault("usage_attempts", []).append(dict(other.get("usage") or {}))
                _archive_worker_attempt_files(self.root / other["worker_dir"], prior_other_idx)
                other.update(
                    status="waiting_deps",
                    started_at=None,
                    finished_at=None,
                    updated_at=now,
                    deadline=None,
                    summary=None,
                    error=None,
                    returncode=None,
                    cancel_requested=False,
                    cancellation_reason=None,
                    stopped_by=None,
                    process_identity=None,
                    result=None,
                    deliverables=[],
                    usage={},
                    drain_notified=False,
                )
                put(self.root / "swarm_workers" / f"{other['id']}.json", other)
                by_name[other["name"]] = other
            # Re-open downstream skipped workers that depended transitively on this worker.
            changed = True
            while changed:
                changed = False
                for other in transitive_dependents:
                    if other["status"] != "skipped":
                        continue
                    dep_states = [
                        by_name[d]["status"]
                        for d in other.get("depends_on", [])
                        if d in by_name
                    ]
                    if dep_states and not any(s in SWARM_NON_SUCCESS_TERMINAL for s in dep_states):
                        prior_other_idx = int(other.get("retry_count") or 0)
                        other.setdefault("usage_attempts", []).append(
                            dict(other.get("usage") or {})
                        )
                        _archive_worker_attempt_files(
                            self.root / other["worker_dir"], prior_other_idx
                        )
                        other.update(
                            status="waiting_deps",
                            retry_count=prior_other_idx + 1,
                            started_at=None,
                            finished_at=None,
                            updated_at=now,
                            deadline=None,
                            summary=None,
                            error=None,
                            returncode=None,
                            cancel_requested=False,
                            cancellation_reason=None,
                            stopped_by=None,
                            process_identity=None,
                            result=None,
                            deliverables=[],
                            usage={},
                            drain_notified=False,
                        )
                        put(self.root / "swarm_workers" / f"{other['id']}.json", other)
                        by_name[other["name"]] = other
                        changed = True
            swarm_record.update(status="running", finished_at=None, updated_at=now)
            put(swarm_dir / "swarm.json", swarm_record)
            worker_name = worker["name"]
        append_board(
            swarm_dir,
            sender="leader",
            sender_role="coordinator",
            recipient=worker_name,
            kind="brief",
            content=f"Retried @{worker_name} (attempt {attempt_no + 1}): {cleaned_reason}",
        )
        return self.swarm_status(swarm_id)

    def swarm_import(
        self,
        swarm_id: str,
        worker_id: str,
        artifact: str,
        destination: str,
        *,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Explicitly copy a SHA-256 verified swarm deliverable into the study workspace."""
        from .research_service import fingerprint, put

        self._swarm_dir(swarm_id)
        record = self._find_worker(worker_id, swarm_id=swarm_id)
        artifact_rel = relative_path(artifact).as_posix()
        artifacts_map = (record.get("result") or {}).get("artifacts") or {}
        info = artifacts_map.get(artifact_rel) or artifacts_map.get(artifact)
        if record["status"] not in {"succeeded", "completed", "blocked"} or info is None:
            raise ValueError("No validated swarm deliverable is available for import")
        source = self.root / "swarm_results" / swarm_id / record["id"] / relative_path(artifact_rel)
        if source.is_symlink() or not source.is_file() or sha(source) != info["sha256"]:
            raise ValueError("Swarm deliverable changed after handoff")
        dest_rel = _validate_import_destination(self, destination)
        target = self.work / dest_rel
        if target.exists() and not overwrite:
            raise FileExistsError(f"Destination {dest_rel.as_posix()} already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with regular_file(source) as reader, temp.open("wb") as writer:
                shutil.copyfileobj(reader, writer)
                writer.flush()
                os.fsync(writer.fileno())
            if sha(temp) != info["sha256"]:
                raise ValueError("Swarm deliverable changed while importing")
            if overwrite:
                os.replace(temp, target)
            else:
                os.link(temp, target)
                temp.unlink()
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        now = time.time()
        receipt_key = fingerprint(
            {
                "swarm_id": swarm_id,
                "worker_id": record["id"],
                "artifact": artifact_rel,
                "destination": dest_rel.as_posix(),
                "sha256": info["sha256"],
                "overwrite": bool(overwrite),
                "imported_at": now,
            }
        )[:20]
        receipt_id = f"{record['id']}-{receipt_key}"
        receipt = {
            "id": receipt_id,
            "swarm_id": swarm_id,
            "worker_id": record["id"],
            "worker_name": record["name"],
            "artifact": artifact_rel,
            "destination": dest_rel.as_posix(),
            "bytes": info["bytes"],
            "sha256": info["sha256"],
            "source_path": f"swarm_results/{swarm_id}/{record['id']}/{artifact_rel}",
            "imported_at": now,
            "overwrite": bool(overwrite),
            "scientific_status": "unreviewed",
        }
        folder = self.root / "swarm_imports"
        folder.mkdir(exist_ok=True)
        put(folder / f"{receipt_id}.json", receipt)
        return receipt

    def reconcile_swarms(self) -> dict[str, Any]:
        """Reap dead/expired swarm workers, advance DAG stages, and update swarm statuses."""
        from .research_service import put

        swarms_root = self.root / "swarms"
        workers_root = self.root / "swarm_workers"
        if not swarms_root.is_dir() and not workers_root.is_dir():
            return {"reconciled": 0, "skipped": 0, "unblocked": 0}
        reconciled = skipped = unblocked = 0
        with self.lock():
            if not swarms_root.is_dir():
                return {"reconciled": 0, "skipped": 0, "unblocked": 0}
            for swarm_json in sorted(swarms_root.glob("*/swarm.json")):
                if swarm_json.is_symlink() or swarm_json.parent.is_symlink():
                    continue
                swarm_dir = swarm_json.parent
                swarm = _read_json_safe(swarm_json)
                if not swarm or not swarm.get("id"):
                    continue
                workers = [
                    self._read("swarm_workers", mid)
                    for mid in swarm.get("member_ids", [])
                    if (workers_root / f"{mid}.json").is_file()
                ]
                now = time.time()
                for w in workers:
                    if w["status"] not in {"queued", "running"}:
                        continue
                    identity = w.get("process_identity")
                    lost = (bool(identity) and not owned_alive(identity)) or (
                        w["status"] == "running" and not identity
                    )
                    expired = (
                        not lost
                        and w.get("deadline") is not None
                        and now >= float(w["deadline"])
                        and (w["status"] == "running" or bool(identity))
                    )
                    if not (lost or expired):
                        continue
                    worker_dir = self.root / w["worker_dir"]
                    if expired and owned_alive(identity):
                        with suppress(ProcessLookupError):
                            os.kill(identity["pid"], signal.SIGKILL)
                    stop_native(worker_dir)
                    w.update(
                        status="cancelled"
                        if w.get("cancel_requested")
                        else "timed_out"
                        if expired
                        else "failed",
                        finished_at=now,
                        updated_at=now,
                        error=w.get("cancellation_reason") or "Swarm worker cancelled"
                        if w.get("cancel_requested")
                        else "Swarm worker deadline expired before a validated handoff"
                        if expired
                        else "Swarm worker exited without a validated handoff receipt",
                        usage=_merge_usage(
                            w.get("usage"), recover_usage(worker_dir, role="swarm_worker")
                        ),
                    )
                    put(workers_root / f"{w['id']}.json", w)
                    reconciled += 1
                by_name = {w["name"]: w for w in workers}
                swarm_cancelled = (swarm_dir / "control.json").is_file()
                if swarm_cancelled:
                    control = _read_json_safe(swarm_dir / "control.json")
                    cancel_reason = (
                        str(control.get("reason") or "").strip()
                        or "Swarm cancelled before worker launch"
                    )
                    cancel_actor = str(control.get("actor") or "").strip() or "supervisor"
                    for w in workers:
                        if (w["status"] == "queued" and not w.get("process_identity")) or (
                            w["status"] in {"queued", "running"}
                            and w.get("process_identity")
                            and not w.get("cancel_requested")
                        ):
                            self._cancel_worker_locked(
                                w, reason=cancel_reason, actor=cancel_actor
                            )
                            reconciled += 1
                progressed = True
                while progressed:
                    progressed = False
                    for w in workers:
                        if w["status"] != "waiting_deps":
                            continue
                        if swarm_cancelled:
                            w.update(
                                status="cancelled",
                                cancel_requested=True,
                                finished_at=now,
                                updated_at=now,
                                error="Swarm cancelled before dependencies completed",
                            )
                            put(workers_root / f"{w['id']}.json", w)
                            progressed = True
                            continue
                        deps = [by_name.get(d) for d in w.get("depends_on", [])]
                        failed_dep = next(
                            (d for d in deps if d and d["status"] in SWARM_NON_SUCCESS_TERMINAL),
                            None,
                        )
                        if failed_dep is not None:
                            w.update(
                                status="skipped",
                                finished_at=now,
                                updated_at=now,
                                error=(
                                    f"Skipped because upstream dependency {failed_dep['name']!r} "
                                    f"ended as {failed_dep['status']}"
                                ),
                            )
                            put(workers_root / f"{w['id']}.json", w)
                            skipped += 1
                            progressed = True
                        elif all(d and d["status"] in SWARM_SUCCESS_STATES for d in deps):
                            w.update(status="queued", updated_at=now)
                            put(workers_root / f"{w['id']}.json", w)
                            unblocked += 1
                            progressed = True
                statuses = [w["status"] for w in workers]
                saved = "cancelled" if swarm_cancelled else str(swarm.get("status", "running"))
                new_status = aggregate_swarm_status(statuses, saved_status=saved)
                if new_status != swarm.get("status") or (
                    new_status != "running" and swarm.get("finished_at") is None
                ):
                    swarm["status"] = new_status
                    swarm["updated_at"] = now
                    if new_status != "running" and swarm.get("finished_at") is None:
                        swarm["finished_at"] = now
                    put(swarm_json, swarm)
        return {"reconciled": reconciled, "skipped": skipped, "unblocked": unblocked}

    def dispatch_swarms(
        self, options: dict[str, Any], *, maximum: int | None = None
    ) -> list[dict[str, Any]]:
        """Launch ready queued swarm workers up to effective cap (None = uncapped, 0 = paused)."""
        from .mvp_launch import read_process_identity
        from .research_finalization import execution_deadline
        from .research_service import put

        self.reconcile_swarms()
        if self.campaign_closeout():
            self.cancel_swarms("Investigation finished", actor="supervisor")
            return []
        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        if not limits["enabled"]:
            return []
        policy_cap = limits["max_workers"]
        if policy_cap is None:
            global_cap = maximum
        elif maximum is None:
            global_cap = policy_cap
        else:
            global_cap = min(policy_cap, maximum)
        if global_cap is not None and global_cap <= 0:
            return []
        cooldown = provider_cooldown_remaining(self.root)
        if cooldown["fatal"] or cooldown["remaining_seconds"] > 0:
            return []
        swarms_root = self.root / "swarms"
        workers_root = self.root / "swarm_workers"
        if not swarms_root.is_dir() or not workers_root.is_dir():
            return []
        started: list[dict[str, Any]] = []
        sup_record_path = Path(
            options.get("supervisor_record") or (self.root / "operator_input" / "supervisor.json")
        )
        sup_identity_snapshot = _read_json_safe(sup_record_path) or None
        with self.lock():
            all_workers = self._all("swarm_workers")
            by_id = {w["id"]: w for w in all_workers}
            occupied_global = sum(
                1
                for w in all_workers
                if w["status"] in {"queued", "running"} and bool(w.get("process_identity"))
            )
            swarms = sorted(
                (
                    (p.parent, _read_json_safe(p))
                    for p in swarms_root.glob("*/swarm.json")
                    if not p.is_symlink() and not p.parent.is_symlink()
                ),
                key=lambda item: float(item[1].get("created_at") or 0.0),
            )
            for swarm_dir, swarm_record in swarms:
                if not swarm_record or not swarm_record.get("id"):
                    continue
                if (swarm_dir / "control.json").is_file():
                    continue
                swarm_cap = swarm_record.get("max_concurrent")
                s_workers = [
                    by_id[mid] for mid in swarm_record.get("member_ids", []) if mid in by_id
                ]
                by_name = {w["name"]: w for w in s_workers}
                occupied_swarm = sum(
                    1
                    for w in s_workers
                    if w["status"] in {"queued", "running"} and bool(w.get("process_identity"))
                )
                ready = sorted(
                    (
                        w
                        for w in s_workers
                        if w["status"] == "queued"
                        and not w.get("process_identity")
                        and not w.get("cancel_requested")
                    ),
                    key=lambda w: (
                        int(w.get("stage", 0)),
                        float(w.get("created_at") or 0.0),
                        w["id"],
                    ),
                )
                for w in ready:
                    if global_cap is not None and occupied_global >= global_cap:
                        return started
                    if swarm_cap is not None and occupied_swarm >= swarm_cap:
                        break
                    now = time.time()
                    cutoff = execution_deadline(self.manifest)
                    effective_cutoff = (
                        cutoff - 10.0
                        if (self.manifest.get("finalization_policy") and cutoff - now > 10.0)
                        else cutoff
                    )
                    worker_deadline = min(effective_cutoff, now + float(w["timeout_seconds"]))
                    if worker_deadline <= now:
                        w.update(
                            status="timed_out",
                            finished_at=now,
                            updated_at=now,
                            error="Compute deadline reached before launch",
                        )
                        put(workers_root / f"{w['id']}.json", w)
                        continue
                    try:
                        self._prepare_worker_workspace(swarm_record, w, by_name)
                    except (OSError, ValueError) as error:
                        w.update(status="failed", finished_at=now, updated_at=now, error=str(error))
                        put(workers_root / f"{w['id']}.json", w)
                        continue
                    worker_dir = self.root / w["worker_dir"]
                    launch_opts = dict(options)
                    for override_key in ("backend", "model", "reasoning_effort"):
                        if w.get(override_key) is not None:
                            launch_opts[override_key] = w[override_key]
                    launch_opts.setdefault("supervisor_record", str(sup_record_path))
                    if sup_identity_snapshot and "supervisor_identity" not in launch_opts:
                        launch_opts["supervisor_identity"] = sup_identity_snapshot
                    put(worker_dir / "launch.json", launch_opts)
                    w["deadline"] = worker_deadline
                    w["updated_at"] = now
                    put(workers_root / f"{w['id']}.json", w)
                    command = [
                        sys.executable,
                        "-m",
                        "conjecture_solver.research_swarm",
                        "--root",
                        str(self.root),
                        "--execute",
                        w["id"],
                    ]
                    with (worker_dir / "worker.log").open("a", encoding="utf-8") as log:
                        child = subprocess.Popen(
                            command,
                            stdout=log,
                            stderr=log,
                            stdin=subprocess.DEVNULL,
                            start_new_session=True,
                            env=dict(
                                os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])
                            ),
                        )
                    try:
                        identity = read_process_identity(child.pid, argv=command)
                        if identity is None:
                            raise RuntimeError("Cannot track swarm worker process identity")
                        w["process_identity"] = identity.model_dump(mode="json")
                        put(workers_root / f"{w['id']}.json", w)
                    except BaseException:
                        child.kill()
                        child.wait(timeout=5)
                        raise
                    threading.Thread(target=child.wait, daemon=True).start()
                    occupied_global += 1
                    occupied_swarm += 1
                    started.append(
                        {
                            "id": w["id"],
                            "swarm_id": swarm_record["id"],
                            "name": w["name"],
                            "role": w["role"],
                            "stage": w["stage"],
                        }
                    )
        return started

    def pending_swarm_work(self) -> bool:
        """Return True when any swarm worker is running or ready to dispatch/reconcile."""
        workers_root = self.root / "swarm_workers"
        if not workers_root.is_dir():
            return False
        workers = self._all("swarm_workers")
        if any(w.get("status") == "running" for w in workers):
            return True
        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        can_dispatch = bool(limits["enabled"]) and (
            limits["max_workers"] is None or int(limits["max_workers"]) > 0
        )
        if can_dispatch and any(w.get("status") == "queued" for w in workers):
            return True
        by_swarm: dict[str, dict[str, dict[str, Any]]] = {}
        for w in workers:
            by_swarm.setdefault(str(w.get("swarm_id") or ""), {})[w["name"]] = w
        for w in workers:
            if w.get("status") != "waiting_deps":
                continue
            swarm_map = by_swarm.get(str(w.get("swarm_id") or ""), {})
            deps = [swarm_map.get(dep) for dep in w.get("depends_on", [])]
            if deps and all(d and d.get("status") not in SWARM_WORKER_ACTIVE for d in deps):
                return True
        return False


def finish_swarm_worker(
    service: Any,
    member_id: str,
    returncode: int,
    *,
    timed_out: bool = False,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate explicit completion, freeze deliverables (0o444), and publish terminal state."""
    from .research_service import put

    with service.lock():
        record = service._read("swarm_workers", member_id)
        work = service.root / record["workspace"]
        swarm_id = record["swarm_id"]
        now = time.time()
        record.update(
            returncode=returncode,
            finished_at=now,
            updated_at=now,
            usage=_merge_usage(record.get("usage"), usage or {}),
        )
        try:
            if record.get("cancel_requested"):
                record["status"] = "cancelled"
                record["error"] = record.get("cancellation_reason") or "Swarm worker cancelled"
            elif timed_out:
                record["status"] = "timed_out"
                record["error"] = "Swarm worker deadline expired before a validated handoff"
            elif returncode:
                raise ValueError(f"Swarm worker process failed with exit code {returncode}")
            else:
                handoff = work / "HELPER_RESULT.json"
                with regular_file(handoff, maximum=65536) as stream:
                    result = HelperResult.model_validate_json(stream.read(65537))
                if (
                    record.get("context_sha256")
                    and sha(work / "CONTEXT.json") != record["context_sha256"]
                ):
                    raise ValueError("Swarm worker changed its frozen CONTEXT.json")
                for name, expected in record.get("input_hashes", {}).items():
                    if sha(work / "inputs" / relative_path(name)) != expected:
                        raise ValueError(f"Swarm worker changed frozen study input: {name}")
                for name, expected in record.get("upstream_input_hashes", {}).items():
                    if sha(work / "inputs" / relative_path(name)) != expected:
                        raise ValueError(f"Swarm worker changed frozen upstream input: {name}")
                cleaned_artifacts: list[str] = []
                saw_handoff_file = False
                for name in result.artifacts:
                    rel_path = relative_path(name)
                    if rel_path.as_posix() == "HELPER_RESULT.json":
                        saw_handoff_file = True
                        continue
                    cleaned_artifacts.append(output_path(name).as_posix())
                cleaned_artifacts = list(dict.fromkeys(cleaned_artifacts))
                if saw_handoff_file and not cleaned_artifacts:
                    raise ValueError(
                        "HELPER_RESULT.json is the handoff file, not a deliverable; "
                        "list real deliverable files in artifacts."
                    )
                declared_outputs = [relative_path(o).as_posix() for o in record["outputs"]]
                real_declared_outputs = [o for o in declared_outputs if o != "HELPER_RESULT.json"]
                required_outputs = (
                    real_declared_outputs if real_declared_outputs else declared_outputs
                )
                if result.status == "completed" and (
                    not cleaned_artifacts or not set(required_outputs) <= set(cleaned_artifacts)
                ):
                    raise ValueError("Completed swarm worker omitted required deliverables")
                if result.status == "blocked" and not result.unresolved:
                    raise ValueError("Blocked swarm handoff must explain what remains unresolved")
                artifacts: dict[str, dict[str, Any]] = {}
                for rel in cleaned_artifacts:
                    if rel in RESERVED_WORKER_OUTPUTS:
                        raise ValueError(f"Reserved worker file cannot be a deliverable: {rel}")
                    source = work / relative_path(rel)
                    if source.is_symlink() or not source.resolve().is_relative_to(work.resolve()):
                        raise ValueError(f"Swarm deliverable escapes its private workspace: {rel}")
                    if not source.is_file():
                        raise ValueError(
                            f"Swarm deliverable is missing or not a regular file: {rel}"
                        )
                    artifacts[rel] = {"bytes": source.stat().st_size}
                if (
                    sum(a["bytes"] for a in artifacts.values())
                    > service.storage_limits()["max_experiment_bytes"]
                ):
                    raise ValueError("Swarm deliverables exceed the experiment storage allowance")
                deliverables: list[dict[str, Any]] = []
                for rel, info in artifacts.items():
                    source = work / relative_path(rel)
                    digest = sha(source)
                    target = (
                        service.root / "swarm_results" / swarm_id / member_id / relative_path(rel)
                    )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        _make_writable(target)
                    with regular_file(source) as reader, target.open("wb") as writer:
                        shutil.copyfileobj(reader, writer)
                        writer.flush()
                        os.fsync(writer.fileno())
                    if sha(target) != digest:
                        raise ValueError(f"Swarm deliverable changed during handoff: {rel}")
                    target.chmod(0o444)
                    rel_result_path = f"swarm_results/{swarm_id}/{member_id}/{rel}"
                    info["sha256"] = digest
                    info["path"] = rel_result_path
                    deliverables.append(
                        {
                            "name": rel,
                            "path": rel_result_path,
                            "bytes": info["bytes"],
                            "sha256": digest,
                        }
                    )
                record.update(
                    status="succeeded" if result.status == "completed" else "blocked",
                    summary=result.summary,
                    result=dict(result.model_dump(), artifacts=artifacts),
                    deliverables=deliverables,
                    error=None,
                )
        except (OSError, ValueError) as error:
            record.update(status="failed", error=str(error))
        put(service.root / "swarm_workers" / f"{member_id}.json", record)
        final_status = record["status"]
        summary_text = record.get("summary") or record.get("error") or final_status
        attachments = [d["path"] for d in record.get("deliverables", [])]
        worker_name = record["name"]
        worker_role = record.get("role", "worker")
    with suppress(OSError, ValueError):
        append_board(
            service._swarm_dir(swarm_id),
            sender=worker_name,
            sender_role=worker_role,
            recipient="all",
            kind="handoff" if final_status == "succeeded" else "alert",
            content=(
                f"Worker @{worker_name} finished with status={final_status}: "
                f"{str(summary_text)[:1200]}"
            ),
            attachments=attachments,
        )
    service.reconcile_swarms()
    return service._read("swarm_workers", member_id)


def _build_worker_prompt(
    swarm: dict[str, Any],
    record: dict[str, Any],
    workspace: Path,
    board_messages: list[dict[str, Any]],
) -> str:
    from .agent_skills import skill_context

    remaining = max(0.0, float(record["deadline"]) - time.time())
    parts = [
        f"You are swarm worker @{record['name']} "
        f"(role: {record['role']}, stage: {record['stage']}) "
        f"in autonomous research swarm '{swarm.get('title', 'Research swarm')}' "
        f"(strategy: {swarm.get('strategy', 'parallel_explore')}).",
    ]
    if swarm.get("objective"):
        parts.append(f"Swarm objective: {swarm['objective']}")
    parts.extend(
        [
            "Read CONTEXT.json, SWARM_GUIDE.md, and frozen files under inputs/ "
            "(including inputs/upstream/ if present).",
            f"Your assignment: {record['task']}",
            f"Completion criteria: {record['completion_criteria']}",
            f"Required deliverables: {json.dumps(record['outputs'])}",
            f"Work only inside {workspace}. Preserve inputs/ and CONTEXT.json (0o444 frozen).",
            "Never edit the parent study's research/ directory or RESULTS.md.",
            "Do not spawn sub-swarms, subagents, or detached background daemons.",
            "Use `from swarm_lab import lab` for exploratory lab.run/analyze, "
            "read-only study inspection, and shared board coordination "
            "(lab.read_board / lab.post_board).",
        ]
    )
    if board_messages:
        board_lines = [
            f"#{m.get('seq', '?')} [{m.get('sender', '?')} -> @{m.get('recipient', 'all')}] "
            f"({m.get('kind', 'message')}): {str(m.get('content', ''))[:400]}"
            for m in board_messages[-10:]
        ]
        parts.append("Recent swarm board messages:\n" + "\n".join(board_lines))
    skills = skill_context()
    if skills:
        parts.append(skills)
    parts.extend(
        [
            "Before exiting, write HELPER_RESULT.json matching this exact JSON schema:\n"
            + json.dumps(HelperResult.model_json_schema()),
            "List ONLY your new deliverable files in `outputs` and "
            "`HELPER_RESULT.json['artifacts']` — do NOT list `HELPER_RESULT.json` or "
            "`inputs/...`.",
            "Use status='completed' only when required deliverables exist and criteria are met; "
            "otherwise use status='blocked' and explain unresolved obstacles.",
            f"Time remaining: {remaining:.0f} seconds.",
        ]
    )
    return "\n\n".join(parts)


def _sleep_bounded(until: float, boundary_fn: Any) -> None:
    while time.time() < until and not boundary_fn():
        time.sleep(min(0.2, max(0.0, until - time.time())))


def _make_swarm_runner(
    *,
    service: Any,
    member_id: str,
    record: dict[str, Any],
    swarm_dir: Path,
    worker_dir: Path,
    supervisor_dir: Path,
    options: dict[str, Any],
) -> Any:
    from .agent_supervisor import AgentSupervisor
    from .web.steering import has_pending_steering

    opts = dict(options)
    parent_control = opts.pop("parent_control", None)
    supervisor_record = opts.pop(
        "supervisor_record", str(service.root / "operator_input" / "supervisor.json")
    )
    supervisor_identity = opts.pop("supervisor_identity", None)
    opts.pop("supervisor_boot_id", None)
    opts.pop("supervisor_run_id", None)
    opts.pop("supervisor_process_identity", None)
    sup_record_path = Path(supervisor_record) if supervisor_record else None
    worker_receipt_path = service.root / "swarm_workers" / f"{member_id}.json"

    args = argparse.Namespace(
        **opts,
        campaign=service.root,
        state_dir=supervisor_dir,
        workflow="frontier",
        interactive_activity=True,
        wall_seconds=record["timeout_seconds"],
        turn_seconds=record["timeout_seconds"],
    )

    class SwarmWorkerRunner(AgentSupervisor):
        def boundary(self):
            if parent_control and Path(parent_control).is_file():
                control = _read_json_safe(Path(parent_control))
                if control.get("command") in {"pause", "cancel"}:
                    self.cancelled = True
            if (
                isinstance(supervisor_identity, dict)
                and supervisor_identity.get("pid")
                and supervisor_identity.get("starttime") not in {None, "unavailable"}
            ):
                if not owned_alive(supervisor_identity):
                    self.cancelled = True
            elif not supervisor_alive(sup_record_path):
                self.cancelled = True
            swarm_control = _read_json_safe(swarm_dir / "control.json")
            if swarm_control.get("command") == "cancel":
                self.cancelled = True
            current = _read_json_safe(worker_receipt_path)
            if current.get("cancel_requested"):
                self.cancelled = True
            return super().boundary()

        def steering_requested(self) -> bool:
            return has_pending_steering(worker_dir)

    runner = SwarmWorkerRunner(args)
    runner.state["deadline"] = record["deadline"]
    runner.record_review_identity = True
    return runner


def execute_swarm_worker(root: Path, member_id: str) -> None:
    """Execute one queued autonomous swarm worker with multi-turn steering and retry."""
    from .research_service import ResearchService, put
    from .web.steering import consume_pending_steering, format_steering_injection

    service = ResearchService(root)
    with service.lock():
        record = service._read("swarm_workers", member_id)
        if record["status"] != "queued" or record.get("cancel_requested"):
            return
        identity = record.get("process_identity")
        if not identity or identity["pid"] != os.getpid() or not owned_alive(identity):
            return
        now = time.time()
        record.update(status="running", started_at=now, updated_at=now)
        put(service.root / "swarm_workers" / f"{member_id}.json", record)

    swarm_dir = service.root / "swarms" / record["swarm_id"]
    swarm = _read_json_safe(swarm_dir / "swarm.json")
    worker_dir = service.root / record["worker_dir"]
    workspace = service.root / record["workspace"]
    supervisor_dir = worker_dir / "supervisor"
    supervisor_dir.mkdir(parents=True, exist_ok=True)
    research_link = supervisor_dir / "research"
    if not research_link.exists() and not research_link.is_symlink():
        research_link.symlink_to(workspace.resolve(), target_is_directory=True)

    options = _read_json_safe(worker_dir / "launch.json")
    runner = _make_swarm_runner(
        service=service,
        member_id=member_id,
        record=record,
        swarm_dir=swarm_dir,
        worker_dir=worker_dir,
        supervisor_dir=supervisor_dir,
        options=options,
    )
    signal.signal(signal.SIGTERM, lambda *_: setattr(runner, "cancelled", True))

    initial_board = read_board(swarm_dir, limit=20)
    last_board_seq = max((int(m.get("seq", 0)) for m in initial_board), default=0)
    current_prompt = _build_worker_prompt(swarm, record, workspace, initial_board)

    turn_index = 0
    steering_rounds = 0
    provider_attempts = 0
    returncode = 1
    timed_out = False
    deadline = float(record["deadline"])

    try:
        while True:
            cooldown = provider_cooldown_remaining(service.root)
            if cooldown["fatal"]:
                returncode = 1
                break
            if cooldown["remaining_seconds"] > 0:
                _sleep_bounded(min(deadline, cooldown["retry_after"]), runner.boundary)
            reason = runner.boundary()
            if reason:
                if reason == "budget_exhausted":
                    timed_out = True
                    returncode = 124
                break
            turn_index += 1
            turn_dir = supervisor_dir / f"turn-{turn_index:05d}"
            turn_dir.mkdir(parents=True, exist_ok=True)
            try:
                returncode = runner.launch(turn_dir, current_prompt)
                provider_attempts = 0
            except ProviderFailure as error:
                provider_attempts += 1
                returncode = error.returncode if error.returncode is not None else 1
                if not error.retryable:
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=0.0,
                        category=error.category,
                        source=f"swarm:{member_id}",
                    )
                    break
                delay = jittered_retry_delay(provider_attempts, retry_after=error.retry_after)
                if error.rate_limited or error.category == "rate_limit":
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=delay,
                        category="rate_limit",
                        source=f"swarm:{member_id}",
                    )
                if provider_attempts >= 3 or runner.boundary() or time.time() >= deadline:
                    break
                shared = provider_cooldown_remaining(service.root)
                wait_until = min(deadline, max(time.time() + delay, shared["retry_after"]))
                _sleep_bounded(wait_until, runner.boundary)
                continue

            reason = runner.boundary()
            if reason:
                if reason == "budget_exhausted":
                    timed_out = True
                break
            steers = consume_pending_steering(worker_dir)
            if steers and steering_rounds < MAX_STEERING_ROUNDS and time.time() < deadline:
                steering_rounds += 1
                newer = read_board(swarm_dir, since_seq=last_board_seq, limit=16)
                if newer:
                    last_board_seq = max(last_board_seq, max(int(m.get("seq", 0)) for m in newer))
                board_tail = ""
                if newer:
                    lines = [
                        f"#{m.get('seq', '?')} "
                        f"[{m.get('sender', '?')} -> @{m.get('recipient', 'all')}]: "
                        f"{str(m.get('content', ''))[:400]}"
                        for m in newer
                    ]
                    board_tail = "\n\nNew swarm board messages:\n" + "\n".join(lines)
                current_prompt = (
                    format_steering_injection(steers)
                    + board_tail
                    + "\n\nContinue working in your workspace, update deliverables as needed, "
                    "and write valid HELPER_RESULT.json before exiting. "
                    f"Time remaining: {max(0.0, deadline - time.time()):.0f} seconds."
                )
                continue
            break
    finally:
        stop_native(worker_dir)
        if runner.cancelled:
            with service.lock():
                current = service._read("swarm_workers", member_id)
                current["cancel_requested"] = True
                put(service.root / "swarm_workers" / f"{member_id}.json", current)
        finish_swarm_worker(
            service,
            member_id,
            returncode,
            timed_out=timed_out or returncode == 124 or time.time() >= deadline,
            usage={k: v for k, v in runner.state.items() if k.startswith("usage_")},
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute one queued autonomous swarm worker.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--execute", required=True)
    arguments = parser.parse_args()
    execute_swarm_worker(arguments.root, arguments.execute)


if __name__ == "__main__":
    main()
