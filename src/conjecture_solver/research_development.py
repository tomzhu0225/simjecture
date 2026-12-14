"""Campaign permission and provenance for experimental solver implementations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from .autonomous_flags import lean_autonomous_safe_enabled
from .research_storage import fingerprint

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost as _DevelopmentServiceBase
else:
    _DevelopmentServiceBase = object


class SolverDevelopment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent_capability: str | None = None
    change_type: Literal["numerical", "physical", "diagnostic"]
    rationale: str = Field(min_length=16, max_length=2400)
    preserved_assumptions: str = Field(min_length=16, max_length=2400)
    validation_plan: str = Field(min_length=16, max_length=2400)
    build_experiments: list[str] = Field(default_factory=list, max_length=16)


class DevelopmentService(_DevelopmentServiceBase):
    def solver_development_policy(self):
        """Never infer new permission for a study created before this policy existed."""
        return self.manifest.get("solver_development_policy") or dict(
            allowed=None, source="saved_operator_instructions"
        )

    def validate_development(self, development):
        from .research_methods import experiment_ids

        value = SolverDevelopment.model_validate(development).model_dump()
        parent = value["parent_capability"]
        if parent is not None and parent not in self.capability_hashes():
            raise ValueError("Choose a registered parent capability for solver development")
        value["build_experiments"] = experiment_ids(value["build_experiments"], "build_experiments")
        for identifier in value["build_experiments"]:
            record = self._read("experiments", identifier)
            if record["status"] in {"queued", "running"}:
                raise ValueError("Wait for the recorded build before registering its result")
        return value

    def solver_development_status(self, *, compact=False):
        methods = self._all("methods")
        builds = []
        for record in self._all("capability_additions"):
            reviews = [
                {k: m.get(k) for k in ("id", "scope", "status")}
                | {
                    "decision": (m.get("verdict") or {}).get("decision"),
                    "source": m["binding"]["source"],
                }
                for m in methods
                if m["binding"]["capability"] == record["name"]
                and m["binding"]["runtime_sha256"] == record["runtime_sha256"]
            ]
            builds.append(
                dict(
                    name=record["name"],
                    runtime_sha256=record["runtime_sha256"],
                    registration_path="capability_additions/"
                    + fingerprint(record["name"])
                    + ".json",
                    created_at=record["created_at"],
                    development=record.get("development"),
                    method_reviews=reviews,
                    qualification_scope="Applies to the reviewed method and scope",
                )
            )
        builds.sort(key=lambda r: r["created_at"], reverse=True)
        omitted = 0
        if compact:
            omitted = max(0, len(builds) - 8)
            builds = builds[:8]
            for build in builds:
                if build["development"]:
                    build["development"] = {
                        k: v[:600] if isinstance(v, str) else v
                        for k, v in build["development"].items()
                    }
        return dict(policy=self.solver_development_policy(), builds=builds, omitted_builds=omitted)


def development_guidance(
    policy, *, has_capabilities: bool | None = None, reference_guide: bool = False
):
    allowed = policy["allowed"]
    if (
        not reference_guide
        and lean_autonomous_safe_enabled()
        and (allowed is False or has_capabilities is False)
    ):
        return ""
    if allowed is True:
        permission = "Experimental solver development is ALLOWED in separate private source forks."
    elif allowed is False:
        permission = (
            "Experimental solver development is DISABLED. Inspect solver source read-only and "
            "use the supplied implementations; do not build replacement solver implementations. "
            "Experiment and analysis scripting remains available."
        )
    else:
        permission = (
            "This older study retains its saved operator instructions for solver development; "
            "no new source-editing permission is inferred."
        )
    return (
        permission
        + """
- Keep the reference installation untouched; only the worker edits private source forks.
- Before building, log the defect or scientific need, preserved assumptions, and validation
  plan in `lab.note(kind='implementation' or 'next_test')`.
- Register each modified build under a new capability name with provenance metadata, e.g.:
  `development={'parent_capability': 'reference-alias', 'change_type': 'numerical',
  'rationale': '...', 'preserved_assumptions': '...', 'validation_plan': '...'}`
  (`change_type` is `'numerical'`, `'physical'`, or `'diagnostic'`; optional
  `build_experiments` takes completed `exp_...` IDs).
- Numerical fixes should solve the declared equations more accurately; changes to physical
  assumptions require a declared variant and, outside the root claim, a committed branch.
- Preserve failed controls and pass independent boundary, conservation, and accuracy checks
  before using a modified solver for hypothesis evidence.
"""
    )
