"""Decode the ECC measurement CLI protocol without forwarding process output."""

import json
import math
import re
import signal
import subprocess
from itertools import islice
from uuid import uuid4

from ecos_agent.contracts.playbook_routing import route_diagnostic
from ecos_agent.core.errors import StructuredToolError
from ecos_agent.core.models import Arguments
from ecos_agent.security.error_envelope import diagnostic_summary, error_envelope

AREA_SCHEMA = "ecc-area-measurement-v1"
TIMING_SCHEMA = "ecc-timing-measurement-v1"
AREA_METRICS = (
    "mappedStdCellAreaUm2",
    "mappedStdCellCount",
    "gateEquivalentNand2",
    "nand2ReferenceAreaUm2",
)
AREA_FAILURES = ("failed", "resource_limit")
TIMING_FAILURES = (*AREA_FAILURES, "sta_failed")
MEASUREMENT_LIMIT = 4 * 1024 * 1024
_SIGNALS = {
    -signal.SIGSEGV: "tool.segfault",
    -signal.SIGABRT: "tool.abort",
    -signal.SIGILL: "tool.illegal_instruction",
    -signal.SIGFPE: "tool.floating_point_exception",
}
if hasattr(signal, "SIGBUS"):
    _SIGNALS[-signal.SIGBUS] = "tool.bus_error"
_ERRORS = {
    "tool.not_available": (
        "external_dependency",
        "with_changes",
        "ECC CLI unavailable. Install ECC or set --ecc-bin.",
    ),
    "diagnostic.contract_invalid": ("contract", "never", "Invalid ECC measurement document"),
    "validation.invalid_input": ("validation", "with_changes", "Invalid ECC measurement arguments"),
    "resource.wall_timeout": ("resource", "with_resources", "ECC command timed out"),
    "operation.cancelled": ("engine_internal", "never", "ECC measurement cancelled"),
    "operation.compilation_failed": ("domain_gate", "with_changes", "ECC synthesis or STA failed"),
    "mcp.wire_budget_exceeded": (
        "contract",
        "with_changes",
        "Measurement exceeds the response budget",
    ),
}
_UNSUPPORTED = re.compile(
    r"no such command|(?:unknown|unrecognized|unsupported) (?:sub)?command|invalid choice",
    re.IGNORECASE,
)
_WARNING_TEXT = {
    "check mapping",
    "unresolved_blackbox",
    "unmapped_memory",
    "no_constrained_paths",
    "resource_limit",
    "sta_failed",
    "failed",
    "partial",
}


def warnings_for_output(rows: list[str]) -> list[str]:
    # The CLI can append free-form tool logs to warnings. Only forward known summaries.
    return [w for w in rows[:16] if len(w) <= 64 and w.lower() in _WARNING_TEXT][:3]


def resource_usage(data: Arguments) -> Arguments:
    usage = data.get("resourceUsage")
    if not isinstance(usage, dict):
        return {}
    return {
        k: usage[k]
        for k in (
            "elapsedSec",
            "wallTimeSec",
            "wallTimeMs",
            "cpuTimeSec",
            "peakRssMb",
            "peakRssMiB",
            "peakRssBytes",
            "wallSeconds",
            "cpuSeconds",
        )
        if type(usage.get(k)) in (int, float) and 0 <= usage[k] <= 2**53 - 1
    }


def _new_envelope(code: str, message: str | None) -> Arguments:
    if code in _SIGNALS.values():
        category, retry, default = "tool_crash", "never", "ECC tool crashed"
    else:
        category, retry, default = _ERRORS[code]
    return {
        "schema_version": 1,
        "occurrence_id": "err_" + uuid4().hex,
        "code": code,
        "category": category,
        "retryable": False,
        "retry_mode": retry,
        "message": message or default,
    }


def measurement_error(
    code: str,
    message: str | None = None,
    *,
    envelope: Arguments | None = None,
    facts: Arguments | None = None,
    maturity: str | None = None,
) -> StructuredToolError:
    if envelope is None:
        envelope = _new_envelope(code, message)
    diagnostic = envelope.get("diagnostic", envelope)
    if envelope["category"] == "tool_crash" or envelope["code"] in _SIGNALS.values():
        diagnostic = envelope
    producer = {"rule_maturity": maturity} if maturity else {}
    decision = route_diagnostic({**diagnostic, "producer": producer})
    cause = envelope["code"]
    if decision.halt_reason == "stopped_tool_defect":
        envelope = {**envelope, "retryable": False, "retry_mode": "never"}
        # Keep an operational wrapper's own identity even when its summary is later trimmed.
        if diagnostic["code"] in _SIGNALS.values() and diagnostic.get("confidence") == "confirmed":
            cause = diagnostic["code"]
    payload = {
        "code": cause,
        "error": envelope["message"],
        "ecos_error": envelope,
        "routing": decision.as_dict(),
        **(facts or {}),
    }
    if producer:
        payload["producer"] = producer
    return StructuredToolError(envelope["message"], payload)


def invalid_document(message: str = "Invalid ECC measurement document") -> StructuredToolError:
    return measurement_error("diagnostic.contract_invalid", message)


def invalid_input(message: str) -> StructuredToolError:
    return measurement_error("validation.invalid_input", message)


def _object(pairs: list[tuple[str, object]]) -> Arguments:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return obj


def _document(text: str, limit: int) -> Arguments | None:
    if not text or len(text) > limit or len(text.encode("utf-8", "replace")) > limit:
        return None
    try:
        data = json.loads(text, object_pairs_hook=_object)
        if not isinstance(data, dict):
            return None
        # Bound decoded depth, node count, non-finite numbers and invalid Unicode.
        stack = [(data, 0)]
        remaining = 150_000
        while stack:
            item, depth = stack.pop()
            if depth > 32:
                return None
            if isinstance(item, (dict, list)):
                remaining -= len(item)
                if remaining < 0:
                    return None
                if isinstance(item, dict):
                    for key in item:
                        key.encode()
                    item = item.values()
                stack.extend((child, depth + 1) for child in item)
            elif isinstance(item, float) and not math.isfinite(item):
                return None
            elif isinstance(item, str):
                item.encode()
        return data
    except (ValueError, RecursionError, OverflowError):
        return None


def _metrics(data: Arguments) -> Arguments:
    return {
        key: data[key]
        for key in AREA_METRICS
        if type(data.get(key)) in (int, float)
        and 0 <= data[key] <= 2**53 - 1
        and (key != "mappedStdCellCount" or type(data[key]) is int)
    }


def _failure_facts(data: Arguments, args: tuple[str, ...]) -> Arguments:
    timing = args[0] == "timing-estimate"
    schema = TIMING_SCHEMA if timing else AREA_SCHEMA
    statuses = TIMING_FAILURES if timing else AREA_FAILURES
    profiles = ("fast-timing-v1", "timing-opt-v1") if timing else ("fast-estimate-v1",)
    if (
        args[0] not in ("area-estimate", "timing-estimate")
        or data.get("schemaVersion") != schema
        or data.get("profileId") not in profiles
        or "--profile" not in args[:-1]
        or data.get("profileId") != args[args.index("--profile") + 1]
        or data.get("status") not in statuses
    ):
        raise invalid_document(f"Invalid {schema} failure")
    facts = {key: data[key] for key in ("schemaVersion", "profileId", "status")}
    top = data.get("topModule")
    if isinstance(top, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,255}", top):
        facts["topModule"] = top
    if timing:
        facts.update(postSynthSta=None, criticalPaths=[])
        area = data.get("areaMeasurement")
        if (
            isinstance(area, dict)
            and area.get("schemaVersion") == AREA_SCHEMA
            and area.get("status")
            in ("complete", "partial", "unmapped_memory", "unresolved_blackbox", *AREA_FAILURES)
        ):
            facts["areaSummary"] = {"status": area["status"], **_metrics(area)}
    else:
        facts.update(_metrics(data))
    if usage := resource_usage(data):
        facts["resourceUsage"] = usage
    warnings = data.get("warnings", [])
    if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
        raise invalid_document()
    facts["warnings"] = warnings_for_output(warnings)
    return facts


def _repair_card(data: Arguments) -> Arguments:
    # Suggestions and free-form labels are untrusted. Keep only bounded numeric evidence.
    card = data.get("repair_card")
    numbers = card.get("numeric_facts_bp") if isinstance(card, dict) else None
    if not isinstance(numbers, dict):
        return {}
    safe = {
        k: v
        for k, v in islice(numbers.items(), 128)
        if re.fullmatch(r"[A-Za-z0-9_]{1,64}", k) and type(v) is int and abs(v) < 2**53
    }
    return {"repair_card": {"numeric_facts_bp": safe}} if safe else {}


def _failure(data: Arguments, facts: Arguments, envelope: Arguments | None) -> StructuredToolError:
    code = "operation.compilation_failed"
    message = (
        "ECC measurement reached a resource limit"
        if facts.get("status") == "resource_limit"
        else None
    )
    maturity = None
    # A full v2 record travels separately. Only its validated summary and maturity may cross MCP.
    record = data.get("diagnostic", data.get("failure"))
    if isinstance(record, dict) and record.get("schema_version") == 2:
        summary = diagnostic_summary(record, from_record=True)
        if summary is None:
            raise invalid_document()
        producer = record.get("producer")
        if isinstance(producer, dict) and producer.get("rule_maturity") in (
            "canonical",
            "experimental",
        ):
            maturity = producer["rule_maturity"]
        if envelope is None:
            if summary["code"] in _SIGNALS.values() and summary["confidence"] == "confirmed":
                code, message = summary["code"], None
            envelope = _new_envelope(code, message)
        if envelope.get("diagnostic", summary) != summary:
            raise invalid_document()
        envelope = {**envelope, "diagnostic": summary}
    return measurement_error(
        code, message, envelope=envelope, facts={**facts, **_repair_card(data)}, maturity=maturity
    )


def decode_measurement(
    args: tuple[str, ...], completed: subprocess.CompletedProcess[str]
) -> Arguments:
    """Accept a measurement failure only on the CLI's documented exit-1 stdout path."""
    rc = completed.returncode
    if rc in _SIGNALS:
        raise measurement_error(_SIGNALS[rc])
    if rc in (-signal.SIGINT, -signal.SIGTERM, 130, 143):
        raise measurement_error("operation.cancelled")
    out, err = completed.stdout or "", completed.stderr or ""
    stdout = _document(out, MEASUREMENT_LIMIT)
    if rc == 0 and stdout is not None and "ecos_error" not in stdout:
        return stdout

    command = "pdk inspect" if args[0] == "pdk" else args[0]
    facts: Arguments = {}
    if stdout is not None and ("schemaVersion" in stdout or "profileId" in stdout):
        if rc != 1:
            raise invalid_document()
        facts = _failure_facts(stdout, args)

    stderr = _document(err, 65536) if rc else None
    for document in (stderr, stdout):
        if document is None or "ecos_error" not in document:
            continue
        raw = document["ecos_error"]
        if isinstance(raw, dict) and raw.get("code") in ("cli.usage_error", "cli.command_error"):
            message = raw.get("message")
            if isinstance(message, str) and _unsupported(command, message[:2048]):
                raise _unavailable(command)
            raise measurement_error("validation.invalid_input")
        envelope = error_envelope(raw)
        if envelope is None:
            raise invalid_document()
        source = (
            stdout
            if facts and stdout and ("diagnostic" in stdout or "failure" in stdout)
            else document
        )
        raise _failure(source, facts, envelope)
    if facts and stdout:
        raise _failure(stdout, facts, None)
    if rc and stdout is None:
        detail = err[:2048] or out[:2048]
        if _unsupported(command, detail):
            raise _unavailable(command)
        if rc == 2 or re.search(
            r"(?i)\b(?:invalid (?:argument|value)|usage:|no such option)", detail
        ):
            raise measurement_error("validation.invalid_input")
        if not out.strip():
            raise measurement_error("operation.compilation_failed")
    expected = {"area-estimate": AREA_SCHEMA, "timing-estimate": TIMING_SCHEMA}.get(
        command, "PDK geometry"
    )
    raise invalid_document(f"ECC returned invalid JSON or {expected} document")


def unknown_command(text: str) -> bool:
    return bool(_UNSUPPORTED.search(text[:2048]))


def _unsupported(command: str, text: str) -> bool:
    return unknown_command(text) and any(word in text.lower() for word in command.split())


def _unavailable(command: str) -> StructuredToolError:
    return measurement_error(
        "tool.not_available",
        f"Upgrade ECC or set --ecc-bin to a version supporting 'ecc {command}'.",
    )
