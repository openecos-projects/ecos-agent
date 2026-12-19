"""Validate ECC v1 operational errors and project only public diagnostic summary fields."""

import re

from ecos_agent.core.models import Arguments
from ecos_agent.security.budget_compaction import (
    _CANONICAL_CATEGORIES,
    _CANONICAL_CODE_RE,
    _CANONICAL_CONFIDENCES,
    _CANONICAL_DIAG_ID_RE,
    _CANONICAL_ERR_ID_RE,
    _CANONICAL_FINGERPRINT_RE,
    _CANONICAL_ORIGINS,
    _CANONICAL_RETRY_MODES,
    _CANONICAL_SEVERITIES,
    _CANONICAL_TRACE_ID_RE,
)
from ecos_agent.security.redaction import redact

_ERROR_KEYS = {
    "schema_version",
    "occurrence_id",
    "code",
    "category",
    "retryable",
    "retry_mode",
    "message",
    "request_id",
    "trace_id",
    "diagnostic",
    "details",
}
_DIAGNOSTIC_KEYS = {
    "occurrence_id",
    "fingerprint",
    "code",
    "category",
    "severity",
    "confidence",
    "origin",
    "summary",
    "outcome",
}
_OUTCOMES = {
    "execution": ("succeeded", "failed", "cancelled", "skipped", "unknown"),
    "domain": ("passed", "failed", "violated", "not_applicable", "unknown"),
    "gate": ("passed", "blocked", "failed", "not_evaluated", "not_applicable", "unknown"),
    "integrity": ("verified", "unverified", "invalid", "unknown"),
}
_LOG = re.compile(r"(?i)std(?:out|err)|traceback|stacktrace|backtrace|\bstack\b|[\r\n\x00]")


def _valid_identity(raw: Arguments, pattern: re.Pattern) -> bool:
    code, category, occurrence = (raw.get(k) for k in ("code", "category", "occurrence_id"))
    return (
        isinstance(code, str)
        and len(code) <= 96
        and bool(_CANONICAL_CODE_RE.fullmatch(code))
        and isinstance(category, str)
        and category in _CANONICAL_CATEGORIES
        and isinstance(occurrence, str)
        and bool(pattern.fullmatch(occurrence))
    )


def safe_text(value: str, limit: int) -> str:
    """Redact before clipping. Never turn a traceback or captured stream into prose."""
    if _LOG.search(value):
        return "ECC diagnostic details withheld"
    return redact(value)[:limit]


def diagnostic_summary(raw: object, *, from_record: bool = False) -> Arguments | None:
    if not isinstance(raw, dict):
        return None
    if from_record:
        raw = {key: value for key, value in raw.items() if key in _DIAGNOSTIC_KEYS}
    if raw.keys() != _DIAGNOSTIC_KEYS:
        return None
    if not _valid_identity(raw, _CANONICAL_DIAG_ID_RE):
        return None
    for key, choices in (
        ("severity", _CANONICAL_SEVERITIES),
        ("confidence", _CANONICAL_CONFIDENCES),
        ("origin", _CANONICAL_ORIGINS),
    ):
        if not isinstance(raw[key], str) or raw[key] not in choices:
            return None
    outcome = raw["outcome"]
    if (
        not isinstance(raw["fingerprint"], str)
        or not _CANONICAL_FINGERPRINT_RE.fullmatch(raw["fingerprint"])
        or not isinstance(raw["summary"], str)
        or not 1 <= len(raw["summary"]) <= 512
        or not isinstance(outcome, dict)
        or outcome.keys() != _OUTCOMES.keys()
        or any(outcome[k] not in options for k, options in _OUTCOMES.items())
    ):
        return None
    return {**raw, "summary": safe_text(raw["summary"], 512)}


def error_envelope(raw: object) -> Arguments | None:
    if not isinstance(raw, dict) or raw.keys() - _ERROR_KEYS:
        return None
    if (
        type(raw.get("schema_version")) is not int
        or raw["schema_version"] != 1
        or not _valid_identity(raw, _CANONICAL_ERR_ID_RE)
        or type(raw.get("retryable")) is not bool
        or not isinstance(raw.get("retry_mode"), str)
        or raw["retry_mode"] not in _CANONICAL_RETRY_MODES
        or not isinstance(raw.get("message"), str)
        or not 1 <= len(raw["message"]) <= 1024
    ):
        return None
    # Details can contain project paths and raw logs. Never pass them on.
    if "details" in raw and not isinstance(raw["details"], dict):
        return None
    result = {key: value for key, value in raw.items() if key != "details"}
    for key, pattern in (
        ("trace_id", _CANONICAL_TRACE_ID_RE),
        ("request_id", re.compile(r"[A-Za-z0-9._:-]{1,128}")),
    ):
        if key in raw and (not isinstance(raw[key], str) or not pattern.fullmatch(raw[key])):
            return None
    if "diagnostic" in raw:
        summary = diagnostic_summary(raw["diagnostic"])
        if summary is None:
            return None
        result["diagnostic"] = summary
    result["message"] = safe_text(raw["message"], 1024)
    return result
