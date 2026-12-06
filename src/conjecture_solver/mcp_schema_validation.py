"""Runtime schema-subset and argument validation for the Simjecture MCP bridge."""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from .mcp_schema_catalog import (
    ALLOWED_SCHEMA_KEYS,
    MUTATING_TOOLS,
    TOOL_REQUIRED,
    TOOL_SCHEMAS,
)


def _schema_error(path: str, message: str) -> ValueError:
    return ValueError(f"invalid MCP schema at {path}: {message}")


def validate_schema_subset(schema: Mapping[str, Any], *, path: str = "$schema") -> None:
    """Reject schema vocabulary outside the DSH compatibility subset."""

    if not isinstance(schema, Mapping):
        raise _schema_error(path, "schema must be an object")
    unknown = set(schema) - ALLOWED_SCHEMA_KEYS
    if unknown:
        raise _schema_error(path, f"unsupported keyword(s): {sorted(unknown)}")
    schema_type = schema.get("type")
    if schema_type is not None and schema_type not in {
        "object",
        "array",
        "string",
        "integer",
        "number",
        "boolean",
    }:
        raise _schema_error(path, f"unsupported type {schema_type!r}")
    if "required" in schema:
        required = schema["required"]
        if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
            raise _schema_error(f"{path}.required", "must be a list of strings")
    if "properties" in schema:
        properties = schema["properties"]
        if not isinstance(properties, Mapping):
            raise _schema_error(f"{path}.properties", "must be an object")
        for name, child in properties.items():
            if not isinstance(name, str):
                raise _schema_error(f"{path}.properties", "property names must be strings")
            validate_schema_subset(child, path=f"{path}.properties.{name}")
    if "items" in schema:
        validate_schema_subset(schema["items"], path=f"{path}.items")
    if "oneOf" in schema:
        choices = schema["oneOf"]
        if not isinstance(choices, list) or not choices:
            raise _schema_error(f"{path}.oneOf", "must be a non-empty list")
        for index, child in enumerate(choices):
            validate_schema_subset(child, path=f"{path}.oneOf[{index}]")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise _schema_error(f"{path}.enum", "must be a list")


def validate_catalog() -> None:
    """Validate every advertised schema at import/test time."""

    for name, schema in TOOL_SCHEMAS.items():
        validate_schema_subset(schema, path=f"tools.{name}.inputSchema")
        if schema.get("type") != "object":
            raise _schema_error(f"tools.{name}", "tool input schema must be an object")
        properties = schema.get("properties", {})
        required = set(TOOL_REQUIRED.get(name, ()))
        if not required.issubset(properties):
            missing = sorted(required - set(properties))
            raise _schema_error(
                f"tools.{name}",
                f"required property missing from schema: {missing}",
            )
        if name in MUTATING_TOOLS and "operation_id" not in required:
            raise _schema_error(
                f"tools.{name}",
                "mutating tool must require operation_id",
            )


def _matches_type(value: Any, schema_type: str) -> bool:
    if schema_type == "object":
        return isinstance(value, Mapping)
    if schema_type == "array":
        return isinstance(value, list)
    if schema_type == "string":
        return isinstance(value, str)
    if schema_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if schema_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if schema_type == "boolean":
        return isinstance(value, bool)
    return True


def _validate_shape(value: Any, schema: Mapping[str, Any], *, path: str) -> None:
    if "oneOf" in schema:
        errors: list[str] = []
        for choice in schema["oneOf"]:
            try:
                _validate_shape(value, choice, path=path)
                return
            except ValueError as error:
                errors.append(str(error))
        raise ValueError(f"{path} does not match oneOf: {errors[0] if errors else 'no choices'}")
    if "const" in schema and value != schema["const"]:
        raise ValueError(f"{path} must equal {schema['const']!r}")
    schema_type = schema.get("type")
    if schema_type is not None and not _matches_type(value, schema_type):
        raise ValueError(f"{path} must have type {schema_type}")
    enum = schema.get("enum")
    if enum is not None and value not in enum:
        raise ValueError(f"{path} must be one of {enum!r}")
    if schema_type == "object":
        missing = [key for key in schema.get("required", ()) if key not in value]
        if missing:
            raise ValueError(f"{path} missing required field(s): {', '.join(missing)}")
        properties = schema.get("properties", {})
        unknown = set(value) - set(properties)
        if schema.get("additionalProperties") is False and unknown:
            raise ValueError(f"{path} contains unsupported field(s): {sorted(unknown)}")
        for key, child in properties.items():
            if key in value:
                _validate_shape(value[key], child, path=f"{path}.{key}")
    elif schema_type == "array" and "items" in schema:
        for index, item in enumerate(value):
            _validate_shape(item, schema["items"], path=f"{path}[{index}]")


def _validate_input_bounds(name: str, value: Any, *, field: str = "arguments") -> None:
    """Apply limits that are intentionally absent from the advertised schema."""

    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name}.{field} must be finite")
    if isinstance(value, str):
        if len(value) > 16_384:
            raise ValueError(f"{name}.{field} exceeds the 16,384-character input limit")
        if "argv[" in field and ("\x00" in value or len(value) > 4_096):
            raise ValueError(f"{name}.argv contains an invalid argument")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_input_bounds(name, item, field=f"{field}[{index}]")
        return
    if not isinstance(value, Mapping):
        return
    for key, child in value.items():
        child_field = f"{field}.{key}"
        if key in {"path", "source_path", "destination_path", "program_path"}:
            if not isinstance(child, str) or not child or "\x00" in child:
                raise ValueError(f"{name}.{key} must be a non-empty path without NUL")
            path = PurePosixPath(child)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"{name}.{key} must stay within the relative workspace")
        elif key == "timeout_seconds":
            if (
                not isinstance(child, (int, float))
                or isinstance(child, bool)
                or child <= 0
                or child > 86_400
            ):
                raise ValueError(f"{name}.timeout_seconds must lie in (0, 86400]")
        elif key == "start_line":
            if (
                not isinstance(child, int)
                or isinstance(child, bool)
                or child < 1
                or child > 10_000_000
            ):
                raise ValueError(f"{name}.start_line must lie in [1, 10000000]")
        elif key == "line_count":
            if not isinstance(child, int) or isinstance(child, bool) or child < 1 or child > 400:
                raise ValueError(f"{name}.line_count must lie in [1, 400]")
        elif key == "operation_id":
            if not isinstance(child, str) or not child or len(child) > 256 or "\x00" in child:
                raise ValueError(f"{name}.operation_id must contain 1 to 256 non-NUL characters")
        elif key == "argv" or key.endswith("_argv"):
            if not isinstance(child, list) or not child or len(child) > 256:
                raise ValueError(f"{name}.{key} must contain 1 to 256 arguments")
        elif key == "input_artifacts":
            if not isinstance(child, list) or len(child) > 256:
                raise ValueError(f"{name}.input_artifacts must contain at most 256 entries")
        elif key == "sha256" and (
            not isinstance(child, str)
            or len(child) != 64
            or any(character not in "0123456789abcdef" for character in child)
        ):
            raise ValueError(f"{name}.sha256 must be 64 lowercase hexadecimal characters")
        _validate_input_bounds(name, child, field=child_field)


def validate_tool_arguments(name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and copy one tool call before dispatching it to the kernel.

    This intentionally complements rather than replaces the campaign's typed
    Pydantic validation.  The bridge rejects malformed JSON shapes and unsafe
    obvious inputs early, while the kernel remains authoritative for scientific
    and lifecycle invariants.
    """

    if name not in TOOL_SCHEMAS:
        raise ValueError(f"unknown scientific MCP tool {name!r}")
    if not isinstance(arguments, Mapping):
        raise ValueError("tool arguments must be a JSON object")
    copied = dict(arguments)
    required = TOOL_REQUIRED.get(name, ())
    missing = [field for field in required if field not in copied]
    if missing:
        raise ValueError(f"missing required argument(s): {', '.join(missing)}")
    _validate_shape(copied, TOOL_SCHEMAS[name], path=f"{name}.arguments")
    _validate_input_bounds(name, copied)
    return copied


validate_catalog()
