"""Swarm lifecycle control operations: spawn, add, status, board, stop, retry, import."""

from __future__ import annotations

import os
import shutil
import signal
import uuid
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .provider_retry import provider_cooldown_remaining
from .research_helper_models import relative_path
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import recover_usage, regular_file
from .research_storage import dispatch_put as put
from .research_storage import fingerprint
from .research_swarm_common import (
    _SWARM_ID_RE,
    _WORKER_ID_RE,
    SWARM_WORKER_ACTIVE,
    _archive_worker_attempt_files,
    _effective_swarm_limits,
    _merge_usage,
    _min_compute_admission_seconds,
    _owned_alive,
    _read_json_safe,
    _stop_native,
    _swarm_time,
    _unique_member_slug,
    _validate_import_destination,
)
from .research_swarm_projection import _project_single_swarm_readonly, read_swarm_status
from .swarm_core import (
    SWARM_NON_SUCCESS_TERMINAL,
    SWARM_SUCCESS_STATES,
    append_board,
    extract_mentions,
    read_board_with_head,
    slugify,
    validate_added_member,
    validate_swarm_spec,
)

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost as _SwarmControlBase
else:
    _SwarmControlBase = object


class SwarmControlMixin(_SwarmControlBase):
    """Control-plane swarm operations mixed into ResearchService via SwarmService."""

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
        if cutoff - float(_swarm_time().time()) < _min_compute_admission_seconds():
            raise ValueError(
                "Insufficient compute time remaining before report deadline to spawn swarm work"
            )
        cooldown = provider_cooldown_remaining(self.root)
        if cooldown["fatal"]:
            raise ValueError(
                f"Provider {cooldown['category'] or 'fatal'} failure halted new swarm spawns"
            )
        return limits

    def _expand_study_inputs(self, names: list[str]) -> list[str]:
        from .path_safety import resolve_contained_path

        expanded: list[str] = []
        work_resolved = self.work.resolve()
        for raw in names:
            rel = relative_path(raw).as_posix()
            candidate = resolve_contained_path(
                self.work, rel, allow_root=False, allow_symlinks=False
            )
            if candidate.is_dir():
                found: list[str] = []
                for item in sorted(candidate.rglob("*")):
                    if not item.is_file() or item.is_symlink():
                        continue
                    rel_item = item.resolve().relative_to(work_resolved)
                    if (
                        "__pycache__" in rel_item.parts
                        or item.suffix == ".pyc"
                        or any(part.startswith(".") for part in rel_item.parts)
                    ):
                        continue
                    found.append(rel_item.as_posix())
                if not found:
                    raise ValueError(f"Swarm input directory contains no regular files: {raw!r}")
                expanded.extend(found)
            else:
                expanded.append(raw)
        return list(dict.fromkeys(expanded))

    def _collect_study_inputs(
        self, names: list[str]
    ) -> tuple[dict[str, Path], dict[str, str]]:
        unique = self._expand_study_inputs(list(dict.fromkeys(names)))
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
            **({"skills": list(member_spec.skills)} if member_spec.skills else {}),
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
        expanded_shared_inputs = self._expand_study_inputs(list(input_files or []))
        member_expanded: dict[str, list[str]] = {}
        all_inputs: list[str] = list(expanded_shared_inputs)
        for member in spec.members:
            if member.input_files is not None:
                m_exp = self._expand_study_inputs(list(member.input_files))
                member_expanded[member.name] = m_exp
                all_inputs.extend(m_exp)
            else:
                member_expanded[member.name] = list(expanded_shared_inputs)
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
            now = float(_swarm_time().time())
            worker_records: list[dict[str, Any]] = []
            used_slugs: set[str] = set()
            for member in spec.members:
                m_inputs = list(dict.fromkeys(member_expanded[member.name]))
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

    swarm_launch = swarm_spawn

    def swarm_add(
        self,
        swarm_id: str,
        member: dict[str, Any] | None = None,
        *,
        members: list[dict[str, Any]] | None = None,
        input_files: list[str] | None = None,
    ) -> dict[str, Any]:
        """Dynamically add one or more members to an existing swarm (no member cap)."""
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
        expanded_shared_add = (
            self._expand_study_inputs(list(input_files)) if input_files is not None else None
        )
        extra_inputs: list[str] = list(expanded_shared_add or [])
        for item in raw_list:
            if "timeout_seconds" not in item:
                item["timeout_seconds"] = default_timeout
            if item.get("input_files"):
                item["input_files"] = self._expand_study_inputs(list(item["input_files"]))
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
            now = float(_swarm_time().time())
            by_name = {w["name"]: w for w in existing}
            used_slugs = {
                str(w.get("slug") or slugify(str(w.get("name") or ""), "worker"))
                for w in existing
            }
            added_records: list[dict[str, Any]] = []
            for member_spec, stage in validated:
                default_inputs = (
                    expanded_shared_add
                    if expanded_shared_add is not None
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
            now=float(_swarm_time().time()),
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
                if not _owned_alive(worker.get("process_identity")):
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
        head_seq, messages = read_board_with_head(swarm_dir, since_seq=since_seq, limit=limit)
        return {
            "swarm_id": swarm_id,
            "head_seq": head_seq,
            "messages": messages,
        }

    def _cancel_worker_locked(
        self, worker: dict[str, Any], *, reason: str, actor: str
    ) -> bool:
        if worker.get("status") not in SWARM_WORKER_ACTIVE:
            return False
        now = float(_swarm_time().time())
        worker.update(
            cancel_requested=True,
            cancellation_reason=reason,
            stopped_by=actor,
            updated_at=now,
        )
        identity = worker.get("process_identity")
        worker_dir = self.root / worker["worker_dir"]
        if identity:
            if _owned_alive(identity):
                sup_dir = worker_dir / "supervisor"
                if sup_dir.is_dir():
                    put(
                        sup_dir / "control.json",
                        {"command": "cancel", "reason": reason, "at": now},
                    )
                with suppress(ProcessLookupError):
                    os.kill(identity["pid"], signal.SIGTERM)
            else:
                _stop_native(worker_dir)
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
                            "at": float(_swarm_time().time()),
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
                                "at": float(_swarm_time().time()),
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
            now = float(_swarm_time().time())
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
        now = float(_swarm_time().time())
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

    def swarm_wait(
        self,
        swarm_id: str,
        *,
        timeout: float | None = None,
        poll_seconds: float = 1.0,
        include_board: bool = True,
    ) -> dict[str, Any]:
        """Synchronously wait for a swarm to reach a terminal state without burning turns."""
        self._swarm_dir(swarm_id)
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive number of seconds or None")
        step = max(0.05, min(5.0, float(poll_seconds)))
        clock = _swarm_time()
        started = float(clock.time())
        study_deadline = float(self.manifest.get("deadline") or (started + 3600.0))
        wait_until = (
            min(study_deadline - 2.0, started + float(timeout))
            if timeout is not None
            else study_deadline - 2.0
        )
        control_path = self.root / "supervisor" / "control.json"
        reconcile = getattr(self, "reconcile_swarms", None)
        while True:
            if callable(reconcile):
                reconcile()
            snapshot = self.swarm_status(swarm_id, include_board=include_board)
            if snapshot.get("status") != "running":
                return snapshot | {"timed_out": False}
            if control_path.is_file():
                ctrl = _read_json_safe(control_path)
                if ctrl.get("command") in {"pause", "cancel"}:
                    return snapshot | {"timed_out": False, "control_stopped": True}
            now = float(clock.time())
            if now >= wait_until:
                return snapshot | {"timed_out": True}
            clock.sleep(min(step, max(0.01, wait_until - now)))
