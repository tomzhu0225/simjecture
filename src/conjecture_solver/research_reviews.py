"""Claim lineage, prospective commitments, review packet assembly, and verdict recording."""

from __future__ import annotations

import sys
import time as _stdlib_time
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .research_storage import dispatch_put as put
from .research_storage import fingerprint, sha

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost

    class _ReviewHost(ResearchServiceHost, Protocol):
        def check_method(self, binding: Any, method: Any, stage: Any) -> Any: ...
else:
    _ReviewHost = object


def _service_time() -> Any:
    mod = sys.modules.get("conjecture_solver.research_service")
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


class ResearchVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(min_length=1, description="ID of the target claim being adjudicated")
    decision: Literal["approved", "needs_revision"]
    disposition: Literal["supported", "falsified", "unresolved"]
    rationale: str = Field(min_length=16)
    evidence_gaps: list[str]
    next_test: str | None

    @model_validator(mode="after")
    def coherent(self) -> ResearchVerdict:
        if self.decision == "approved" and (self.evidence_gaps or self.disposition == "unresolved"):
            raise ValueError("Approval cannot retain gaps or uncertainty")
        if self.decision == "needs_revision" and not self.evidence_gaps:
            raise ValueError("Revision requires explicit evidence gaps")
        return self


class ReviewService(_ReviewHost):
    def lineage(self, claim: str) -> list[dict[str, Any]]:
        """Return immutable ancestors in root-to-parent order; detect corrupted links."""
        nodes: list[dict[str, Any]] = []
        seen: set[str] = set()
        while claim != "root":
            if claim in seen:
                raise ValueError("Cyclic hypothesis ancestry")
            seen.add(claim)
            node = self._read("commitments", claim)
            nodes.append(node)
            claim = node["parent"]
        return [
            dict(id="root", statement=self.manifest["hypothesis"], parent=None),
            *reversed(nodes),
        ]

    def commit(
        self,
        statement: str,
        *,
        source: Any,
        cases: Any,
        acceptance: str,
        numerical_bounds: Any = (),
        inputs: Any = (),
        capability: Any = None,
        parent: str = "root",
        rationale: str | None = None,
        remote_inputs: Any = None,
    ) -> dict[str, Any]:
        """Freeze a repaired prediction and exact planned commands before testing it."""
        if not statement.strip() or not acceptance.strip() or not cases:
            raise ValueError("A repair needs a statement, acceptance rule and planned cases")
        ancestors = self.lineage(parent)
        if statement.strip() == ancestors[-1]["statement"].strip():
            raise ValueError("A repair must change its parent statement")
        if self.manifest["schema_version"] >= 2 and (not rationale or not rationale.strip()):
            raise ValueError("Explain the smallest justified repair in rationale")
        bindings = [
            self._binding(source, args, inputs, capability, remote_inputs) for args in cases
        ]
        body: dict[str, Any] = dict(
            statement=statement,
            parent=parent,
            acceptance=acceptance,
            rationale=rationale,
            bindings=bindings,
        )
        if numerical_bounds:
            from .research_acceptance import acceptance_bounds

            body["numerical_bounds"] = acceptance_bounds(numerical_bounds)
        identifier = "commit_" + fingerprint(body)[:24]
        with self.lock():
            path = self.root / "commitments" / (identifier + ".json")
            if not path.exists():
                put(path, dict(id=identifier, created_at=_service_time().time(), **body))
        return self._read("commitments", identifier)

    def review(
        self,
        experiments: Any,
        conclusion: str,
        *,
        claim: str = "root",
        disposition: str = "supported",
        challenge: Any = None,
    ) -> dict[str, Any]:
        """Submit a durable review request. This never approves or closes a claim."""
        if disposition not in ["supported", "falsified", "unresolved"] or not conclusion.strip():
            raise ValueError(
                "Use disposition='supported', 'falsified' or 'unresolved' and a nonempty "
                "conclusion. For an inconclusive report using exploratory results, "
                "call lab.assess_report(report='RESULTS.md') instead of claim review."
            )
        if not experiments or len(set(experiments)) != len(experiments):
            raise ValueError("Supply distinct recorded experiments")
        body: dict[str, Any] = dict(
            experiments=list(experiments),
            conclusion=conclusion,
            claim=claim,
            disposition=disposition,
        )
        if challenge is not None:
            body["challenge"] = challenge
        # Validate before issuing a receipt; the host revalidates before judging.
        self.packet(body)
        identifier = "review_" + fingerprint(body)[:24]
        with self.lock():
            path = self.root / "reviews" / (identifier + ".json")
            if not path.exists():
                put(
                    path,
                    dict(id=identifier, status="queued", created_at=_service_time().time(), **body),
                )
        return self.review_status(identifier)

    def submit(
        self,
        summary: str,
        *,
        report: str = "RESULTS.md",
        evidence: Any = None,
        disposition: str = "supported",
        repaired_claim: str | None = None,
    ) -> dict[str, Any]:
        """Zero-ceremony end-of-run submission for consolidated cold evaluation.

        Never approves or closes a study; host-only evaluator retains sole approval authority.
        """
        from .provenance_audit import audit_study_provenance

        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("Provide a non-empty summary of your scientific findings")
        if disposition not in {"supported", "falsified", "unresolved"}:
            raise ValueError("disposition must be 'supported', 'falsified', or 'unresolved'")
        report_rel = (
            report.removeprefix("research/")
            if isinstance(report, str)
            and report.startswith("research/")
            and not (self.work / report).is_file()
            and (self.work / report.removeprefix("research/")).is_file()
            else report
        )
        report_path = self._source(report_rel)
        if not report_path.read_text(encoding="utf-8", errors="replace").strip():
            raise ValueError("Submitted report file must be non-empty")
        report_sha256 = sha(report_path)
        if evidence is None:
            exp_ids = [
                e["id"]
                for e in sorted(self._all("experiments"), key=lambda r: (r["created_at"], r["id"]))
                if e.get("status") == "succeeded"
            ]
        else:
            if not isinstance(evidence, (list, tuple)) or any(
                not isinstance(x, str) or not x for x in evidence
            ):
                raise ValueError("evidence must be a list of experiment receipt IDs")
            exp_ids = list(dict.fromkeys(evidence))
            for eid in exp_ids:
                rec = self._read("experiments", eid)
                if rec.get("status") != "succeeded":
                    raise ValueError(f"{eid} is not a succeeded experiment")
                ws = self.root / "experiments" / eid / "workspace"
                for rel, meta in (rec.get("artifacts") or {}).items():
                    if sha(ws / rel) != meta["sha256"]:
                        raise ValueError(f"Recorded artifact changed for {eid}: {rel}")
        audit = audit_study_provenance(self.root)
        body: dict[str, Any] = {
            "summary": summary.strip(),
            "report": report_path.relative_to(self.root).as_posix(),
            "report_sha256": report_sha256,
            "evidence": exp_ids,
            "disposition": disposition,
            **({"repaired_claim": repaired_claim.strip()} if repaired_claim else {}),
        }
        identifier = "sub_" + fingerprint(body)[:24]
        with self.lock():
            sub_dir = self.root / "submissions"
            sub_dir.mkdir(exist_ok=True)
            path = sub_dir / (identifier + ".json")
            record = {
                "id": identifier,
                "status": "queued",
                "created_at": _service_time().time(),
                "provenance_summary": audit["summary"],
                "provenance_blocking": audit["blocking_findings"],
                **body,
            }
            if not path.exists():
                put(path, record)
            else:
                record = self._read("submissions", identifier)
        return record

    def review_status(self, identifier: str) -> dict[str, Any]:
        request = self._read("reviews", identifier)
        if request["status"] == "queued":
            request["blocked_by_claims"] = self.review_blockers(request)
        return request

    def review_blockers(self, request: dict[str, Any]) -> list[str]:
        """Claims whose falsification must be accepted before reviewing repair support."""
        claim = request.get("claim", "root")
        if (
            self.manifest["schema_version"] < 2
            or claim == "root"
            or request.get("disposition") != "supported"
        ):
            return []
        failures = {
            r["claim"]
            for r in self._all("reviews")
            if r.get("verdict", {}).get("decision") == "approved"
            and r["verdict"]["disposition"] == "falsified"
        }
        return [a["id"] for a in self.lineage(claim)[:-1] if a["id"] not in failures]

    @staticmethod
    def review_body(request: dict[str, Any]) -> dict[str, Any]:
        return {
            k: request[k]
            for k in ["experiments", "conclusion", "claim", "disposition", "challenge"]
            if k in request
        }

    def packet(self, request: dict[str, Any], *, include_history: bool = True) -> dict[str, Any]:
        from .research_continuation import steering
        from .research_methods import instrument_requirement

        claim = request["claim"]
        if self.manifest["schema_version"] >= 2 and request["disposition"] == "supported":
            challenge = request.get("challenge")
            if (
                not isinstance(challenge, dict)
                or set(challenge) != {"strategy", "experiments", "outcome"}
                or not all(
                    isinstance(challenge[k], str) and challenge[k].strip()
                    for k in ["strategy", "outcome"]
                )
                or not isinstance(challenge["experiments"], list)
                or not challenge["experiments"]
                or any(e not in request["experiments"] for e in challenge["experiments"])
            ):
                raise ValueError(
                    "Support requires challenge={strategy, experiments, outcome}; "
                    "cite submitted experiments that tried to disprove the claim"
                )
        commitment = self._read("commitments", claim) if claim != "root" else None
        development_capabilities = {
            self._read("experiments", identifier)["binding"]["capability"]
            for identifier in request["experiments"]
        }
        packet: dict[str, Any] = dict(
            target_claim=dict(
                id=claim,
                kind="repair" if commitment else "original",
                statement=commitment["statement"] if commitment else self.manifest["hypothesis"],
            ),
            original_hypothesis=self.manifest["hypothesis"],
            operator_protocol=self.manifest.get("operator_protocol"),
            operator_steering=steering(self.root),
            protocol_sha256=self.manifest.get("protocol_sha256"),
            requirements=self.manifest.get("requirements", {}),
            solver_development=dict(
                policy=self.solver_development_policy(),
                registrations=[
                    r
                    for r in self._all("capability_additions")
                    if r["name"] in development_capabilities
                ],
            ),
            requirements_evaluation=instrument_requirement(
                self.manifest, available=self.capability_hashes()
            ),
            guided_commissioning=self.manifest.get("guided_commissioning"),
            request=request,
            commitment=commitment,
            experiments=[],
        )
        if commitment and include_history:
            packet["ancestry"] = self.lineage(commitment["parent"])
            ancestor_ids = {a["id"] for a in packet["ancestry"]}
            failures = [
                r
                for r in self._all("reviews")
                if r["claim"] in ancestor_ids
                and r.get("verdict", {}).get("decision") == "approved"
                and r["verdict"]["disposition"] == "falsified"
            ]
            # Include actual counterexample source/results, not only an agent's retelling.
            packet["counterexamples"] = [
                dict(
                    review=r,
                    evidence=self.packet(self.review_body(r), include_history=False)["experiments"],
                )
                for r in failures
            ]
        seen_source_sha: dict[str, tuple[str, str]] = {}
        for identifier in request["experiments"]:
            record = self._read("experiments", identifier)
            if record["status"] != "succeeded":
                raise ValueError(f"{identifier} is not a successful recorded experiment")
            if record.get("stage", "evidence") != "evidence":
                raise ValueError("Exploration is not claim evidence; run fresh evidence")
            self.check_method(record["binding"], record.get("method"), "evidence")
            if commitment and (
                record["commitment"] != claim or record["created_at"] < commitment["created_at"]
            ):
                raise ValueError("Repair evidence must be generated under its prior commitment")
            workspace = self.root / "experiments" / identifier / "workspace"
            for relative, meta in record["artifacts"].items():
                if sha(workspace / relative) != meta["sha256"]:
                    raise ValueError("Recorded artifact was changed after execution")
            from .review_assets import source_views

            sources, source_references = source_views(
                self.root,
                workspace,
                record["binding"]["inputs"],
                [
                    p
                    for p in record["binding"]["inputs"]
                    if p == record["binding"]["source"]
                    or p.endswith((".py", ".sh", ".f90", ".F90", ".json", ".txt", ".par"))
                ],
            )
            dedup_sources: dict[str, Any] = {}
            input_hashes = record["binding"].get("inputs") or {}
            for src_path, content in sources.items():
                digest = input_hashes.get(src_path)
                if (
                    isinstance(digest, str)
                    and digest in seen_source_sha
                    and isinstance(content, str)
                    and len(content) > 160
                ):
                    orig_exp, orig_path = seen_source_sha[digest]
                    dedup_sources[src_path] = (
                        f"[identical to {orig_exp}:{orig_path} sha256={digest[:16]}]"
                    )
                else:
                    if isinstance(digest, str) and digest not in seen_source_sha:
                        seen_source_sha[digest] = (identifier, src_path)
                    dedup_sources[src_path] = content
            from .research_audit import review_documents

            documents, raw_artifacts, findings = review_documents(
                workspace, record, review_root=self.root
            )
            from .research_receipts import receipt_projection

            packet["experiments"].append(
                dict(
                    record=receipt_projection(self, record),
                    sources=dedup_sources,
                    source_references=source_references,
                    remote_inputs=self.remote_input_review(record["binding"]),
                    documents=documents,
                    raw_artifacts=raw_artifacts,
                    output_findings=findings,
                )
            )
        if commitment:
            tested = [e["record"]["binding"] for e in packet["experiments"]]
            if any(b not in tested for b in commitment["bindings"]):
                raise ValueError("Repair evidence omits a prospectively required case")
        return packet

    def record_verdict(
        self, identifier: str, verdict: Any, *, packet_sha256: str
    ) -> dict[str, Any]:
        """Host-only entry point, deliberately absent from the worker client."""
        validated = ResearchVerdict.model_validate(verdict).model_dump(mode="json")
        with self.lock():
            request = self._read("reviews", identifier)
            packet = self.packet(self.review_body(request))
            if fingerprint(packet) != packet_sha256:
                raise ValueError("Review packet changed")
            if request["status"] != "queued":
                raise ValueError("Review is already resolved")
            if validated["claim_id"] != request["claim"]:
                raise ValueError("Verdict addresses a different claim")
            if validated["decision"] == "approved":
                if self.manifest["schema_version"] >= 2:
                    if validated["disposition"] == "supported":
                        # A reviewer may correct the requested disposition; support must
                        # still meet the same challenge validation as a support request.
                        self.packet(self.review_body(request) | {"disposition": "supported"})
                    if request["claim"] != "root" and validated["disposition"] == "supported":
                        failures = {
                            r["claim"]
                            for r in self._all("reviews")
                            if r.get("verdict", {}).get("decision") == "approved"
                            and r["verdict"]["disposition"] == "falsified"
                        }
                        ancestors = self.lineage(request["claim"])[:-1]
                        if any(a["id"] not in failures for a in ancestors):
                            raise ValueError(
                                "Repair support requires accepted ancestor falsifications"
                            )
                prior = [
                    r
                    for r in self._all("reviews")
                    if r["claim"] == request["claim"]
                    and r.get("verdict", {}).get("decision") == "approved"
                ]
                if any(r["verdict"]["disposition"] != validated["disposition"] for r in prior):
                    raise ValueError("Contradictory claim closure needs explicit recovery")
            if set(validated) != {
                "claim_id",
                "decision",
                "disposition",
                "rationale",
                "evidence_gaps",
                "next_test",
            }:
                raise ValueError("Invalid review fields")
            if validated["decision"] not in ["approved", "needs_revision"]:
                raise ValueError("Invalid review decision")
            if validated["disposition"] not in ["supported", "falsified", "unresolved"]:
                raise ValueError("Invalid scientific disposition")
            if validated["decision"] == "approved" and (
                validated["evidence_gaps"] or validated["disposition"] == "unresolved"
            ):
                raise ValueError("Approval cannot retain evidence gaps or uncertainty")
            if not isinstance(validated["rationale"], str) or len(validated["rationale"]) < 16:
                raise ValueError("Review requires a substantive rationale")
            request.update(
                status="resolved",
                verdict=validated,
                packet_sha256=packet_sha256,
                resolved_at=_service_time().time(),
            )
            put(self.root / "reviews" / (identifier + ".json"), request)
        return self.status()
