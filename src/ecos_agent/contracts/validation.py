"""Validate the contract's JSON Schema subset before any handler runs."""

import sys
from typing import Any

Arguments = dict[str, Any]


class ValidationError(ValueError):
    """Input is outside the supported schema."""


def _validate_value(name: str, value: Any, schema: dict[str, Any]) -> None:
    kind = schema.get("type")
    valid = True
    if "enum" in schema:
        valid = value in schema["enum"]
    elif kind == "string":
        valid = isinstance(value, str) and schema.get("minLength", 0) <= len(value) <= schema.get(
            "maxLength", len(value)
        )
        if valid:
            valid = "\0" not in value and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value)
    elif kind == "boolean":
        valid = type(value) is bool
    elif kind == "integer":
        valid = type(value) is int and schema.get("minimum", 0) <= value <= schema.get(
            "maximum", value
        )
    elif kind == "number":
        valid = type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max
    elif kind == "array":
        valid = isinstance(value, list) and (
            schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value))
        )
        if valid:
            for index, item in enumerate(value):
                _validate_value(f"{name}[{index}]", item, schema["items"])
    elif kind == "object":
        if not isinstance(value, dict):
            raise ValidationError(f"Invalid argument: {name}")
        validate_object(name, value, schema)
    if not valid:
        raise ValidationError(f"Invalid argument: {name}")


def validate_object(name: str, value: Arguments, schema: dict[str, Any]) -> None:
    properties = schema.get("properties", {})
    missing = set(schema.get("required", ())) - value.keys()
    for rule in schema.get("allOf", []):
        if all(value.get(k) in v["enum"] for k, v in rule["if"]["properties"].items()):
            missing.update(set(rule["then"]["required"]) - value.keys())
    unknown = value.keys() - properties.keys()
    if missing or (schema.get("additionalProperties") is False and unknown):
        message = (
            f"Invalid argument: {name}" if name else "Tool arguments do not match the input schema"
        )
        raise ValidationError(message)
    for key, item in value.items():
        if key in properties:
            _validate_value(f"{name}.{key}" if name else key, item, properties[key])
