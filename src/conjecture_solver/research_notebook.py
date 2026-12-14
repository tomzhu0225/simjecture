"""Optional evidence-linked memory and bounded recovery context for minimal studies.

Worker notes are not adjudications. Host receipts and immutable claim requirements
remain authoritative; the notebook records interpretation without promoting it to fact.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from collections import Counter
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .autonomous_flags import unhobble_core_safe_enabled
from .evidence_paths import evidence_value
from .path_safety import resolve_contained_file
from .research_audit import strict_json
from .research_storage import dispatch_put as put
from .research_storage import fingerprint, sha

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost as _NotebookServiceBase
else:
    _NotebookServiceBase = object


class ResearchNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statement: str = Field(min_length=1, max_length=2400)
    kind: Literal["observation", "interpretation", "question", "next_test", "implementation"]
    experiments: list[str] = Field(default_factory=list, max_length=32)
    sources: list[str] = Field(default_factory=list, max_length=8)
    claim: str = "root"
    supersedes: str | None = None
    alternatives: dict[str, str] = Field(default_factory=dict, max_length=8)
    estimated_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def shorten(value, length=400):
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= length else text[:length] + "… [abridged]"


class NotebookService(_NotebookServiceBase):
    def note(self, statement, *, kind="observation", author=None, **kwargs):
        """Append a research note; corrections supersede rather than erase history."""
        body = ResearchNote.model_validate(
            {"statement": statement, "kind": kind, **kwargs}
        ).model_dump(mode="json")
        if author is not None:
            if not isinstance(author, str) or not 1 <= len(author.strip()) <= 200:
                raise ValueError("Note author must be a compact non-empty string")
            body["author"] = author.strip()
        if not statement.strip():
            raise ValueError("Note statement cannot be blank")
        if any(len(x) > 2000 for x in body["sources"]):
            raise ValueError("Source references must be compact citations or URLs")
        if any(
            not k.strip() or not v.strip() or len(k) > 200 or len(v) > 1200
            for k, v in body["alternatives"].items()
        ):
            raise ValueError("Alternatives require compact labels and predicted outcomes")
        if body["alternatives"] and kind != "next_test":
            raise ValueError("Discriminating predictions belong to a next_test note")
        if body["claim"] != "root":
            self._read("commitments", body["claim"])
        # Bind references to actual receipt identities, not invented experiment names.
        body["evidence_bindings"] = {}
        for identifier in dict.fromkeys(body["experiments"]):
            experiment = self._read("experiments", identifier)
            body["evidence_bindings"][identifier] = fingerprint(experiment["binding"])
        if body["supersedes"]:
            prior = self._read("notebook", body["supersedes"])
            if prior["claim"] != body["claim"]:
                raise ValueError("A correction cannot silently change its target claim")
        identifier = "note_" + fingerprint(body)[:24]
        with self.lock():
            directory = self.root / "notebook"
            directory.mkdir(exist_ok=True)
            path = directory / (identifier + ".json")
            if not path.exists():
                put(
                    path,
                    dict(id=identifier, created_at=time.time(), authority="worker_note", **body),
                )
        return self._read("notebook", identifier)

    def notes(self, *, limit=20, offset=0, kind=None):
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 100
            or isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
        ):
            raise ValueError("Use limit 1..100 and a nonnegative offset")
        all_notes = sorted(
            self._all("notebook"), key=lambda n: (n["created_at"], n["id"]), reverse=True
        )
        replaced = {n["supersedes"] for n in all_notes if n.get("supersedes")}
        selected = [n for n in all_notes if kind is None or n["kind"] == kind]
        return dict(
            total=len(selected),
            offset=offset,
            notes=[
                dict(n, superseded=n["id"] in replaced) for n in selected[offset : offset + limit]
            ],
        )

    def validate_experiment_context(self, parent_experiment, purpose, plan):
        if purpose not in {
            None,
            "baseline",
            "diagnostic",
            "debug",
            "comparison",
            "validation",
            "timing",
            "parity",
        }:
            raise ValueError("Unknown experiment purpose")
        if parent_experiment:
            self._read("experiments", parent_experiment)
        if plan and self._read("notebook", plan)["kind"] != "next_test":
            raise ValueError("Experiment plan must name a prior next_test note")

    def compare(self, experiments, metrics):
        """Read scalar metrics from verified recorded JSON; never rank scientific truth."""
        if (
            not isinstance(experiments, (list, tuple))
            or not 1 <= len(experiments) <= 32
            or any(not isinstance(x, str) or not x for x in experiments)
            or len(set(experiments)) != len(experiments)
        ):
            raise ValueError("Compare 1..32 distinct experiments")
        if not isinstance(metrics, dict) or not 1 <= len(metrics) <= 12:
            raise ValueError("Provide 1..12 metric names mapped to [output, JSON path]")
        for name, spec in metrics.items():
            if not isinstance(name, str) or not isinstance(spec, (list, tuple)) or len(spec) != 2:
                raise ValueError("Each metric must name [output, JSON path]")
            if not all(isinstance(x, str) for x in spec):
                raise ValueError("Output and JSON path must be strings")
        rows = []
        for identifier in experiments:
            r = self._read("experiments", identifier)
            w = self.root / "experiments" / identifier / "workspace"
            values = {}
            documents = {}
            for name, (output, path) in metrics.items():
                cell: dict[str, Any] = dict(
                    value=None, status="unavailable", output=output, path=path
                )
                if r["status"] != "succeeded":
                    cell["reason"] = f"Experiment execution is {r['status']}"
                elif output not in r["outputs"] or output not in r.get("artifacts", {}):
                    cell["reason"] = "Not a recorded declared output"
                else:
                    try:
                        artifact = resolve_contained_file(w, output)
                    except (FileNotFoundError, OSError, ValueError) as error:
                        raise ValueError(
                            "Recorded artifact changed; comparison rejected"
                        ) from error
                    meta = r["artifacts"][output]
                    if sha(artifact) != meta["sha256"]:
                        raise ValueError("Recorded artifact changed; comparison rejected")
                    cell["sha256"] = meta["sha256"]
                    if artifact.suffix.lower() != ".json" or artifact.stat().st_size > 262144:
                        cell["reason"] = "Record a compact JSON analysis of this artifact first"
                    else:
                        try:
                            if output not in documents:
                                documents[output] = strict_json(
                                    artifact.read_text(encoding="utf-8")
                                )
                            value = evidence_value(documents[output], path)
                            if isinstance(value, float) and not math.isfinite(value):
                                raise ValueError("Non-finite metric")
                            if value is not None and not isinstance(value, (bool, int, float, str)):
                                raise ValueError("Metric is not a scalar")
                            if isinstance(value, str) and len(value) > 1000:
                                raise ValueError("Metric text exceeds 1000 characters")
                            cell.update(
                                value=value, status="null" if value is None else "available"
                            )
                            if value is None:
                                cell["reason"] = (
                                    "Recorded null; do not treat as zero or falsification"
                                )
                        except (ValueError, KeyError, IndexError, TypeError, UnicodeError) as error:
                            cell["reason"] = str(error)
                values[name] = cell
            rows.append(
                dict(
                    id=identifier,
                    execution=r["status"],
                    stage=r.get("stage", "evidence"),
                    parent_experiment=r.get("parent_experiment"),
                    purpose=r.get("purpose"),
                    source_hash=r["binding"]["inputs"][r["binding"]["source"]],
                    runtime_hash=r["binding"].get("runtime_sha256"),
                    metrics=values,
                )
            )
        return dict(rows=rows, authority="Recorded output metrics.")

    def brief(self, *, max_bytes=16000):
        """Bounded recovery context without code/log duplication or invented summaries."""
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or not 2048 <= max_bytes <= 64000
        ):
            raise ValueError("Brief budget must be 2048..64000 bytes")
        from .research_journal import journal_entries

        snapshot = self.status(compact=True)
        journal = journal_entries(self)
        summary_rows: list[dict[str, Any]] = []
        summary_dir = self.root / "journal/summaries"
        if summary_dir.is_dir() and not summary_dir.is_symlink():
            for p in summary_dir.glob("*.json"):
                if p.is_symlink() or not p.is_file():
                    continue
                try:
                    item = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeError):
                    continue
                if (
                    isinstance(item, dict)
                    and "created_at" in item
                    and "authority" in item
                    and "notes" in item
                    and "packet_sha256" in item
                ):
                    summary_rows.append(item)
        summaries = sorted(summary_rows, key=lambda s: s["created_at"], reverse=True)
        experiments = sorted(snapshot["experiments"], key=lambda e: e["created_at"], reverse=True)
        notebook = sorted(
            self._all("notebook"), key=lambda n: (n["created_at"], n["id"]), reverse=True
        )
        replaced = {n["supersedes"] for n in notebook if n.get("supersedes")}
        active = [n for n in notebook if n["id"] not in replaced]
        tested_plans = {e.get("plan") for e in experiments}
        # Preserve unanswered questions and unattempted plans even in a long notebook.
        notes = sorted(
            active,
            key=lambda n: (
                0
                if n["kind"] == "next_test" and n["id"] not in tested_plans
                else 1
                if n["kind"] == "question"
                else 2
            ),
        )
        reviews = sorted(snapshot["reviews"], key=lambda r: r.get("created_at", 0), reverse=True)
        methods = sorted(snapshot["methods"], key=lambda m: m.get("created_at", 0), reverse=True)
        completed = [e for e in experiments if e["status"] not in {"queued", "running"}]

        def anchor(rows):
            if not rows:
                return None
            row = rows[0]
            return {k: row[k] for k in ("id", "status") if k in row}

        no_countdown = unhobble_core_safe_enabled(self.manifest)
        progress_keys = (
            "id",
            "experiment",
            "quantity",
            "unit",
            "value",
            "baseline",
            "target",
            "series",
            "integrity",
            "target_reached",
            "estimated_additional_seconds",
            "authority",
            "estimate_note",
        ) + (() if no_countdown else ("exceeds_remaining_budget",))

        brief: dict[str, Any] = dict(
            hypothesis=shorten(self.manifest["hypothesis"], min(900, max_bytes // 16)),
            authority="Worker notes are unreviewed.",
            **({} if no_countdown else {"remaining_seconds": snapshot["remaining_seconds"]}),
            completed=snapshot["completed"],
            original_disposition=snapshot["original_disposition"],
            scientific_completed=snapshot["scientific_completed"],
            counts=dict(
                experiments=len(experiments),
                notes=len(notebook),
                execution=dict(Counter(e["status"] for e in experiments)),
            ),
            retrieval=dict(
                guide="RESEARCH_GUIDE.md",
                full_ledger="../research_report.json",
                receipts="../experiments/ID.json",
                notebook="lab.notes(limit=20, offset=0)",
            ),
            **({} if no_countdown else {"budget_warning": snapshot["audit"].get("budget_warning")}),
            progress=[
                {k: r.get(k) for k in progress_keys}
                for r in snapshot.get("progress", [])[-6:]
            ],
            # These small receipt references are never evicted by prose notes.
            current_evidence=dict(
                latest_completed=anchor(completed),
                latest_method=anchor(methods),
                latest_review=anchor(reviews),
            ),
            automatic_journal=[
                {
                    k: e.get(k)
                    for k in (
                        "id",
                        "execution",
                        "source",
                        "args",
                        "implementation",
                        "preceding_attempt_same_entrypoint",
                        "implementation_changed",
                        "explicit_parent",
                        "results",
                        "error",
                        "execution_details",
                        "measured_wall_seconds",
                        "input_mutations",
                    )
                }
                for e in journal[:8]
            ],
            execution_costs=[
                {
                    k: e.get(k)
                    for k in (
                        "id",
                        "source",
                        "runtime_sha256",
                        "args",
                        "stage",
                        "purpose",
                        "measured_wall_seconds",
                    )
                }
                for e in journal
                if e.get("measured_wall_seconds") is not None
            ][:6],
            controller_summaries=[
                dict(authority=s["authority"], notes=s["notes"], packet_sha256=s["packet_sha256"])
                for s in summaries[:2]
            ],
            accepted_claims=[
                dict(id=r["id"], claim=r["claim"], disposition=r["verdict"]["disposition"])
                for r in snapshot["reviews"]
                if (r.get("verdict") or {}).get("decision") == "approved"
            ][:12],
            recent_reviews=[
                dict(
                    id=r["id"],
                    claim=r["claim"],
                    status=r["status"],
                    next_test=shorten((r.get("verdict") or {}).get("next_test"), 500),
                )
                for r in reviews[:8]
            ],
            methods=[{k: m.get(k) for k in ("id", "status", "verdict")} for m in methods[:6]],
            missing_cases=[
                dict(commitment=c["commitment"], missing=c["missing"], planned=c["planned"])
                for c in snapshot["audit"]["coverage"][-12:]
            ],
            notes=[
                {
                    k: n.get(k)
                    for k in (
                        "id",
                        "kind",
                        "statement",
                        "claim",
                        "sources",
                        "experiments",
                        "alternatives",
                        "estimated_seconds",
                    )
                }
                for n in notes[:12]
            ],
            active_experiments=[
                {k: e.get(k) for k in ("id", "status", "stage", "purpose", "parent_experiment")}
                for e in experiments
                if e["status"] in {"queued", "running"}
            ][:12],
            recent_experiments=[
                {
                    k: e.get(k)
                    for k in (
                        "id",
                        "status",
                        "stage",
                        "purpose",
                        "parent_experiment",
                        "plan",
                        "scientific_status",
                        "output_findings",
                    )
                }
                for e in experiments[:12]
            ],
            omitted={},
        )
        for note in brief["notes"]:
            note["statement"] = shorten(note["statement"], 500)
            note["alternatives"] = {
                shorten(k, 100): shorten(v, 180)
                for k, v in list((note.get("alternatives") or {}).items())[:3]
            }
            note["sources"] = [shorten(s, 160) for s in (note.get("sources") or [])[:3]]
            if note["kind"] == "next_test":
                note["attempted_by"] = [
                    e["id"] for e in experiments if e.get("plan") == note["id"]
                ][:8]
                estimate = note.get("estimated_seconds")
                if not no_countdown:
                    note["estimated_to_fit"] = (
                        estimate + snapshot["audit"]["recommended_review_reserve_seconds"]
                        <= snapshot["remaining_seconds"]
                        if estimate is not None
                        else None
                    )
        for key in ("methods",):
            for row in brief[key]:
                if row.get("verdict"):
                    row["verdict"] = {
                        k: shorten(v, 350)
                        for k, v in row["verdict"].items()
                        if k in {"decision", "next_action", "rationale"}
                    }
        # Drop whole entries, never silently truncate a JSON document or overwrite records.
        priority = (
            "notes",
            "controller_summaries",
            "recent_experiments",
            "automatic_journal",
            "methods",
            "recent_reviews",
            "missing_cases",
            "progress",
            "execution_costs",
            "accepted_claims",
            "active_experiments",
        )

        def removable_section():
            # Remove excess history first, preserving one recent item per evidence
            # category while any less essential history can still be removed.
            for key in priority:
                reserve = 0 if key in {"notes", "controller_summaries"} else 1
                if len(brief[key]) > reserve:
                    return key
            return next((key for key in priority if brief[key]), None)

        totals = dict(
            automatic_journal=len(journal),
            controller_summaries=len(summaries),
            recent_experiments=len(experiments),
            methods=len(snapshot["methods"]),
            recent_reviews=len(snapshot["reviews"]),
            notes=len(notebook),
            missing_cases=len(snapshot["audit"]["coverage"]),
            progress=len(snapshot.get("progress", [])),
            execution_costs=sum(e.get("measured_wall_seconds") is not None for e in journal),
            accepted_claims=sum(
                (r.get("verdict") or {}).get("decision") == "approved" for r in snapshot["reviews"]
            ),
            active_experiments=sum(e["status"] in {"queued", "running"} for e in experiments),
        )
        brief["omitted"] = {
            key: totals.get(key, len(brief[key])) - len(brief[key]) for key in priority
        }
        # Reserve space for omission counts too.
        while len(json.dumps(brief, ensure_ascii=False).encode()) > max_bytes:
            key = removable_section()
            if key is None:
                raise ValueError("Brief header exceeds requested budget")
            brief[key].pop()
            brief["omitted"][key] += 1
        return brief

    def recovery_brief(self, *, max_bytes=16000):
        """Keep context-formatting defects out of the scientific execution loop."""
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or not 2048 <= max_bytes <= 64000
        ):
            raise ValueError("Brief budget must be 2048..64000 bytes")
        try:
            return self.brief(max_bytes=max_bytes)
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Reading primary scientific state must still succeed. Do not replace
            # corrupted receipts or review state with an invented empty campaign.
            snapshot = self.status(compact=True)
            experiments = snapshot["experiments"]
            terminal = sorted(
                (e for e in experiments if e["status"] not in {"queued", "running"}),
                key=lambda e: e["created_at"],
                reverse=True,
            )
            no_countdown = unhobble_core_safe_enabled(self.manifest)
            body: dict[str, Any] = dict(
                hypothesis=shorten(self.manifest["hypothesis"], 250),
                authority="Fallback recovery summary.",
                **({} if no_countdown else {"remaining_seconds": snapshot["remaining_seconds"]}),
                completed=snapshot["completed"],
                original_disposition=snapshot["original_disposition"],
                scientific_completed=snapshot["scientific_completed"],
                counts=dict(
                    experiments=len(experiments),
                    execution=dict(Counter(e["status"] for e in experiments)),
                ),
                current_evidence=dict(
                    latest_completed={k: terminal[0][k] for k in ("id", "status")}
                    if terminal
                    else None,
                ),
                active_experiments=[
                    {k: e[k] for k in ("id", "status")}
                    for e in experiments
                    if e["status"] in {"queued", "running"}
                ][:8],
                retrieval=dict(
                    receipts="../experiments/ID.json",
                    full_ledger="../research_report.json",
                    notebook="lab.notes(limit=20, offset=0)",
                    status="lab.status()",
                ),
                context_warning=dict(
                    component="brief",
                    error=shorten(f"{type(error).__name__}: {error}", 240),
                    fallback=True,
                ),
            )
            while len(json.dumps(body, ensure_ascii=False).encode()) > max_bytes:
                if not body["active_experiments"]:
                    raise ValueError("Recovery context exceeds requested budget") from error
                body["active_experiments"].pop()
            return body

    def write_brief(self):
        body = self.brief()
        put(self.root / "research_brief.json", body)
        target = self.work / "RESEARCH_BRIEF.md"
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        content = (
            "# Current research brief\n\n"
            "Summary of experiments, reviews, and notes.\n\n```json\n"
            + json.dumps(body, ensure_ascii=False)
            + "\n```\n"
        )
        try:
            with temp.open("w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, target)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        return body
