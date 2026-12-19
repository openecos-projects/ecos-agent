"""Tiered P0/P1/P2 diagnostic & remediation compaction helpers (ADR-D3 / R11-09 / R11-12).

Kept under 400 lines per AGENTS.md and byte-identical across standalone & Studio ecos-agent.
"""

from __future__ import annotations

import json
import re

MAX_TOOL_BYTES = 16 * 1024
BUSINESS_PAYLOAD_BUDGET_BYTES = 5000
P0_BUDGET_BYTES = 1536
REPAIR_CARD_BUDGET_BYTES = 512
P1_BUDGET_BYTES = 1968
P2_BUDGET_BYTES = 1024
P3_BUDGET_BYTES = 472
MAX_NUMERIC_FACTS_BP = 8
_MAX_SAFE_INT = 9_007_199_254_740_991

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


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _utf8_bytes(obj: object) -> int:
    return len(json_text(obj).encode("utf-8"))


def _is_valid_utf8_str(value: str) -> bool:
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _strip_surrogates(value: str) -> str:
    return value.encode("utf-8", errors="ignore").decode("utf-8")


def _safe_json_bytes(value: object) -> int | None:
    """Measure UTF-8 JSON bytes without raising on non-JSON or lone-surrogate values (R12-06)."""
    try:
        return len(json_text(value).encode("utf-8"))
    except (TypeError, ValueError, OverflowError, UnicodeEncodeError):
        return None


def _is_safe_int(value: object) -> bool:
    return type(value) is int and -_MAX_SAFE_INT <= value <= _MAX_SAFE_INT


def _clip_utf8(value: str, max_bytes: int) -> str:
    """Clip string on Unicode scalar boundaries by JSON-serialized UTF-8 bytes (F08 / R12-06)."""
    if max_bytes <= 0:
        return ""
    safe_val = value if _is_valid_utf8_str(value) else _strip_surrogates(value)
    if len(json_text(safe_val).encode("utf-8")) - 2 <= max_bytes:
        return safe_val
    out = []
    used = 0
    for ch in safe_val:
        ch_bytes = len(json_text(ch).encode("utf-8")) - 2
        if used + ch_bytes > max_bytes:
            break
        out.append(ch)
        used += ch_bytes
    return "".join(out)


def _clip_canonical_code(raw: object, max_bytes: int = 96) -> str:
    if not isinstance(raw, str):
        return "engine.unknown_error"
    if (
        _is_valid_utf8_str(raw)
        and len(raw.encode("utf-8")) <= max_bytes
        and _CANONICAL_CODE_RE.match(raw)
    ):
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


def _sanitize_numeric_facts_bp(
    raw_facts: object,
    base_card: dict,
    max_bytes: int | None = REPAIR_CARD_BUDGET_BYTES,
) -> dict[str, int] | None:
    """Validate strict JS safe integers and <= 64 UTF-8 byte keys up to MAX_NUMERIC_FACTS_BP.

    When ``max_bytes`` is provided (compaction path), skip keys that do not fit so smaller
    subsequent valid facts can still fill remaining slots (R10-12 / R11-09).
    """
    if not isinstance(raw_facts, dict):
        return None
    bounded: dict[str, int] = {}
    for k, v in raw_facts.items():
        if len(bounded) >= MAX_NUMERIC_FACTS_BP:
            break
        if (
            isinstance(k, str)
            and len(k) <= 64
            and _is_valid_utf8_str(k)
            and len(k.encode("utf-8")) <= 64
            and _is_safe_int(v)
        ):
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
        if k == "numeric_facts_bp" or not isinstance(k, str) or not _is_valid_utf8_str(k):
            continue
        if k == "target_bp":
            if _is_safe_int(v):
                card[k] = v
            continue
        if _safe_json_bytes(v) is None:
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
        if _safe_json_bytes(raw[key]) is None:
            continue
        val = _clip_utf8(raw[key], 64) if isinstance(raw[key], str) else raw[key]
        next_size = _safe_json_bytes({**card, key: val})
        if next_size is not None and next_size <= max_bytes:
            card[key] = val
    if isinstance(raw.get("label"), str) and _is_valid_utf8_str(raw["label"]):
        limit = 128
        while limit >= 0:
            clipped = _clip_utf8(raw["label"], limit)
            next_size = _safe_json_bytes({**card, "label": clipped})
            if next_size is not None and next_size <= max_bytes:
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
        if not isinstance(k, str) or len(k) > 64 or not _is_valid_utf8_str(k):
            continue
        if isinstance(v, str):
            val: object = _clip_utf8(v, 96)
        elif isinstance(v, (int, float, bool)) or v is None:
            if _safe_json_bytes(v) is None:
                continue
            val = v
        else:
            continue
        next_size = _safe_json_bytes({**out, k: val})
        if next_size is None or next_size > max_bytes:
            break
        out[k] = val
    return out


def _exceeds_tier_budgets(value: object) -> bool:
    if not isinstance(value, dict):
        return False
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
    return p2_bytes > P2_BUDGET_BYTES
