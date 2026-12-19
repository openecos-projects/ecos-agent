import json
import re
from contextvars import ContextVar


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


MAX_TOOL_BYTES = 16 * 1024
BUSINESS_PAYLOAD_BUDGET_BYTES = 5000
P0_BUDGET_BYTES = 1536
REPAIR_CARD_BUDGET_BYTES = 512
P1_BUDGET_BYTES = 1968
P2_BUDGET_BYTES = 1024
P3_BUDGET_BYTES = 472
MAX_NUMERIC_FACTS_BP = 8
_P0_KEYS = (
    "code",
    "occurrence_id",
    "fingerprint",
    "request_id",
    "trace_id",
    "status",
    "ecos_error",
    "repair_card",
    "action",
)
wire_request_id: ContextVar[object] = ContextVar("wire_request_id", default="0" * 36)


def _clip_utf8(value: str, max_bytes: int) -> str:
    """Clip string on Unicode scalar boundaries by JSON-serialized UTF-8 bytes (F08 / R6-09)."""
    if max_bytes <= 0:
        return ""
    if len(json_text(value).encode("utf-8")) - 2 <= max_bytes:
        return value
    out = []
    used = 0
    for ch in value:
        ch_bytes = len(json_text(ch).encode("utf-8")) - 2
        if used + ch_bytes > max_bytes:
            break
        out.append(ch)
        used += ch_bytes
    return "".join(out)


_P0_SCALAR_CAPS: dict[str, int] = {
    "code": 96,
    "occurrence_id": 72,
    "fingerprint": 80,
    "request_id": 64,
    "trace_id": 64,
    "status": 64,
}
_CANONICAL_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_CANONICAL_ERR_ID_RE = re.compile(r"^err_[A-Za-z0-9_-]{8,64}$")
_CANONICAL_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_CANONICAL_DIAG_ID_RE = re.compile(r"^diag_[A-Za-z0-9_-]{8,64}$")
_CANONICAL_FINGERPRINT_RE = re.compile(r"^v2:[0-9a-f]{32}$")
_CANONICAL_CATEGORIES = frozenset(
    {
        "validation",
        "domain_gate",
        "tool_crash",
        "resource",
        "concurrency",
        "contract",
        "auth_security",
        "quota",
        "external_dependency",
        "engine_internal",
    }
)
_CANONICAL_RETRY_MODES = frozenset(
    {
        "never",
        "transient",
        "after_reset",
        "with_changes",
        "with_resources",
        "reconcile_remote",
    }
)
_CANONICAL_SEVERITIES = frozenset({"info", "warning", "error", "blocker"})
_CANONICAL_CONFIDENCES = frozenset({"confirmed", "likely", "unknown"})
_CANONICAL_ORIGINS = frozenset({"native", "runtime_fact", "unknown"})


def _utf8_bytes(obj: object) -> int:
    return len(json_text(obj).encode("utf-8"))


def _clip_canonical_code(raw: object, max_bytes: int = 96) -> str:
    if not isinstance(raw, str):
        return "engine.unknown_error"
    if len(raw.encode("utf-8")) <= max_bytes and _CANONICAL_CODE_RE.match(raw):
        return raw
    clipped = _clip_utf8(raw, max_bytes).rstrip(".")
    if _CANONICAL_CODE_RE.match(clipped):
        return clipped
    return "diagnostic.code_truncated"


def _normalize_err_occurrence_id(raw: object) -> str:
    if isinstance(raw, str) and _CANONICAL_ERR_ID_RE.match(raw):
        return raw
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw) if isinstance(raw, str) else ""
    if cleaned.startswith("err_"):
        cleaned = cleaned[4:]
    body = (cleaned if len(cleaned) >= 8 else f"{cleaned}compacted00")[:64]
    return f"err_{body}"


def _compact_ecos_error_core_p0(raw: dict, max_message_bytes: int = 160) -> dict:
    category = (
        raw["category"]
        if isinstance(raw.get("category"), str) and raw["category"] in _CANONICAL_CATEGORIES
        else "engine_internal"
    )
    retry_mode = (
        raw["retry_mode"]
        if isinstance(raw.get("retry_mode"), str) and raw["retry_mode"] in _CANONICAL_RETRY_MODES
        else "never"
    )
    raw_msg = (
        raw["message"]
        if isinstance(raw.get("message"), str) and raw["message"]
        else "Error payload compacted."
    )
    message = _clip_utf8(raw_msg, max(16, max_message_bytes)) or "Error"
    compact: dict = {
        "schema_version": 1,
        "occurrence_id": _normalize_err_occurrence_id(raw.get("occurrence_id")),
        "code": _clip_canonical_code(raw.get("code"), 96),
        "category": category,
        "retryable": bool(raw.get("retryable", False)),
        "retry_mode": retry_mode,
        "message": message,
    }
    if isinstance(raw.get("request_id"), str) and raw["request_id"]:
        compact["request_id"] = _clip_utf8(raw["request_id"], 64)
    if isinstance(raw.get("trace_id"), str) and _CANONICAL_TRACE_ID_RE.match(raw["trace_id"]):
        compact["trace_id"] = raw["trace_id"]
    return compact


def _compact_diagnostic_summary_p0(raw: dict, max_summary_bytes: int) -> dict:
    summary_raw = (
        raw["summary"]
        if isinstance(raw.get("summary"), str) and raw["summary"]
        else "Diagnostic compacted"
    )
    summary = _clip_utf8(summary_raw, max(8, max_summary_bytes)) or "Diag"
    return {
        "occurrence_id": (
            raw["occurrence_id"]
            if isinstance(raw.get("occurrence_id"), str)
            and _CANONICAL_DIAG_ID_RE.match(raw["occurrence_id"])
            else "diag_compacted00"
        ),
        "fingerprint": (
            raw["fingerprint"]
            if isinstance(raw.get("fingerprint"), str)
            and _CANONICAL_FINGERPRINT_RE.match(raw["fingerprint"])
            else "v2:00000000000000000000000000000000"
        ),
        "code": _clip_canonical_code(raw.get("code"), 96),
        "category": (
            raw["category"]
            if isinstance(raw.get("category"), str) and raw["category"] in _CANONICAL_CATEGORIES
            else "engine_internal"
        ),
        "severity": (
            raw["severity"]
            if isinstance(raw.get("severity"), str) and raw["severity"] in _CANONICAL_SEVERITIES
            else "error"
        ),
        "confidence": (
            raw["confidence"]
            if isinstance(raw.get("confidence"), str)
            and raw["confidence"] in _CANONICAL_CONFIDENCES
            else "unknown"
        ),
        "origin": (
            raw["origin"]
            if isinstance(raw.get("origin"), str) and raw["origin"] in _CANONICAL_ORIGINS
            else "unknown"
        ),
        "summary": summary,
        "outcome": (
            raw["outcome"]
            if isinstance(raw.get("outcome"), dict)
            else {
                "execution": "failed",
                "domain": "not_applicable",
                "gate": "not_evaluated",
                "integrity": "unverified",
            }
        ),
    }


_MAX_SAFE_INT = 9_007_199_254_740_991


def _is_safe_int(value: object) -> bool:
    return type(value) is int and -_MAX_SAFE_INT <= value <= _MAX_SAFE_INT


def _safe_json_bytes(value: object) -> int | None:
    """Measure UTF-8 JSON bytes without raising on non-JSON numbers (e.g. 1e400, 10**5000)."""
    try:
        return len(json_text(value).encode("utf-8"))
    except (TypeError, ValueError, OverflowError):
        return None


def _sanitize_numeric_facts_bp(
    raw_facts: object,
    base_card: dict,
    max_bytes: int | None = REPAIR_CARD_BUDGET_BYTES,
) -> dict[str, int] | None:
    """Validate strict JS safe integers and <= 64 UTF-8 byte keys up to MAX_NUMERIC_FACTS_BP.

    When ``max_bytes`` is provided (compaction path), retain every valid fact that fits inside
    the byte budget without letting a longer key block smaller valid facts (R10-12).
    """
    if not isinstance(raw_facts, dict):
        return None
    bounded: dict[str, int] = {}
    for k, v in raw_facts.items():
        if len(bounded) >= MAX_NUMERIC_FACTS_BP:
            break
        if isinstance(k, str) and len(k) <= 64 and len(k.encode("utf-8")) <= 64 and _is_safe_int(v):
            if max_bytes is not None:
                next_bounded = {**bounded, k: v}
                next_size = _safe_json_bytes({**base_card, "numeric_facts_bp": next_bounded})
                if next_size is None or next_size > max_bytes:
                    continue
            bounded[k] = v
    return bounded or None


def _normalize_remediation_card(
    raw: dict,
    max_bytes: int | None = None,
) -> dict:
    card: dict = {}
    for k, v in raw.items():
        if k == "numeric_facts_bp":
            continue
        if k == "target_bp" and not _is_safe_int(v):
            continue
        card[k] = v
    if "numeric_facts_bp" in raw:
        bounded = _sanitize_numeric_facts_bp(raw["numeric_facts_bp"], card, max_bytes)
        if bounded is not None:
            card["numeric_facts_bp"] = bounded
    return card


def _normalize_remediation_payload(value: object) -> object:
    if not isinstance(value, dict):
        return value
    has_card = isinstance(value.get("repair_card"), dict) or isinstance(value.get("action"), dict)
    if not has_card:
        return value
    out = dict(value)
    if isinstance(value.get("repair_card"), dict):
        out["repair_card"] = _normalize_remediation_card(value["repair_card"], None)
    if isinstance(value.get("action"), dict):
        out["action"] = _normalize_remediation_card(value["action"], None)
    return out


def _compact_repair_card_p0(raw: dict, max_bytes: int = REPAIR_CARD_BUDGET_BYTES) -> dict:
    card: dict = {}
    for key in (
        "action_id",
        "action",
        "tier",
        "requires_confirmation",
        "authorization_level",
        "ui_target",
        "rerun_from_step",
        "prefer_fork",
        "target_bp",
    ):
        if key not in raw or raw[key] is None:
            continue
        if key == "target_bp" and not _is_safe_int(raw[key]):
            continue
        val = _clip_utf8(raw[key], 64) if isinstance(raw[key], str) else raw[key]
        if len(json_text({**card, key: val}).encode("utf-8")) <= max_bytes:
            card[key] = val
    if isinstance(raw.get("label"), str):
        limit = 128
        while limit >= 0:
            clipped = _clip_utf8(raw["label"], limit)
            if len(json_text({**card, "label": clipped}).encode("utf-8")) <= max_bytes:
                if clipped:
                    card["label"] = clipped
                break
            limit = (limit // 2) - 1
    bounded = _sanitize_numeric_facts_bp(raw.get("numeric_facts_bp"), card, max_bytes)
    if bounded is not None:
        card["numeric_facts_bp"] = bounded
    return card


def _compact_facts_p1(raw: dict, max_bytes: int = P1_BUDGET_BYTES) -> dict:
    out: dict = {}
    for k, v in raw.items():
        if not isinstance(k, str) or len(k) > 64:
            continue
        if isinstance(v, str):
            val: object = _clip_utf8(v, 96)
        elif isinstance(v, (int, float, bool)) or v is None:
            val = v
        else:
            continue
        candidate = {**out, k: val}
        if len(json_text(candidate).encode("utf-8")) > max_bytes:
            break
        out[k] = val
    return out


def _exceeds_tier_budgets(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    # P0-10 / ADR-D3 / R10-12: Enforce RepairCard/action <= 512 B AND combined P0 <= 1,536 B
    # using _safe_json_bytes so invalid remediation numbers (1e400, 10**5000) never raise.
    if "repair_card" in value and value["repair_card"] is not None:
        card_bytes = _safe_json_bytes(value["repair_card"])
        if card_bytes is not None and card_bytes > REPAIR_CARD_BUDGET_BYTES:
            return True
    if "action" in value and value["action"] is not None:
        action_bytes = _safe_json_bytes(value["action"])
        if action_bytes is not None and action_bytes > REPAIR_CARD_BUDGET_BYTES:
            return True
    p0_slice = {k: value[k] for k in _P0_KEYS if k in value and value[k] is not None}
    if p0_slice:
        p0_bytes = _safe_json_bytes(p0_slice)
        if p0_bytes is not None and p0_bytes > P0_BUDGET_BYTES:
            return True
    p1_bytes = 0
    if "summary" in value and value["summary"] is not None:
        p1_bytes += _safe_json_bytes(value["summary"]) or 0
    if "facts" in value and value["facts"] is not None:
        p1_bytes += _safe_json_bytes(value["facts"]) or 0
    if p1_bytes > P1_BUDGET_BYTES:
        return True
    p2_bytes = 0
    if "evidence" in value and value["evidence"] is not None:
        p2_bytes += _safe_json_bytes(value["evidence"]) or 0
    if "repro_ref" in value and value["repro_ref"] is not None:
        p2_bytes += _safe_json_bytes(value["repro_ref"]) or 0
    if p2_bytes > P2_BUDGET_BYTES:
        return True
    return False


class OutputBudgeter:
    def __init__(self, max_bytes: int = 16384):
        if max_bytes < 1024:
            raise ValueError("max_bytes must be at least 1024")
        self.max_bytes = min(max_bytes, MAX_TOOL_BYTES)

    def fits_wire_budget(self, text: str, structured: object | None = None) -> bool:
        if len(text.encode("utf-8")) > min(BUSINESS_PAYLOAD_BUDGET_BYTES, self.max_bytes):
            return False
        if structured is None:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    structured = parsed
            except Exception:
                structured = None
        result: dict[str, object] = {"content": [{"type": "text", "text": text}], "isError": False}
        if isinstance(structured, dict):
            result["structuredContent"] = structured
        response = {
            "jsonrpc": "2.0",
            "id": wire_request_id.get(),
            "result": result,
        }
        return len(json_text(response).encode("utf-8")) + 25 <= self.max_bytes  # stdio framing

    def encode(self, value: object) -> str:
        # R10-12: Measure raw serializable payload bytes BEFORE remediation sanitization so
        # `original_bytes` accurately reflects valid-JSON oversized inputs, while non-JSON
        # remediation numbers (e.g. 1e400, 10**5000) never raise prior to sanitization.
        raw_bytes = _safe_json_bytes(value)
        normalized = _normalize_remediation_payload(value)
        serialized = json_text(normalized)
        normalized_bytes = len(serialized.encode("utf-8"))
        if (
            not _exceeds_tier_budgets(value)
            and not _exceeds_tier_budgets(normalized)
            and self.fits_wire_budget(
                serialized, normalized if isinstance(normalized, dict) else None
            )
        ):
            return serialized

        # P0-10 / ADR-D3 / R6-09: NEVER emit truncated broken JSON string previews (`raw[:lo]`).
        # Allocate mandatory P0 fields FIRST (schema-valid ecos_error, then repair_card/action,
        # then clipped scalar identity, then optional ecos_error.diagnostic) strictly <= P0_BUDGET_BYTES (1,536 B).
        src = normalized if isinstance(normalized, dict) else {}
        p0: dict = {
            "truncated": True,
            "original_bytes": raw_bytes if raw_bytes is not None else normalized_bytes,
            "max_bytes": self.max_bytes,
        }

        has_remediation = isinstance(src.get("repair_card"), dict) or isinstance(
            src.get("action"), dict
        )
        max_err_envelope_bytes = P0_BUDGET_BYTES - (256 if has_remediation else 0)
        if isinstance(src.get("ecos_error"), dict):
            err_core = _compact_ecos_error_core_p0(src["ecos_error"], 160)
            if _utf8_bytes({**p0, "ecos_error": err_core}) > max_err_envelope_bytes:
                base_err = {
                    k: v for k, v in err_core.items() if k not in {"request_id", "trace_id"}
                }
                for msg_limit in (120, 64, 32, 16, 8):
                    err_core = _compact_ecos_error_core_p0(base_err, msg_limit)
                    if _utf8_bytes({**p0, "ecos_error": err_core}) <= max_err_envelope_bytes:
                        break
            p0["ecos_error"] = err_core

        for card_key in ("repair_card", "action"):
            raw_card = src.get(card_key)
            if not isinstance(raw_card, dict):
                continue
            overhead = len(f',"{card_key}":'.encode("utf-8"))
            rem = min(
                REPAIR_CARD_BUDGET_BYTES, max(0, P0_BUDGET_BYTES - _utf8_bytes(p0) - overhead)
            )
            if rem >= 2:
                compact_card = _compact_repair_card_p0(raw_card, rem)
                if _utf8_bytes({**p0, card_key: compact_card}) <= P0_BUDGET_BYTES:
                    p0[card_key] = compact_card

        for key in ("code", "occurrence_id", "fingerprint", "request_id", "trace_id", "status"):
            if key not in src or src[key] is None:
                continue
            raw_val = src[key]
            if isinstance(raw_val, str):
                clipped_val: object = (
                    _clip_canonical_code(raw_val, _P0_SCALAR_CAPS[key])
                    if key == "code"
                    else _clip_utf8(raw_val, _P0_SCALAR_CAPS[key])
                )
            elif isinstance(raw_val, (int, float, bool)):
                clipped_val = raw_val
            else:
                continue
            cand = {**p0, key: clipped_val}
            if _utf8_bytes(cand) <= P0_BUDGET_BYTES:
                p0[key] = clipped_val

        if (
            isinstance(src.get("ecos_error"), dict)
            and isinstance(src["ecos_error"].get("diagnostic"), dict)
            and isinstance(p0.get("ecos_error"), dict)
        ):
            rem_diag = P0_BUDGET_BYTES - _utf8_bytes(p0)
            if rem_diag > 160:
                diag_cand = _compact_diagnostic_summary_p0(
                    src["ecos_error"]["diagnostic"],
                    min(200, max(16, rem_diag - 260)),
                )
                next_err = {**p0["ecos_error"], "diagnostic": diag_cand}
                if _utf8_bytes({**p0, "ecos_error": next_err}) <= P0_BUDGET_BYTES:
                    p0["ecos_error"] = next_err
                else:
                    tight_diag = _compact_diagnostic_summary_p0(src["ecos_error"]["diagnostic"], 16)
                    tight_err = {**p0["ecos_error"], "diagnostic": tight_diag}
                    if _utf8_bytes({**p0, "ecos_error": tight_err}) <= P0_BUDGET_BYTES:
                        p0["ecos_error"] = tight_err

        hint = "Structured payload trimmed to fit MCP wire budget."
        if _utf8_bytes({**p0, "hint": hint}) <= P0_BUDGET_BYTES:
            p0["hint"] = hint
        if _utf8_bytes(p0) > P0_BUDGET_BYTES:
            raise ValueError("P0 compacted diagnostic envelope exceeded P0_BUDGET_BYTES")

        if not self.fits_wire_budget(json_text(p0)):
            raise ValueError("Output budget too small for mandatory P0 diagnostic envelope")

        p1_used = 0
        if isinstance(src.get("summary"), str):
            clipped = _clip_utf8(src["summary"], 240)
            s_bytes = len(json_text(clipped).encode("utf-8"))
            cand = {**p0, "summary": clipped}
            if p1_used + s_bytes <= P1_BUDGET_BYTES and self.fits_wire_budget(json_text(cand)):
                p0["summary"] = clipped
                p1_used += s_bytes
        if isinstance(src.get("facts"), dict):
            compact_facts = _compact_facts_p1(src["facts"], max(0, P1_BUDGET_BYTES - p1_used))
            f_bytes = len(json_text(compact_facts).encode("utf-8"))
            if compact_facts and p1_used + f_bytes <= P1_BUDGET_BYTES:
                cand = {**p0, "facts": compact_facts}
                if self.fits_wire_budget(json_text(cand)):
                    p0["facts"] = compact_facts
                    p1_used += f_bytes

        p2_used = 0
        if isinstance(src.get("evidence"), list) and src["evidence"]:
            compact_ev = []
            for item in src["evidence"]:
                if not isinstance(item, dict):
                    continue
                slim = {
                    k: (_clip_utf8(v, 160) if isinstance(v, str) else v)
                    for k, v in item.items()
                    if k
                    in {
                        "type",
                        "artifact_ref",
                        "section",
                        "metric_key",
                        "observed",
                        "limit",
                        "unit",
                        "rule",
                        "line_start",
                        "line_end",
                    }
                }
                if isinstance(item.get("text"), str):
                    slim["text"] = _clip_utf8(item["text"], 240)
                if isinstance(item.get("excerpt"), str):
                    slim["excerpt"] = _clip_utf8(item["excerpt"], 240)
                if p2_used + len(json_text(compact_ev + [slim]).encode("utf-8")) > P2_BUDGET_BYTES:
                    break
                compact_ev.append(slim)
            if compact_ev:
                ev_bytes = len(json_text(compact_ev).encode("utf-8"))
                cand = {**p0, "evidence": compact_ev}
                if p2_used + ev_bytes <= P2_BUDGET_BYTES and self.fits_wire_budget(json_text(cand)):
                    p0["evidence"] = compact_ev
                    p2_used += ev_bytes
        if isinstance(src.get("repro_ref"), dict):
            repro_bytes = len(json_text(src["repro_ref"]).encode("utf-8"))
            if repro_bytes <= 512 and p2_used + repro_bytes <= P2_BUDGET_BYTES:
                cand = {**p0, "repro_ref": src["repro_ref"]}
                if self.fits_wire_budget(json_text(cand)):
                    p0["repro_ref"] = src["repro_ref"]

        return json_text(p0)
