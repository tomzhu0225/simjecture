"""Small, deliberately boring schemas for the Simjecture MCP bridge.

The DSH MCP client consumes a conservative JSON-Schema subset.  In particular,
it does not need (and should not be exposed to) the large Pydantic unions used by
the model-facing MVP loop.  This module therefore keeps the wire schemas as
plain dictionaries and performs the authoritative validation in Python before
an action reaches :class:`CampaignKernel`.

Keeping the schema vocabulary here also makes it possible to inspect the tool
catalog without importing the optional MCP SDK or the campaign kernel.
"""

from __future__ import annotations

from .mcp_schema_catalog import (
    ALLOWED_SCHEMA_KEYS,
    CAPABILITY_STAGES,
    CLAIM_KINDS,
    CLAIM_RELATIONS,
    CLAIM_STATUSES,
    EVIDENCE_PURPOSES,
    MCP_TOOL_DEFINITIONS,
    MCP_TOOL_SCHEMAS,
    MUTATING_TOOLS,
    TOOL_DESCRIPTIONS,
    TOOL_REQUIRED,
    TOOL_SCHEMAS,
    tool_definitions,
)
from .mcp_schema_validation import _matches_type as _matches_type
from .mcp_schema_validation import _schema_error as _schema_error
from .mcp_schema_validation import _validate_input_bounds as _validate_input_bounds
from .mcp_schema_validation import _validate_shape as _validate_shape
from .mcp_schema_validation import (
    validate_catalog,
    validate_schema_subset,
    validate_tool_arguments,
)

__all__ = [
    "ALLOWED_SCHEMA_KEYS",
    "CAPABILITY_STAGES",
    "CLAIM_KINDS",
    "CLAIM_RELATIONS",
    "CLAIM_STATUSES",
    "EVIDENCE_PURPOSES",
    "MCP_TOOL_DEFINITIONS",
    "MCP_TOOL_SCHEMAS",
    "MUTATING_TOOLS",
    "TOOL_DESCRIPTIONS",
    "TOOL_REQUIRED",
    "TOOL_SCHEMAS",
    "tool_definitions",
    "validate_catalog",
    "validate_schema_subset",
    "validate_tool_arguments",
]
