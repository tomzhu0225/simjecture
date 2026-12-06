"""DSH-compatible wire schemas and tool catalog for the Simjecture MCP bridge.

The DSH MCP client consumes a conservative JSON-Schema subset.  Keeping the
wire schemas as plain dictionaries here lets callers inspect the tool catalog
without importing the optional MCP SDK or the campaign kernel.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

# DSH's MCP bridge intentionally supports this small intersection of JSON
# Schema implementations.  Do not add descriptions, defaults, $defs, nullable
# type arrays, minLength, or pattern constraints to the advertised schemas.
ALLOWED_SCHEMA_KEYS = frozenset(
    {
        "object",
        "properties",
        "required",
        "additionalProperties",
        "type",
        "enum",
        "const",
        "items",
        "oneOf",
    }
)


def _string() -> dict[str, Any]:
    return {"type": "string"}


def _integer() -> dict[str, Any]:
    return {"type": "integer"}


def _boolean() -> dict[str, Any]:
    return {"type": "boolean"}


def _array(item: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": dict(item)}


def _object(properties: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {key: dict(value) for key, value in (properties or {}).items()},
        "additionalProperties": False,
    }


def _free_object() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": True}


def _nullable_string() -> dict[str, Any]:
    return {"oneOf": [_string(), {"const": None}]}


_RESEARCH_NOTE = {"research_note": _string()}
_ACTIVE_CLAIM = {"active_claim_id": _nullable_string()}
_OPERATION_ID = {"operation_id": _string()}


CLAIM_KINDS = ["scientific", "instrument", "diagnostic", "control"]
CLAIM_RELATIONS = [
    "repairs",
    "refines",
    "alternate",
    "diagnostic_of",
    "instrument_of",
    "control_for",
    "succeeds",
]
CLAIM_STATUSES = [
    "supported",
    "weakened",
    "falsified",
    "superseded",
    "unresolved",
    "instrument_limited",
]
CAPABILITY_STAGES = ["workbench", "evidence"]
EVIDENCE_PURPOSES = ["claim_decision", "terminal_record"]

# These calls change durable campaign state.  Every one carries an explicit
# caller-owned id so a DSH retry can replay the same operation safely.
MUTATING_TOOLS = frozenset(
    {
        "register_claim",
        "register_evidence_contract",
        "link_claim_evidence",
        "close_claim",
        "materialize_skill",
        "search_literature",
        "write_workspace_file",
        "run_python",
        "run_workbench_capability",
        "run_evidence_capability",
        "record_terminal_observation",
        "cancel_job",
        "record_adjudication",
        "finalize_campaign",
    }
)


_VALIDATION_CHECK = _object(
    {
        "aspect": _nullable_string(),
        "json_path": _string(),
        "expected_value": {
            "oneOf": [
                _string(),
                _integer(),
                {"type": "number"},
                _boolean(),
                {"const": None},
            ]
        },
    }
)
_EXECUTION_BINDING = _object(
    {
        "capability": _string(),
        "program_path": _string(),
        "program_sha256": _nullable_string(),
        "commissioning_argv": _array(_string()),
        "allowed_scientific_argv": _array(_array(_string())),
    }
)
_ARTIFACT_INPUT = _object(
    {
        "path": _string(),
        "sha256": _string(),
    }
)
_ARTIFACT_INPUT["required"] = ["path", "sha256"]
_REPAIR_CONTEXT = _object(
    {
        "counterexample_paths": _array(_string()),
        "accommodation": _string(),
        "semantic_change": _string(),
        "falsification_condition": _string(),
    }
)
_JUDGE_VERDICT = _object(
    {
        "claim_id": _string(),
        "contract_version": _integer(),
        "decision": {"enum": ["sufficient", "insufficient"]},
        "scientific_disposition": {
            "oneOf": [
                {
                    "enum": [
                        "supported",
                        "falsified",
                        "instrument_limited",
                        "unresolved",
                    ]
                },
                {"const": None},
            ]
        },
        "claim_tested": _boolean(),
        "contract_preserves_claim_semantics": _boolean(),
        "rationale": _string(),
        "evidence_gaps": _array(_string()),
        "next_test": _nullable_string(),
    }
)
_JUDGE_VERDICT["required"] = [
    "claim_id",
    "contract_version",
    "decision",
    "scientific_disposition",
    "claim_tested",
    "contract_preserves_claim_semantics",
    "rationale",
    "evidence_gaps",
    "next_test",
]


# Only these keys are sent over the wire.  Descriptions live in TOOL_DESCRIPTIONS
# because descriptions are not part of the DSH-compatible schema subset.
TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "snapshot": _object(
        {
            "view": {"enum": ["summary", "instruction", "full"]},
        }
    ),
    "register_claim": _object(
        {
            "claim_id": _string(),
            "statement": _string(),
            "kind": {"enum": CLAIM_KINDS},
            "relation": {"enum": CLAIM_RELATIONS},
            "parent_id": _string(),
            "rationale": _string(),
            "repair": {"oneOf": [_REPAIR_CONTEXT, {"const": None}]},
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "register_evidence_contract": _object(
        {
            "claim_id": _string(),
            "evidence_purpose": {"enum": EVIDENCE_PURPOSES},
            "observable": _string(),
            "expected_outcomes": _string(),
            "decision_rule": _string(),
            "required_observation": _string(),
            "uncertainty_criterion": _string(),
            "inconclusive_conditions": _string(),
            "validation_checks": _array(_VALIDATION_CHECK),
            "execution_binding": {"oneOf": [_EXECUTION_BINDING, {"const": None}]},
            "additional_execution_bindings": _array(_EXECUTION_BINDING),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "link_claim_evidence": _object(
        {
            "claim_id": _string(),
            "path": _string(),
            "note": _string(),
            "observation_sufficient": _boolean(),
            "observation_note": _string(),
            "commissioning_claim_id": _nullable_string(),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "close_claim": _object(
        {
            "claim_id": _string(),
            "status": {"enum": CLAIM_STATUSES},
            "reason": _string(),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "claims": _object(
        {
            "view": {"enum": ["summary", "role", "full"]},
            "claim_ids": _array(_string()),
            "parent_id": _nullable_string(),
            "offset": _integer(),
            "limit": _integer(),
        }
    ),
    "list_skills": _object({}),
    "read_skill": _object(
        {
            "skill": _string(),
            "path": _nullable_string(),
            **_RESEARCH_NOTE,
        }
    ),
    "materialize_skill": _object(
        {
            "skill": _string(),
            "source_path": _string(),
            "destination_path": _string(),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "search_literature": _object(
        {
            "query": _string(),
            "purpose": _string(),
            "max_results": _integer(),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "read_workspace_image": _object({"path": _string(), **_RESEARCH_NOTE}),
    "read_workspace_file": _object(
        {
            "path": _string(),
            "start_line": _integer(),
            "line_count": _integer(),
            **_RESEARCH_NOTE,
        }
    ),
    "write_workspace_file": _object(
        {
            "path": _string(),
            "content": _string(),
            **_OPERATION_ID,
            **_RESEARCH_NOTE,
        }
    ),
    "list_workspace_files": _object(
        {
            "path": _string(),
            **_RESEARCH_NOTE,
        }
    ),
    "run_python": _object(
        {
            "argv": _array(_string()),
            "input_artifacts": _array(_ARTIFACT_INPUT),
            **_OPERATION_ID,
            **_ACTIVE_CLAIM,
            "timeout_seconds": {"oneOf": [_integer(), {"type": "number"}]},
            **_RESEARCH_NOTE,
        }
    ),
    "run_workbench_capability": _object(
        {
            "capability": _string(),
            "argv": _array(_string()),
            "input_artifacts": _array(_ARTIFACT_INPUT),
            **_OPERATION_ID,
            **_ACTIVE_CLAIM,
            "timeout_seconds": {"oneOf": [_integer(), {"type": "number"}]},
            **_RESEARCH_NOTE,
        }
    ),
    "run_evidence_capability": _object(
        {
            "capability": _string(),
            "argv": _array(_string()),
            "input_artifacts": _array(_ARTIFACT_INPUT),
            **_OPERATION_ID,
            "active_claim_id": _string(),
            "timeout_seconds": {"oneOf": [_integer(), {"type": "number"}]},
            **_RESEARCH_NOTE,
        }
    ),
    "job_status": _object({"job_id": _string(), "report": _boolean()}),
    "record_terminal_observation": _object(
        {
            "operation_id": _string(),
            "claim_id": _string(),
            "contract_version": _integer(),
            "job_ids": _array(_string()),
            "path": _string(),
            "alternatives_considered": _array(_string()),
            "feasibility_assessment": _string(),
        }
    ),
    "cancel_job": _object({"job_id": _string(), **_OPERATION_ID}),
    # These two endpoints are hidden from the researcher agent by the DSH
    # scoped tool restriction. The composite simjecture_adjudicate tool alone
    # uses them around a fresh, tool-free judge subagent.
    "prepare_adjudication": _object(
        {
            "operation_id": _string(),
            "claim_id": _string(),
            "contract_version": _integer(),
            "case_for_sufficiency": _string(),
        }
    ),
    "record_adjudication": _object(
        {
            "operation_id": _string(),
            "claim_id": _string(),
            "contract_version": _integer(),
            "case_for_sufficiency": _string(),
            "case_sha256": _string(),
            "verdict": _JUDGE_VERDICT,
            "model": _string(),
            "route": _string(),
            "judge_run_id": _string(),
            "usage": _free_object(),
        }
    ),
    "finalize_campaign": _object(
        {
            "operation_id": _string(),
            "final_answer": _string(),
        }
    ),
}


TOOL_REQUIRED: dict[str, tuple[str, ...]] = {
    "register_claim": (
        "operation_id",
        "claim_id",
        "statement",
        "kind",
        "relation",
        "parent_id",
        "rationale",
    ),
    "register_evidence_contract": (
        "operation_id",
        "claim_id",
        "evidence_purpose",
        "observable",
        "expected_outcomes",
        "decision_rule",
        "required_observation",
        "uncertainty_criterion",
        "inconclusive_conditions",
    ),
    "link_claim_evidence": (
        "operation_id",
        "claim_id",
        "path",
        "note",
        "observation_sufficient",
        "observation_note",
    ),
    "close_claim": ("operation_id", "claim_id", "status", "reason"),
    "read_skill": ("skill",),
    "materialize_skill": ("operation_id", "skill", "source_path", "destination_path"),
    "search_literature": ("operation_id", "query", "purpose"),
    "read_workspace_image": ("path",),
    "read_workspace_file": ("path",),
    "write_workspace_file": ("operation_id", "path", "content"),
    "list_workspace_files": (),
    "run_python": ("operation_id", "argv", "input_artifacts"),
    "run_workbench_capability": (
        "operation_id",
        "capability",
        "argv",
        "input_artifacts",
    ),
    "run_evidence_capability": (
        "operation_id",
        "capability",
        "argv",
        "active_claim_id",
        "input_artifacts",
    ),
    "job_status": ("job_id",),
    "record_terminal_observation": (
        "operation_id",
        "claim_id",
        "contract_version",
        "job_ids",
        "path",
        "alternatives_considered",
        "feasibility_assessment",
    ),
    "cancel_job": ("operation_id", "job_id"),
    "prepare_adjudication": (
        "operation_id",
        "claim_id",
        "contract_version",
        "case_for_sufficiency",
    ),
    "record_adjudication": (
        "operation_id",
        "claim_id",
        "contract_version",
        "case_for_sufficiency",
        "case_sha256",
        "verdict",
        "model",
        "route",
        "judge_run_id",
    ),
    "finalize_campaign": ("operation_id", "final_answer"),
}

# Keep the required list in the advertised schema as well as in the Python
# validator.  The duplicate declaration is deliberate: DSH can reject a
# malformed call before crossing the process boundary, while Python still
# validates calls made directly in tests or by another MCP client.
for _tool_name, _required in TOOL_REQUIRED.items():
    TOOL_SCHEMAS[_tool_name]["required"] = list(_required)
for _tool_name in TOOL_SCHEMAS:
    TOOL_SCHEMAS[_tool_name].setdefault("required", [])


TOOL_DESCRIPTIONS: dict[str, str] = {
    "snapshot": (
        "Read campaign state. The default summary is compact; use "
        "view=instruction when campaign_instruction_truncated is true, "
        "or view=full for full diagnostics."
    ),
    "claims": (
        "Read the claim ledger. The default summary is paged; use view=role "
        "with claim_ids for contracts and evidence, or view=full for full details."
    ),
    "register_claim": "Register a scientific, instrument, diagnostic, or control claim.",
    "register_evidence_contract": (
        "Register a claim_decision or terminal_record evidence contract "
        "before linking an observation."
    ),
    "link_claim_evidence": (
        "Link a workspace artifact to a claim and record sufficiency and provenance."
    ),
    "close_claim": "Close a claim with an explicit disposition and reason.",
    "list_skills": "List installed scientific skills.",
    "read_skill": "Read documentation from an installed skill.",
    "materialize_skill": "Copy a skill resource into the workspace.",
    "search_literature": "Search public literature metadata (reference context only).",
    "read_workspace_image": (
        "Inspect a PNG, JPEG, or WebP image from the campaign workspace. "
        "Returns image content for vision-capable models plus its hash and dimensions "
        "(max 4 MiB and 16 MP)."
    ),
    "read_workspace_file": (
        "Read a text file or a start_line/line_count window from the campaign workspace."
    ),
    "write_workspace_file": "Write a text file in the campaign workspace.",
    "list_workspace_files": "List files in the campaign workspace.",
    "run_python": (
        "Start a sandboxed Python job under a caller-chosen operation id and "
        "return its job id. Declare every pre-existing data input by path "
        "and SHA-256 (or [] when self-contained). Matching retries replay; "
        "conflicting reuse is rejected."
    ),
    "run_workbench_capability": (
        "Start an exploratory capability workbench job under a unique operation id, "
        "with every pre-existing data input declared by path and SHA-256."
    ),
    "run_evidence_capability": (
        "Start a contracted evidence capability job under a unique operation id, "
        "with every pre-existing data input declared by path and SHA-256."
    ),
    "job_status": (
        "Read one scientific job. Omit report (or set it true) for terminal "
        "diagnostics; set report=false for compact lifecycle state."
    ),
    "record_terminal_observation": (
        "Record a verified terminal observation from job receipts linked to the "
        "same scientific claim after registering a terminal_record contract. "
        "Researcher feasibility notes are labeled separately from receipt facts."
    ),
    "cancel_job": "Request cancellation of one scientific job.",
    "prepare_adjudication": (
        "Internal endpoint: freeze an evidence case for an isolated reviewer."
    ),
    "record_adjudication": (
        "Internal endpoint: commit the structured verdict returned by the isolated reviewer."
    ),
    "finalize_campaign": "Write the final campaign report after all finish gates pass.",
}


def tool_definitions() -> tuple[dict[str, Any], ...]:
    """Return fresh MCP tool definition dictionaries.

    A fresh copy prevents an SDK or caller from mutating the module-level
    catalog, which would otherwise make a later DSH reconnect advertise a
    different schema.
    """

    return tuple(
        {
            "name": name,
            "description": TOOL_DESCRIPTIONS[name],
            "inputSchema": deepcopy(TOOL_SCHEMAS[name]),
        }
        for name in TOOL_SCHEMAS
    )


# Public aliases used by lightweight integrations and tests.
MCP_TOOL_SCHEMAS = TOOL_SCHEMAS
MCP_TOOL_DEFINITIONS = tool_definitions
