"""Size the MCP text block exactly once and allocate ADR-D3 P0 within that frame."""

from contextvars import ContextVar
from dataclasses import dataclass

from ecos_agent.security.budget_compaction import (
    _P0_SCALAR_CAPS,
    BUSINESS_PAYLOAD_BUDGET_BYTES,
    P0_BUDGET_BYTES,
    REPAIR_CARD_BUDGET_BYTES,
    _clip_canonical_code,
    _clip_utf8,
    _compact_diagnostic_summary_p0,
    _compact_ecos_error_core_p0,
    _compact_repair_card_p0,
    _utf8_bytes,
    json_text,
)

MAX_ID_BYTES = 1024
wire_request_id: ContextVar[object] = ContextVar("wire_request_id", default="0" * 36)
# Outside a live transport, leave enough room for either framing mode.
content_length_framed = ContextVar("content_length_framed", default=True)


class WireBudgetExceeded(ValueError):
    """The frame cannot hold even the mandatory diagnostic identity."""


def tool_result(text: str, is_error: bool) -> dict[str, object]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def rpc_result(request_id: object, result: object) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


@dataclass(frozen=True)
class WireAllowance:
    """Remaining bytes *after* JSON escaping, inside the emitted text string."""

    escaped_bytes: int

    @classmethod
    def for_tool(cls, max_bytes: int, is_error: bool = False) -> "WireAllowance":
        body = max_bytes - 1  # newline
        if content_length_framed.get():
            body = max_bytes - len(f"Content-Length: {max_bytes}\r\n\r\n")
            # The body may have one fewer decimal digit than the complete frame.
            if body + 1 + len(f"Content-Length: {body + 1}\r\n\r\n") <= max_bytes:
                body += 1
        empty = rpc_result(wire_request_id.get(), tool_result("", is_error))
        return cls(body - _utf8_bytes(empty))

    def admits_call(self) -> bool:
        # Reserve space for a compact identity and halt reason or a measurement summary.
        return self.escaped_bytes >= 256 and _utf8_bytes(wire_request_id.get()) <= MAX_ID_BYTES

    def fits(self, text: str) -> bool:
        return (
            len(text.encode()) <= BUSINESS_PAYLOAD_BUDGET_BYTES
            and _utf8_bytes(text) - 2 <= self.escaped_bytes
        )

    def fits_p0(self, payload: dict) -> bool:
        text = json_text(payload)
        return len(text.encode()) <= P0_BUDGET_BYTES and self.fits(text)


def _identity(src: dict, wire: WireAllowance) -> dict:
    """Reserve identity and the circuit breaker before spending bytes on the message."""
    raw = src.get("ecos_error")
    routing = src.get("routing")
    if not isinstance(raw, dict):
        return {}
    core = _compact_ecos_error_core_p0(raw, 8)
    for key in ("request_id", "trace_id"):
        core.pop(key, None)
    result: dict = {"ecos_error": core}
    if src.get("status") in ("failed", "resource_limit", "sta_failed"):
        result["status"] = src["status"]
    if isinstance(routing, dict) and routing.get("halt_reason"):
        # When the ID consumes nearly the whole frame the halt itself is mandatory.
        result["routing"] = {"halt_reason": routing["halt_reason"]}
    if not wire.fits_p0(result):
        core["message"] = "Error"
    if not wire.fits_p0(result):
        # Do not present a partial object as a complete v1 envelope.
        result.pop("ecos_error")
        result.update({k: core[k] for k in ("code", "occurrence_id", "category", "retryable")})
    if not wire.fits_p0(result):
        result.pop("status", None)
    if not wire.fits_p0(result):
        raise WireBudgetExceeded
    if "routing" in result and isinstance(routing, dict):
        for key in (
            "max_auto_tier",
            "max_retries",
            "escalation_mode",
            "automatic_allowed",
            "playbook",
        ):
            if key in routing:
                expanded = {**result["routing"], key: routing[key]}
                if wire.fits_p0({**result, "routing": expanded}):
                    result["routing"] = expanded
    return result


def compact_p0(
    src: dict, raw_src: dict, wire: WireAllowance, original_bytes: int, max_bytes: int
) -> dict:
    result = _identity(src, wire)

    def add(key: str, value: object) -> bool:
        if not wire.fits_p0({**result, key: value}):
            return False
        result[key] = value
        return True

    def scalar(key: str) -> None:
        value = src.get(key)
        if isinstance(value, str):
            if key == "code" and value != "UNRESOLVED_MACRO_GEOMETRY":
                value = _clip_canonical_code(value)
            else:
                value = _clip_utf8(value, _P0_SCALAR_CAPS[key])
        if isinstance(value, (str, int, float, bool)) and key not in result:
            add(key, value)

    scalar("status")
    add("truncated", True)
    routing = src.get("routing")
    if isinstance(routing, dict) and "routing" not in result:
        add("routing", routing)
    scalar("code")
    scalar("occurrence_id")
    producer = src.get("producer")
    if isinstance(producer, dict) and producer.get("rule_maturity") in (
        "canonical",
        "experimental",
    ):
        add("producer", {"rule_maturity": producer["rule_maturity"]})
    if "ecos_error" in result:
        raw = src["ecos_error"]
        diagnostic = raw.get("diagnostic")
        if isinstance(diagnostic, dict):
            for limit in (200, 96, 32, 16):
                diag = _compact_diagnostic_summary_p0(diagnostic, limit)
                if add("ecos_error", {**result["ecos_error"], "diagnostic": diag}):
                    break
        for limit in (160, 120, 64, 32, 16):
            message = _compact_ecos_error_core_p0(raw, limit)["message"]
            if add("ecos_error", {**result["ecos_error"], "message": message}):
                break

    add("original_bytes", original_bytes)
    add("max_bytes", max_bytes)
    # Use the raw card so oversized early facts cannot crowd out later fitting ones.
    for key in ("repair_card", "action"):
        card = raw_src.get(key)
        if not isinstance(card, dict):
            continue
        room = min(
            REPAIR_CARD_BUDGET_BYTES, P0_BUDGET_BYTES - _utf8_bytes({**result, key: None}) + 4
        )
        while room >= 2:
            if add(key, _compact_repair_card_p0(card, room)):
                break
            room //= 2
    if "ecos_error" in result:
        core = _compact_ecos_error_core_p0(src["ecos_error"])
        for key in ("request_id", "trace_id"):
            if key in core:
                add("ecos_error", {**result["ecos_error"], key: core[key]})
    for key in ("fingerprint", "request_id", "trace_id"):
        scalar(key)
    add("hint", "Structured payload trimmed to fit MCP wire budget.")
    if not wire.fits_p0(result):
        raise WireBudgetExceeded
    return result
