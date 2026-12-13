"""Hosted project files, simulation records, citations, and verified artifacts."""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..research_service import sha
from .native import OUTPUTS
from .store import TERMINAL
from .workspace_policy import _UNSET

_SHA_CACHE_LOCK = threading.Lock()
_MAX_SHA_CACHE = 1024
_SHA_CACHE: OrderedDict[tuple[str, int, int, int], str] = OrderedDict()
_MAX_SIMULATIONS_CACHE = 256
_MAX_TIMELINE_EVENTS = 50
_MAX_RECENT_ACTIONS = 5
_MAX_LIVE_NON_PREVIEW_SCAN = 100

_TOOL_STARTED_LABELS: dict[str, str] = {
    "read_file": "Reading file",
    "write_file": "Editing file",
    "edit_file": "Editing file",
    "list_files": "Inspecting folder",
    "inspect_project": "Inspecting project",
    "inspect_study": "Inspecting study",
    "knowledge_search": "Searching knowledge",
    "knowledge_read": "Reading knowledge",
    "list_native_tools": "Checking installed tools",
    "run_command": "Running command",
    "simulate": "Launching simulation",
    "simulate_native": "Launching simulation",
    "prepare_study": "Preparing study brief",
    "submit_review": "Independent review",
}

_TOOL_FINISHED_LABELS: dict[str, str] = {
    "read_file": "Read file",
    "write_file": "Edited file",
    "edit_file": "Edited file",
    "list_files": "Inspected folder",
    "inspect_project": "Inspected project",
    "inspect_study": "Inspected study",
    "knowledge_search": "Searched knowledge",
    "knowledge_read": "Read knowledge",
    "list_native_tools": "Checked installed tools",
    "run_command": "Command completed",
    "simulate": "Simulation completed",
    "simulate_native": "Simulation completed",
    "prepare_study": "Study brief prepared",
    "submit_review": "Independent review",
}

_STATIC_EVENT_LABELS: dict[str, str] = {
    "queued": "Waiting in queue",
    "started": "Starting run",
    "thinking": "Thinking",
    "preview": "Writing a response",
    "provider_wait": "Waiting for model capacity",
    "provider_error": "Reconnecting to the model",
    "provider_fallback": "Switched to backup model",
    "review": "Independent review",
    "review_incomplete": "Independent review",
    "usage": "Response received",
    "brief_prepared": "Study brief prepared",
    "knowledge_read": "Read knowledge",
    "cancel_requested": "Stopping run",
}


def _stream_revision(
    job_id: str | None, status: str | None, last_event_id: int, preview_len: int
) -> str:
    raw = f"{job_id or ''}|{status or ''}|{last_event_id}|{preview_len}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def _decode_event_row(row: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(row["body"])
    except (TypeError, ValueError):
        parsed = {}
    body = parsed if isinstance(parsed, dict) else {}
    return {**body, "id": row["id"], "created": row["created"], "kind": row["kind"]}


def _format_wait_detail(event: dict[str, Any]) -> str:
    message = str(event.get("message") or "").strip()
    seconds = event.get("seconds")
    secs_text = ""
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
        secs = max(0.0, float(seconds))
        secs_text = f"{int(secs)}s" if secs.is_integer() else f"{secs:.1f}s"
    if message and secs_text:
        return f"{message} ({secs_text})"[:300]
    if message:
        return message[:300]
    if secs_text:
        return f"Retrying in {secs_text}"
    return "Waiting for shared model capacity"


def _cached_sha(path: Path) -> str:
    try:
        st = path.stat()
        key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return sha(path)
    with _SHA_CACHE_LOCK:
        cached = _SHA_CACHE.get(key)
        if cached is not None:
            _SHA_CACHE.move_to_end(key)
            return cached
    value = sha(path)
    with _SHA_CACHE_LOCK:
        _SHA_CACHE[key] = value
        _SHA_CACHE.move_to_end(key)
        while len(_SHA_CACHE) > _MAX_SHA_CACHE:
            _SHA_CACHE.popitem(last=False)
    return value


def _copy_sim_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row | {"files": [dict(f) for f in row["files"]], "inputs": list(row["inputs"])}
        for row in rows
    ]


def _describe_tool_event(
    kind: str, event: dict[str, Any], pending_tools: dict[str, str]
) -> dict[str, Any]:
    tool = str(event.get("tool") or event.get("name") or "").strip()
    lower = tool.lower()
    if kind == "tool_started":
        detail = str(event.get("detail") or event.get("message") or "").strip()[:300]
        if tool:
            pending_tools[tool] = detail
        label = _TOOL_STARTED_LABELS.get(lower) or (f"Using {tool}" if tool else "Using a tool")
        return {
            "label": label,
            "detail": detail,
            "status": "running",
            "timeline_type": "tool",
            "in_recent": True,
            "in_timeline": True,
        }
    ok = event.get("ok", True) is not False
    inherited = pending_tools.pop(tool, "") if tool else ""
    detail = str(event.get("detail") or event.get("message") or inherited).strip()[:300]
    if ok:
        label = _TOOL_FINISHED_LABELS.get(lower) or (
            f"Completed {tool}" if tool else "Tool completed"
        )
    elif lower == "run_command":
        label = "Command failed"
    elif lower in {"simulate", "simulate_native"}:
        label = "Simulation failed"
    elif lower in _TOOL_FINISHED_LABELS:
        label = f"{_TOOL_FINISHED_LABELS[lower]} failed"
    else:
        label = f"{tool} failed" if tool else "Tool failed"
    return {
        "label": label,
        "detail": detail,
        "status": "completed" if ok else "failed",
        "timeline_type": "observation",
        "in_recent": True,
        "in_timeline": True,
    }


def _describe_live_event(
    event: dict[str, Any], pending_tools: dict[str, str]
) -> dict[str, Any] | None:
    kind = event.get("kind")
    if not isinstance(kind, str):
        return None
    if kind in {"tool_started", "tool_finished"}:
        return _describe_tool_event(kind, event, pending_tools)
    if kind in {"experiment_started", "experiment_finished", "experiment_failed"}:
        is_cmd = event.get("execution_kind") == "command"
        detail = str(
            event.get("name")
            or event.get("tool")
            or event.get("message")
            or event.get("experiment")
            or ""
        ).strip()[:300]
        if kind == "experiment_started":
            return {
                "label": "Command running" if is_cmd else "Simulation running",
                "detail": detail,
                "status": "running",
                "timeline_type": "tool",
                "in_recent": True,
                "in_timeline": True,
            }
        failed = kind == "experiment_failed" or event.get("status") in {
            "failed",
            "command_failed",
            "error",
        }
        return {
            "label": (
                ("Command failed" if failed else "Command completed")
                if is_cmd
                else ("Simulation failed" if failed else "Simulation completed")
            ),
            "detail": detail,
            "status": "failed" if failed else "completed",
            "timeline_type": "observation",
            "in_recent": True,
            "in_timeline": True,
        }
    if kind == "knowledge_read":
        detail = str(
            event.get("title") or event.get("location") or event.get("message") or ""
        ).strip()[:300]
        return {
            "label": _STATIC_EVENT_LABELS[kind],
            "detail": detail,
            "status": "completed",
            "timeline_type": "tool",
            "in_recent": True,
            "in_timeline": True,
        }
    if kind == "provider_wait":
        return {
            "label": _STATIC_EVENT_LABELS[kind],
            "detail": _format_wait_detail(event),
            "status": "waiting",
            "timeline_type": "activity",
            "in_recent": True,
            "in_timeline": True,
        }
    if kind in {"provider_error", "brief_prepared", "review", "review_incomplete"}:
        verdict = event.get("verdict")
        decision = verdict.get("decision", "") if isinstance(verdict, dict) else ""
        detail = str(event.get("message") or decision or "").strip()[:300]
        return {
            "label": _STATIC_EVENT_LABELS[kind],
            "detail": detail,
            "status": "waiting" if kind == "provider_error" else "recorded",
            "timeline_type": "activity",
            "in_recent": True,
            "in_timeline": True,
        }
    if kind in {"thinking", "usage"}:
        return {
            "label": _STATIC_EVENT_LABELS[kind],
            "detail": str(event.get("message") or "").strip()[:300],
            "status": "running" if kind == "thinking" else "recorded",
            "timeline_type": None,
            "in_recent": True,
            "in_timeline": False,
        }
    if kind in {"queued", "started", "cancel_requested"}:
        return {
            "label": _STATIC_EVENT_LABELS[kind],
            "detail": str(event.get("message") or "").strip()[:300],
            "status": "waiting" if kind == "queued" else "running",
            "timeline_type": None,
            "in_recent": False,
            "in_timeline": False,
        }
    return None


def _project_live_events(
    job: dict[str, Any],
    latest_event: dict[str, Any] | None,
    latest_preview: dict[str, Any] | None,
    non_preview_events: list[dict[str, Any]],
    *,
    default_detail: str = "",
) -> dict[str, Any]:
    pending_tools: dict[str, str] = {}
    recent: list[dict[str, str]] = []
    timeline: list[dict[str, Any]] = []
    last_step_id = -1
    last_step: dict[str, str] | None = None
    for event in non_preview_events:
        desc = _describe_live_event(event, pending_tools)
        if desc is None:
            continue
        event_id = int(event.get("id") or 0)
        if event_id >= last_step_id:
            last_step_id = event_id
            last_step = {"label": desc["label"], "detail": desc["detail"]}
        if desc["in_recent"]:
            recent.append(
                {
                    "label": desc["label"],
                    "status": desc["status"],
                    "detail": desc["detail"],
                }
            )
        if desc["in_timeline"]:
            entry: dict[str, Any] = {
                "id": event_id,
                "type": desc["timeline_type"],
                "label": desc["label"],
                "detail": desc["detail"],
                "status": desc["status"],
                "created": event.get("created"),
            }
            summary_text = f"{desc['label']}: {desc['detail']}" if desc["detail"] else desc["label"]
            if desc["timeline_type"] == "tool":
                entry["name"] = summary_text
            elif desc["timeline_type"] == "observation":
                entry["text"] = summary_text
            timeline.append(entry)

    raw_preview = latest_preview.get("text") if latest_preview is not None else ""
    preview = raw_preview if isinstance(raw_preview, str) else ""
    preview_id = int(latest_preview.get("id") or 0) if latest_preview is not None else -1

    is_running = job.get("status") in {"queued", "running"}
    if not is_running:
        activity: dict[str, Any] | None = None
    else:
        preview_is_latest = bool(
            preview
            and latest_preview is not None
            and (
                preview_id > last_step_id
                or (preview_id == last_step_id and latest_event is latest_preview)
            )
        )
        if preview_is_latest:
            act_label = _STATIC_EVENT_LABELS["preview"]
            act_detail = default_detail
        elif last_step is not None:
            act_label = last_step["label"]
            act_detail = last_step["detail"] or default_detail
        elif job.get("status") == "running":
            act_label = _STATIC_EVENT_LABELS["started"]
            act_detail = default_detail
        else:
            act_label = _STATIC_EVENT_LABELS["queued"]
            act_detail = default_detail
        activity = {
            "label": act_label,
            "detail": act_detail,
            "recent_actions": recent[-_MAX_RECENT_ACTIONS:],
        }

    last_event_id = int(latest_event.get("id") or 0) if latest_event is not None else 0
    last_activity_at = (
        latest_event["created"]
        if latest_event is not None and latest_event.get("created") is not None
        else job.get("created")
    )
    return {
        "preview": preview if is_running else "",
        "activity": activity,
        "events": timeline[-_MAX_TIMELINE_EVENTS:],
        "last_event_id": last_event_id,
        "last_activity_at": last_activity_at,
    }


if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _FilesBase(HostedWorkspaceHost):
        pass
else:

    class _FilesBase:
        pass


class WorkspaceFilesMixin(_FilesBase):
    def _file_sha256(self, path: Path) -> str:
        return _cached_sha(path)

    def _simulations_cache_key(self, job: dict[str, Any]) -> tuple[str, int | None] | None:
        if job.get("status") not in TERMINAL:
            return None
        exp_dir = self.store.root / "jobs" / job["id"] / "study" / "experiments"
        try:
            exp_mtime_ns: int | None = exp_dir.stat().st_mtime_ns
        except OSError:
            exp_mtime_ns = None
        return (job["id"], exp_mtime_ns)

    def _simulation_row(
        self, job: dict[str, Any], service: Any, record: dict[str, Any]
    ) -> dict[str, Any]:
        workspace = service.root / "experiments" / record["id"] / "workspace"
        files = []
        for name in record.get("artifacts", {}):
            candidate = workspace / name
            if (name in OUTPUTS or name.startswith("generated/")) and candidate.is_file():
                files.append({"name": name, "size": candidate.stat().st_size, "role": "output"})
        result: dict[str, Any] = {}
        request: dict[str, Any] = {}
        general_command = (workspace / "lab-request.json").is_file()
        for filename in ("lab-request.json", "native-case.json"):
            if (workspace / filename).is_file():
                request = json.loads((workspace / filename).read_text())
                break
        meta = record.get("artifacts", {}).get("result.json")
        result_path = workspace / "result.json"
        if meta and result_path.is_file() and _cached_sha(result_path) == meta["sha256"]:
            value = json.loads(result_path.read_text())
            result = (
                value
                if "tool" in value
                else {
                    "moments_match": value["moments_match"],
                    "cases": [
                        {
                            k: value[name][k]
                            for k in (
                                "distribution",
                                "effective_growth_rate",
                                "classification",
                                "relative_energy_drift",
                            )
                        }
                        for name in ("maxwellian", "two_stream")
                    ],
                }
            )
        return {
            "id": job["id"] + "." + record["id"],
            "kind": request.get("kind")
            if request.get("kind") in ("command", "simulation")
            else "command"
            if general_command or result.get("tool") == "project-command"
            else "simulation",
            "name": result.get("name", request.get("name", "Numerical experiment")),
            "status": record["status"],
            "live": record["status"] in {"queued", "running"},
            "created_at": record.get("created_at"),
            "elapsed_seconds": record.get("execution", {}).get("wall_seconds", 0),
            "output": json.dumps(result, indent=2)
            if result
            else record.get("execution", {}).get("stderr", ""),
            "files": files,
            "command": request.get("command", result.get("tool", "Installed numerical tool")),
            "work_directory": "Hosted experiment",
            "file_provenance": "verified",
            "inputs": [],
            "native": False,
        }

    def simulations(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        cache_key = self._simulations_cache_key(job)
        if cache_key is not None:
            with self._cache_lock:
                cached = self._simulations_cache.get(cache_key)
                if cached is not None:
                    self._simulations_cache.move_to_end(cache_key)
                    return _copy_sim_rows(cached)
        service = self.service(job)
        rows = (
            [self._simulation_row(job, service, record) for record in service._all("experiments")]
            if service
            else []
        )
        if cache_key is not None:
            stored = _copy_sim_rows(rows)
            with self._cache_lock:
                self._simulations_cache[cache_key] = stored
                self._simulations_cache.move_to_end(cache_key)
                while len(self._simulations_cache) > _MAX_SIMULATIONS_CACHE:
                    self._simulations_cache.popitem(last=False)
        return rows

    def simulation(self, project_id: str, sim_id: Any, owner: str) -> dict[str, Any]:
        if not isinstance(sim_id, str) or "." not in sim_id:
            raise LookupError("Simulation not found")
        job_id, exp_id = sim_id.split(".", 1)
        if not job_id or not exp_id:
            raise LookupError("Simulation not found")
        job = self.store.job(job_id, owner=owner)
        if not job or job.get("project") != project_id:
            raise LookupError("Simulation not found")
        cache_key = self._simulations_cache_key(job)
        if cache_key is not None:
            with self._cache_lock:
                cached = self._simulations_cache.get(cache_key)
                if cached is not None:
                    self._simulations_cache.move_to_end(cache_key)
                    for item in cached:
                        if item["id"] == sim_id:
                            return item | {
                                "files": [dict(f) for f in item["files"]],
                                "inputs": list(item["inputs"]),
                            }
                    raise LookupError("Simulation not found")
        service = self.service(job)
        if not service:
            raise LookupError("Simulation not found")
        try:
            record = service._read("experiments", exp_id)
        except (FileNotFoundError, ValueError, OSError, KeyError):
            raise LookupError("Simulation not found") from None
        if not isinstance(record, dict) or record.get("id") != exp_id:
            raise LookupError("Simulation not found")
        return self._simulation_row(job, service, record)

    def _load_job_live_events(
        self, job_id: str, *, db: Any = None, include_preview: bool = True
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
        if db is not None or hasattr(self.store, "connect"):

            def _query(
                conn: Any,
            ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
                latest_row = conn.execute(
                    "SELECT id,created,kind,body FROM events WHERE job=? ORDER BY id DESC LIMIT 1",
                    (job_id,),
                ).fetchone()
                if latest_row is None:
                    return None, None, []
                latest_event = _decode_event_row(latest_row)
                if not include_preview:
                    latest_preview = None
                elif latest_event["kind"] == "preview":
                    latest_preview = latest_event
                else:
                    preview_row = conn.execute(
                        "SELECT id,created,kind,body FROM events "
                        "WHERE job=? AND kind='preview' ORDER BY id DESC LIMIT 1",
                        (job_id,),
                    ).fetchone()
                    latest_preview = _decode_event_row(preview_row) if preview_row else None
                non_preview_rows = conn.execute(
                    "SELECT id,created,kind,body FROM events "
                    "WHERE job=? AND kind!='preview' ORDER BY id DESC LIMIT ?",
                    (job_id, _MAX_LIVE_NON_PREVIEW_SCAN),
                ).fetchall()
                non_preview = [_decode_event_row(r) for r in reversed(non_preview_rows)]
                return latest_event, latest_preview, non_preview

            if db is not None:
                return _query(db)
            with self.store.connect() as conn:
                return _query(conn)

        raw_events = list(self.store.events(job_id))
        latest_event = raw_events[-1] if raw_events else None
        latest_preview = (
            next((e for e in reversed(raw_events) if e.get("kind") == "preview"), None)
            if include_preview
            else None
        )
        non_preview = [e for e in raw_events if e.get("kind") != "preview"][
            -_MAX_LIVE_NON_PREVIEW_SCAN:
        ]
        return latest_event, latest_preview, non_preview

    def project_stream_state(self, project_id: str, owner: str) -> dict[str, Any]:
        if not isinstance(project_id, str) or not project_id or not owner:
            raise LookupError("Project not found")
        empty_state = {
            "project_id": project_id,
            "running": False,
            "job_id": None,
            "status": None,
            "revision": _stream_revision(None, None, 0, 0),
            "preview": "",
            "activity": None,
            "events": [],
        }
        if hasattr(self.store, "connect"):
            with self.store.connect() as db:
                row = db.execute(
                    "SELECT id FROM projects WHERE id=? AND deleting=0 "
                    "AND EXISTS (SELECT 1 FROM visitors WHERE id=? AND expired=0 AND retiring=0) "
                    "AND " + self.store.owner_clause(),
                    (project_id, owner, owner, owner),
                ).fetchone()
                if not row:
                    raise LookupError("Project not found")
                job_row = db.execute(
                    "SELECT id,status,created,started,finished FROM jobs "
                    "WHERE project=? AND deleted=0 "
                    "ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END, "
                    "created DESC, rowid DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
                if job_row is None:
                    return empty_state
                job = dict(job_row)
                is_running = job["status"] in {"queued", "running"}
                latest_event, latest_preview, non_preview = self._load_job_live_events(
                    job["id"], db=db, include_preview=is_running
                )
        else:
            p = self.require_project(project_id, owner)
            jobs = p.get("jobs", [])
            active = next((j for j in jobs if j["status"] in {"queued", "running"}), None)
            job = active or (jobs[-1] if jobs else None)
            if job is None:
                return empty_state
            is_running = job["status"] in {"queued", "running"}
            latest_event, latest_preview, non_preview = self._load_job_live_events(
                job["id"], include_preview=is_running
            )

        projected = _project_live_events(job, latest_event, latest_preview, non_preview)
        preview = projected["preview"]
        return {
            "project_id": project_id,
            "running": is_running,
            "job_id": job["id"],
            "status": job["status"],
            "revision": _stream_revision(
                job["id"], job["status"], projected["last_event_id"], len(preview)
            ),
            "preview": preview,
            "activity": projected["activity"],
            "events": projected["events"],
        }

    def project(
        self,
        identifier: str,
        owner: str,
        *,
        project: dict[str, Any] | None = None,
        account: Any = _UNSET,
    ) -> dict[str, Any]:
        if project is not None and "messages" in project and "jobs" in project:
            p = project
        else:
            p = self.require_project(identifier, owner)
        agent = self.agent()
        if p.get("agent_model") or p.get("reasoning_effort"):
            from .provider_config import resolve_project_agent

            agent = resolve_project_agent(self.provider(), p)
        resolved_account = self.store.account(owner) if account is _UNSET else account
        jobs_by_id = {j["id"]: j for j in p["jobs"]}
        assistant_turn_by_job: dict[str, Any] = {}
        for m in p["messages"]:
            if m["role"] == "assistant" and m["job"] and m["job"] not in assistant_turn_by_job:
                assistant_turn_by_job[m["job"]] = m["id"]
        studies = [
            {
                "campaign": j["id"],
                "campaign_id": j["id"][:12],
                "question": j["hypothesis"],
                "path": "Hosted study",
                "explain_on_finish": False,
                "report_turn": assistant_turn_by_job.get(j["id"]),
            }
            for j in p["jobs"]
            if j["mode"] == "research"
        ]
        running = next((j for j in p["jobs"] if j["status"] in {"queued", "running"}), None)
        live_bundle = self._load_job_live_events(running["id"]) if running else None
        cited_job_ids = list(
            {m["job"] for m in p["messages"] if m.get("job") and m["job"] in jobs_by_id}
        )
        events_by_job: dict[str, list[dict[str, Any]]]
        if not cited_job_ids:
            events_by_job = {}
        elif hasattr(self.store, "events_for_jobs"):
            events_by_job = self.store.events_for_jobs(cited_job_ids, kind="knowledge_read")
        else:
            events_by_job = {
                jid: [
                    e
                    for e in (
                        live_bundle[2]
                        if running and live_bundle is not None and jid == running["id"]
                        else self.store.events(jid)
                    )
                    if e["kind"] == "knowledge_read"
                ]
                for jid in cited_job_ids
            }
        citations_by_job = {
            jid: self._citations_for_job(jobs_by_id[jid], events_by_job.get(jid, ()))
            for jid in cited_job_ids
        }
        simulations_by_job = {j["id"]: self.simulations(j) for j in p["jobs"]}
        messages: list[dict[str, Any]] = [
            {
                "role": m["role"],
                "turn": m["id"],
                "text": m["content"],
                "content": m["content"],
                "agent": dict(agent),
                "steps": [],
                "files": [],
                "knowledge_citations": [dict(item) for item in citations_by_job.get(m["job"], ())],
            }
            for m in p["messages"]
        ]
        if running and live_bundle is not None:
            default_detail = (
                "Your task continues if you close this page."
                if resolved_account
                else "Sign in to keep this investigation after leaving the site."
            )
            projected = _project_live_events(
                running,
                live_bundle[0],
                live_bundle[1],
                live_bundle[2],
                default_detail=default_detail,
            )
            messages.append(
                {
                    "role": "assistant",
                    "turn": "job-" + running["id"],
                    "content": "",
                    "preview": projected["preview"],
                    "agent": dict(agent),
                    "running": True,
                    "started_at": running["started"] or running["created"],
                    "last_activity_at": projected["last_activity_at"],
                    "monitored_runs": len(simulations_by_job[running["id"]]),
                    "activity": projected["activity"],
                    "events": projected["events"],
                }
            )
        return {
            "id": p["id"],
            "name": p["name"],
            "created_at": p["created"],
            "workspace": p["workspace"],
            "collection": p["collection"],
            "knowledge_sources": (
                json.loads(p["knowledge_sources"]) if p["knowledge_sources"] else None
            ),
            "agent": dict(agent),
            "messages": messages,
            "studies": studies,
            "brief": p["brief"],
            "brief_launched": bool(p["brief_launched"]),
            "running": bool(running),
            "activity": running["status"] if running else "",
            "files": self.project_files(p["id"]),
            "files_directory": "Hosted project files",
            "simulations": [r for j in p["jobs"] for r in simulations_by_job[j["id"]]],
            "hosting": self.hosting(owner, account=resolved_account),
        }

    def _citations_for_job(
        self, job: dict[str, Any], events: Iterable[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        references = list((job.get("reference_context") or {}).get("knowledge", []))
        references.extend(event for event in events if event.get("kind") == "knowledge_read")
        found: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
        for reference in references:
            key = (
                reference.get("document", reference.get("id")),
                reference["revision"],
                reference["chunk"],
            )
            found[key] = {k: reference[k] for k in ("title", "url", "location")}
        return list(found.values())

    def citations(self, identifier: Any, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        job = next((item for item in jobs if item["id"] == identifier), None)
        if not job:
            return []
        return self._citations_for_job(job, self.store.events(identifier))

    def files_root(self, identifier: str) -> Path:
        root = self.store.root / "projects" / identifier / "files"
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return root

    def project_files(self, identifier: str) -> list[dict[str, Any]]:
        root = self.store.root / "projects" / identifier / "files"
        if not root.is_dir() or root.is_symlink():
            return []
        rows: list[dict[str, Any]] = []
        for p in sorted(root.rglob("*")):
            if p.is_symlink():
                continue
            rel = p.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            try:
                if not p.is_file():
                    continue
                size = p.stat().st_size
            except OSError:
                continue
            rows.append({"name": rel.as_posix(), "size": size})
        return rows

    def _resolve_project_file(self, identifier: str, name: str) -> Path:
        from .lab_broker import safe_name

        if not isinstance(name, str) or "\\" in name or "\x00" in name:
            raise LookupError("Project file not found")
        rel = safe_name(name)
        if any(part.startswith(".") for part in rel.parts):
            raise LookupError("Project file not found")
        root = self.store.root / "projects" / identifier / "files"
        if root.is_symlink():
            raise LookupError("Project file not found")
        cursor = root
        for part in rel.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise LookupError("Project file not found")
        if not cursor.resolve().is_relative_to(root.resolve()) or not cursor.is_file():
            raise LookupError("Project file not found")
        return cursor

    def project_file(self, identifier: str, name: str, owner: str) -> Path:
        self.require_project(identifier, owner)
        return self._resolve_project_file(identifier, name)

    def artifact(self, identifier: str, relative: str, owner: str) -> Path:
        j = self.require_job(identifier, owner)
        service = self.service(j)
        if not service:
            raise LookupError("Artifact not found")
        if not isinstance(relative, str) or "\x00" in relative or "\\" in relative:
            raise LookupError("Artifact not found")
        rel_path = Path(relative)
        parts = rel_path.parts
        if rel_path.is_absolute() or ".." in parts:
            raise LookupError("Artifact not found")
        if (
            len(parts) >= 4
            and parts[0] == "experiments"
            and parts[2] == "workspace"
            and (parts[3] in OUTPUTS and len(parts) == 4 or parts[3] == "generated")
        ):
            record = service._read("experiments", parts[1])
            meta = record.get("artifacts", {}).get("/".join(parts[3:]))
            if not meta:
                raise LookupError("Artifact not found")
            cursor = service.root
            for part in parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise LookupError("Artifact not found")
            if (
                cursor.resolve().is_relative_to(service.root.resolve())
                and cursor.is_file()
                and _cached_sha(cursor) == meta["sha256"]
            ):
                return cursor
        if relative in {
            "STUDY_LEDGER.md",
            "RESULTS_INDEX.md",
            "research_report.json",
            "TRANSCRIPT.md",
        }:
            path = service.root / relative
            if path.is_file() and not path.is_symlink():
                return path
        raise LookupError("Artifact not found")
