"""Failure decoding, routing, and budget preservation through the public registry."""

import io
import json
import signal
import subprocess
from concurrent.futures import CancelledError

import pytest

from ecos_agent.protocol.server import Server
from ecos_agent.protocol.stdio import serve
from ecos_agent.security.output_budget import json_text

AREA = "ecc_area_estimate"
TIMING = "ecc_timing_estimate"
PDK = "ecc_pdk_inspect"
FAILURE = {
    "schemaVersion": "ecc-area-measurement-v1",
    "profileId": "fast-estimate-v1",
    "status": "failed",
}
SUMMARY = {
    "occurrence_id": "diag_12345678",
    "fingerprint": "v2:" + "a" * 32,
    "code": "synthesis.top_not_found",
    "category": "validation",
    "severity": "error",
    "confidence": "confirmed",
    "origin": "native",
    "summary": "Top module missing",
    "outcome": {
        "execution": "failed",
        "domain": "not_applicable",
        "gate": "not_evaluated",
        "integrity": "unverified",
    },
}


def error(registry, name=AREA, **args):
    result = registry.call(name, args)
    text = result["content"][0]["text"]
    assert result["isError"] is True, text
    assert "PRIVATE" not in text
    payload = json.loads(text)
    assert payload["code"] == payload["ecos_error"]["code"]
    return payload


def response(registry, name, request_id, framed=True):
    server = Server(registry)
    server.dispatch("initialize", {"protocolVersion": "2025-06-18"})
    request = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }
    body = json_text(request).encode()
    frame = f"Content-Length: {len(body)}\r\n\r\n".encode() + body if framed else body + b"\n"
    out = io.BytesIO()
    serve(io.BytesIO(frame), out, server.dispatch)
    wire = out.getvalue()
    assert len(wire) <= registry.budget.max_bytes
    assert b"PRIVATE" not in wire
    return json.loads(wire.split(b"\r\n\r\n")[-1])


def assert_halt(payload):
    assert payload["ecos_error"]["retryable"] is False
    assert payload["ecos_error"]["retry_mode"] == "never"
    assert payload["routing"] == {
        "playbook": None,
        "max_auto_tier": "A0",
        "automatic_allowed": False,
        "halt_reason": "stopped_tool_defect",
        "escalation_mode": "manual_escalation",
        "max_retries": 0,
    }


@pytest.mark.parametrize("framed", [False, True])
@pytest.mark.parametrize("char", ["x", '"', "\\", "晶"])
def test_1k_frame_keeps_1024_character_crash(backend, crash_envelope, framed, char):
    registry, run = backend
    crash_envelope["message"] = char * 1024
    run.return_value = subprocess.CompletedProcess(
        [], 1, "", json.dumps({"ecos_error": crash_envelope, "stderr": "PRIVATE"})
    )
    request_id = '測"\\' * 8
    reply = response(registry(limit=1024), AREA, request_id, framed)
    assert reply["id"] == request_id and reply["result"]["isError"] is True
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert payload["truncated"] is True
    envelope = payload["ecos_error"]
    assert 0 < len(envelope["message"]) < 1024
    for key in ("code", "occurrence_id", "category", "retryable", "retry_mode", "schema_version"):
        assert envelope[key] == crash_envelope[key]
    assert_halt(payload)
    run.assert_called_once()


@pytest.mark.parametrize("name", [AREA, TIMING, PDK])
def test_native_crash_overrides_untrusted_recovery_advice(backend, name, crash_envelope):
    registry, run = backend
    envelope = {
        **crash_envelope,
        "code": "tool.abort",
        "message": "Crash",
        "diagnostic": SUMMARY,
        "details": {"stderr": "PRIVATE"},
    }
    run.return_value = subprocess.CompletedProcess(
        [],
        2,
        "PRIVATE",
        json.dumps(
            {
                "ecos_error": envelope,
                "routing": {"automatic_allowed": True},
                "action": {"label": "PRIVATE"},
                "stack": "PRIVATE",
            }
        ),
    )
    result = error(registry(), name)
    assert result["code"] == "tool.abort"
    assert result["ecos_error"]["diagnostic"] == SUMMARY
    assert_halt(result)


@pytest.mark.parametrize("request_id", ["x" * 1023, '"' * 510, "測" * 300, "\\" * 400])
def test_oversized_id_rejected_before_launch(backend, request_id):
    registry, run = backend
    reply = response(registry(limit=1024), TIMING, request_id)
    assert reply["id"] is None
    assert reply["error"]["code"] == -32600
    assert reply["error"]["data"]["code"] == "mcp.request_id_too_large"
    run.assert_not_called()


@pytest.mark.parametrize(
    "maturity, tier", [("canonical", "A2"), ("experimental", "A1"), (None, "A1")]
)
def test_measurement_record_routes_before_compaction(backend, maturity, tier):
    registry, run = backend
    producer = {"rule_maturity": maturity} if maturity else {}
    record = {**SUMMARY, "schema_version": 2, "producer": producer, "evidence": ["PRIVATE"]}
    run.return_value = subprocess.CompletedProcess(
        [], 1, json.dumps({**FAILURE, "diagnostic": record}), "PRIVATE"
    )
    full = error(registry())
    assert full["ecos_error"]["diagnostic"] == SUMMARY
    assert full.get("producer", {}) == producer
    compact = error(registry(limit=1024))
    for result in (full, compact):
        assert result["status"] == "failed"
        assert result["routing"]["playbook"] == "synthesis_and_timing"
        assert result["routing"]["automatic_allowed"] is (maturity == "canonical")
        assert result["routing"]["max_auto_tier"] == tier


def test_summary_without_producer_does_not_authorize_automatic_action(backend, crash_envelope):
    registry, run = backend
    envelope = {
        **crash_envelope,
        "code": "operation.compilation_failed",
        "category": "domain_gate",
        "message": "Failed",
        "diagnostic": SUMMARY,
    }
    run.return_value = subprocess.CompletedProcess(
        [], 1, json.dumps(FAILURE), json.dumps({"ecos_error": envelope})
    )
    result = error(registry())
    assert result["status"] == "failed"
    assert result["ecos_error"] == envelope
    assert result["routing"]["playbook"] == "synthesis_and_timing"
    assert result["routing"]["automatic_allowed"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {"code": None},
        {"code": "bad"},
        {"occurrence_id": "invalid"},
        {"category": "PRIVATE"},
        {"schema_version": True},
        {"retryable": "false"},
        {"retry_mode": "maybe"},
        {"message": "a" * 1025},
        {"private_field": "PRIVATE"},
        {"diagnostic": {}},
        {"diagnostic": {**SUMMARY, "stack": "PRIVATE"}},
        {"diagnostic": {**SUMMARY, "fingerprint": "wrong"}},
        {"diagnostic": {**SUMMARY, "outcome": {**SUMMARY["outcome"], "extra": "PRIVATE"}}},
    ],
)
def test_invalid_operational_envelope_is_not_forwarded(backend, crash_envelope, bad):
    registry, run = backend
    run.return_value = subprocess.CompletedProcess(
        [], 1, "", json.dumps({"ecos_error": {**crash_envelope, **bad}})
    )
    result = error(registry())
    assert result["code"] == "diagnostic.contract_invalid"
    assert result["ecos_error"]["occurrence_id"] != crash_envelope["occurrence_id"]


@pytest.mark.parametrize(
    "name, rc, changes",
    [
        (AREA, 1, {"status": "complete"}),
        (AREA, 1, {"status": "sta_failed"}),
        (AREA, 1, {"schemaVersion": "ecc-timing-measurement-v1"}),
        (AREA, 1, {"profileId": "other"}),
        (AREA, 2, {}),
        (AREA, 1, {"warnings": [{}]}),
        (TIMING, 1, {}),
        (TIMING, 1, {"schemaVersion": "ecc-timing-measurement-v1", "profileId": "timing-opt-v1"}),
        (PDK, 1, {}),
    ],
)
def test_exit_one_is_command_profile_and_status_specific(backend, name, rc, changes):
    registry, run = backend
    run.return_value = subprocess.CompletedProcess(
        [], rc, json.dumps({**FAILURE, **changes}), "PRIVATE"
    )
    result = error(registry(), name)
    assert result["code"] == "diagnostic.contract_invalid"
    assert "status" not in result


@pytest.mark.parametrize(
    "text",
    [
        "PRIVATE",
        '{"status":"failed","status":"failed"}',
        "null",
        "[]",
        '{"x": 1e400}',
        '{"v": "\\ud800"}',
        '{"x":' + "[" * 40 + "1" + "]" * 40 + "}",
        json.dumps({**FAILURE, "log": "x" * (4 * 1024 * 1024)}),
    ],
    ids=["raw", "duplicate", "null", "array", "infinite", "surrogate", "deep", "oversized"],
)
def test_bad_documents_fail_closed(backend, text):
    registry, run = backend
    run.return_value = subprocess.CompletedProcess([], 1, text, "PRIVATE")
    assert error(registry())["code"] == "diagnostic.contract_invalid"


@pytest.mark.parametrize(
    "rc, stderr, expected",
    [
        (-signal.SIGSEGV, "PRIVATE", "tool.segfault"),
        (-signal.SIGABRT, "PRIVATE", "tool.abort"),
        (-signal.SIGINT, "PRIVATE", "operation.cancelled"),
        (130, "PRIVATE", "operation.cancelled"),
        (2, "Invalid value for --clock PRIVATE", "validation.invalid_input"),
        (1, "SIGSEGV PRIVATE", "operation.compilation_failed"),
    ],
)
def test_command_error_mapping(backend, rc, stderr, expected):
    registry, run = backend
    run.return_value = subprocess.CompletedProcess([], rc, "", stderr)
    result = error(registry())
    assert result["code"] == expected
    if rc in (-signal.SIGSEGV, -signal.SIGABRT):
        assert_halt(result)


@pytest.mark.parametrize(
    "exception, code",
    [
        (FileNotFoundError("PRIVATE"), "tool.not_available"),
        (CancelledError("PRIVATE"), "operation.cancelled"),
        (subprocess.TimeoutExpired("PRIVATE", 90, output="PRIVATE"), "resource.wall_timeout"),
    ],
)
def test_launch_error_mapping(backend, exception, code):
    registry, run = backend
    run.side_effect = exception
    assert error(registry(), PDK)["code"] == code


def test_measurement_arguments_and_pdk_availability(backend):
    registry, run = backend
    assert error(registry(), AREA, projectId="../PRIVATE")["code"] == "validation.invalid_input"
    assert error(registry(), AREA, topModule="--bad")["code"] == "validation.invalid_input"
    assert error(registry(), TIMING, no_clock=True, clock="c")["code"] == "validation.invalid_input"
    assert error(registry(), PDK, pdk="../pdk")["code"] == "validation.invalid_input"
    run.assert_not_called()
    run.return_value = subprocess.CompletedProcess([], 2, "", "No such command 'inspect'. PRIVATE")
    assert error(registry(), PDK)["code"] == "tool.not_available"


def test_confirmed_native_measurement_failure_keeps_code_and_halt(backend):
    registry, run = backend
    record = {
        **SUMMARY,
        "schema_version": 2,
        "code": "tool.floating_point_exception",
        "category": "tool_crash",
        "producer": {"rule_maturity": "experimental"},
        "evidence": [{"stderr": "PRIVATE"}],
    }
    run.return_value = subprocess.CompletedProcess(
        [], 1, json.dumps({**FAILURE, "failure": record}), "PRIVATE"
    )
    result = error(registry(limit=1024))
    assert result["code"] == "tool.floating_point_exception"
    assert result["producer"] == {"rule_maturity": "experimental"}
    assert result["status"] == "failed"
    assert_halt(result)


def test_measurement_status_survives_long_id(backend):
    registry, run = backend
    run.return_value = subprocess.CompletedProcess(
        [], 1, json.dumps({**FAILURE, "status": "resource_limit"}), "PRIVATE"
    )
    request_id = '"' * 319
    reply = response(registry(limit=1024), AREA, request_id)
    assert reply["id"] == request_id and reply["result"]["isError"]
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert payload["status"] == "resource_limit"
    assert payload["ecos_error"]["code"] == "operation.compilation_failed"


def test_crash_halt_survives_long_id_and_escaped_message(backend, crash_envelope):
    registry, run = backend
    envelope = {**crash_envelope, "message": '"' * 1024}
    run.return_value = subprocess.CompletedProcess([], 1, "", json.dumps({"ecos_error": envelope}))
    request_id = '"' * 319
    reply = response(registry(limit=1024), TIMING, request_id)
    assert reply["id"] == request_id and reply["result"]["isError"]
    payload = json.loads(reply["result"]["content"][0]["text"])
    for key in ("code", "occurrence_id", "category", "retryable"):
        assert payload["ecos_error"][key] == envelope[key]
    assert payload["routing"]["halt_reason"] == "stopped_tool_defect"


def test_envelope_strips_streams_stacks_and_credentials(backend, crash_envelope):
    registry, run = backend
    envelope = {
        **crash_envelope,
        "message": "apiKey=PRIVATE accessToken=PRIVATE sk-PRIVATE",
        "diagnostic": {**SUMMARY, "summary": "Traceback: PRIVATE"},
        "details": {"stderr": "PRIVATE"},
    }
    run.return_value = subprocess.CompletedProcess(
        [],
        2,
        "PRIVATE",
        json.dumps(
            {
                "ecos_error": envelope,
                "stdout": "PRIVATE",
                "stack": "PRIVATE",
                "repair_card": {"label": "PRIVATE", "action": "PRIVATE"},
            }
        ),
    )
    payload = error(registry(), PDK)
    assert payload["ecos_error"]["occurrence_id"] == envelope["occurrence_id"]
    assert "[redacted]" in payload["ecos_error"]["message"]
    assert "details" not in payload["ecos_error"]
    assert "repair_card" not in payload


def test_compact_wrapper_keeps_confirmed_crash_cause(backend, crash_envelope):
    registry, run = backend
    envelope = {
        **crash_envelope,
        "code": "operation.compilation_failed",
        "category": "domain_gate",
        "diagnostic": {**SUMMARY, "code": "tool.segfault", "category": "tool_crash"},
    }
    run.return_value = subprocess.CompletedProcess([], 1, "", json.dumps({"ecos_error": envelope}))
    reply = response(registry(limit=1024), TIMING, 7)
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert payload["code"] == "tool.segfault"
    assert payload["ecos_error"]["code"] == "operation.compilation_failed"
    assert payload["ecos_error"]["occurrence_id"] == envelope["occurrence_id"]
    assert_halt(payload)
