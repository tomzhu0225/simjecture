"""Swarm worker workspace staging, generated swarm_lab client, and prompt builders."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

from .autonomous_flags import lean_autonomous_enabled, unhobble_core_safe_enabled
from .research_helper_models import HelperResult, relative_path
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import regular_file
from .research_storage import dispatch_put as put
from .research_swarm_common import _make_writable, _swarm_time, _unique_member_slug
from .swarm_core import slugify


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


def _build_worker_prompt(
    swarm: dict[str, Any],
    record: dict[str, Any],
    workspace: Path,
    board_messages: list[dict[str, Any]],
    *,
    manifest: dict[str, Any] | None = None,
) -> str:
    from .agent_skills import skill_context

    no_countdown = unhobble_core_safe_enabled(manifest)
    if lean_autonomous_enabled(manifest):
        parts = [
            f"# Swarm Worker @{record['name']} ({record['role']})",
            f"Workspace: `{workspace}` (preserve `inputs/` and `CONTEXT.json`, 0o444 read-only; "
            "do not edit parent `research/` or `RESULTS.md`, and do not spawn sub-swarms).",
            f"Task: {record['task']}",
            f"Completion criteria: {record['completion_criteria']}",
            f"Required deliverables: {json.dumps(record['outputs'])}",
            "Tools: `from swarm_lab import lab` (`lab.run('script.py', inputs=None, outputs=None, "
            "timeout=120)` for sandboxed receipts, `lab.read_board()`, `lab.post_board(...)`). "
            "Full rules: `SWARM_GUIDE.md`.",
        ]
        if swarm.get("objective"):
            parts.insert(1, f"Swarm objective: {swarm['objective']}")
        if board_messages:
            board_lines = [
                f"#{m.get('seq', '?')} [{m.get('sender', '?')} -> @{m.get('recipient', 'all')}]: "
                f"{str(m.get('content', ''))[:300]}"
                for m in board_messages[-8:]
            ]
            parts.append("Recent board:\n" + "\n".join(board_lines))
        requested_skills = record.get("skills")
        if isinstance(requested_skills, (list, tuple)) and requested_skills:
            skills = skill_context(include_skills=requested_skills, include_general=False)
            if skills:
                parts.append(skills)
        parts.append(
            "Before exiting, write `HELPER_RESULT.json` with exact JSON fields: "
            '`{"status": "completed"|"blocked", "summary": "...", '
            '"artifacts": ["<new deliverable paths only>"], "unresolved": []}` '
            "(never list `HELPER_RESULT.json` or `inputs/...` in `artifacts`)."
        )
        return "\n\n".join(parts)

    remaining = max(0.0, float(record["deadline"]) - float(_swarm_time().time()))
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
    requested_skills = record.get("skills")
    if isinstance(requested_skills, (list, tuple)) and requested_skills:
        skills = skill_context(include_skills=requested_skills, include_general=False)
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
            *(
                []
                if no_countdown
                else [f"Time remaining: {remaining:.0f} seconds."]
            ),
        ]
    )
    return "\n\n".join(parts)


def load_context_snapshots(service: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load recent notebook notes and experiment summaries once per dispatch batch."""
    recent_notes = sorted(service._all("notebook"), key=lambda r: r.get("created_at", 0))[-12:]
    evidence_records = [
        {k: row.get(k) for k in ("id", "status", "purpose", "stage")}
        for row in sorted(service._all("experiments"), key=lambda r: r.get("created_at", 0))[-32:]
    ]
    return recent_notes, evidence_records


def prepare_worker_workspace(
    service: Any,
    swarm_record: dict[str, Any],
    worker_record: dict[str, Any],
    member_by_name: dict[str, dict[str, Any]],
    *,
    recent_notes: list[dict[str, Any]] | None = None,
    evidence_records: list[dict[str, Any]] | None = None,
) -> None:
    swarm_dir = service.root / "swarms" / swarm_record["id"]
    worker_dir = service.root / worker_record["worker_dir"]
    workspace = service.root / worker_record["workspace"]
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
            src = service.root / item["path"]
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
        _swarm_lab_source(service.root, swarm_record["id"], worker_record["id"]),
        encoding="utf-8",
    )
    (workspace / "SWARM_GUIDE.md").write_text(
        _swarm_guide_text(swarm_record, worker_record, workspace),
        encoding="utf-8",
    )
    if recent_notes is None or evidence_records is None:
        loaded_notes, loaded_evidence = load_context_snapshots(service)
        if recent_notes is None:
            recent_notes = loaded_notes
        if evidence_records is None:
            evidence_records = loaded_evidence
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
        "hypothesis": service.manifest["hypothesis"],
        "operator_protocol": service.manifest.get("operator_protocol"),
        "input_hashes": worker_record.get("input_hashes", {}),
        "upstream_input_hashes": upstream_hashes,
        "upstream_handoffs": upstream_handoffs,
        "recent_notes": recent_notes,
        "evidence_records": evidence_records,
        "authority": "Swarm worker context",
    }
    context_path = workspace / "CONTEXT.json"
    put(context_path, context_payload)
    context_path.chmod(0o444)
    worker_record["upstream_input_hashes"] = upstream_hashes
    worker_record["context_sha256"] = sha(context_path)
