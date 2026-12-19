"""MCP tool output budgeter enforcing ADR-D3 tiered wire & business payload budgets."""

from __future__ import annotations

import json
from contextvars import ContextVar

from ecos_agent.security.budget_compaction import (
    _P0_SCALAR_CAPS,
    BUSINESS_PAYLOAD_BUDGET_BYTES,
    MAX_NUMERIC_FACTS_BP,
    MAX_TOOL_BYTES,
    P0_BUDGET_BYTES,
    P1_BUDGET_BYTES,
    P2_BUDGET_BYTES,
    P3_BUDGET_BYTES,
    REPAIR_CARD_BUDGET_BYTES,
    _clip_canonical_code,
    _clip_utf8,
    _compact_diagnostic_summary_p0,
    _compact_ecos_error_core_p0,
    _compact_facts_p1,
    _compact_repair_card_p0,
    _exceeds_tier_budgets,
    _is_valid_utf8_str,
    _normalize_remediation_payload,
    _safe_json_bytes,
    _strip_surrogates,
    _utf8_bytes,
    json_text,
)

__all__ = [
    "BUSINESS_PAYLOAD_BUDGET_BYTES",
    "MAX_NUMERIC_FACTS_BP",
    "MAX_TOOL_BYTES",
    "OutputBudgeter",
    "P0_BUDGET_BYTES",
    "P1_BUDGET_BYTES",
    "P2_BUDGET_BYTES",
    "P3_BUDGET_BYTES",
    "REPAIR_CARD_BUDGET_BYTES",
    "json_text",
    "wire_request_id",
]

wire_request_id: ContextVar[object] = ContextVar("wire_request_id", default="0" * 36)


_CYCLE = object()


def _drop_malformed_dict_keys(
    value: object, _active: set[int] | None = None, *, _in_card: bool = False
) -> object:
    """Drop unpaired-surrogate keys BEFORE normalization and break outer cycles (R13-10/R14-F10).

    Never rewrites/renames keys so Unicode cleanup can never introduce key collisions or
    overwrite validated remediation fields. Preserves cyclic values inside ``action`` /
    ``repair_card`` so remediation normalization drops those invalid fields cleanly.
    """
    if isinstance(value, (list, tuple)):
        active = _active if _active is not None else set()
        oid = id(value)
        if oid in active:
            return value if _in_card else _CYCLE
        active.add(oid)
        try:
            changed = False
            out_list: list[object] = []
            for item in value:
                cleaned = _drop_malformed_dict_keys(item, active, _in_card=_in_card)
                if cleaned is _CYCLE:
                    changed = True
                    continue
                if cleaned is not item:
                    changed = True
                out_list.append(cleaned)
            return out_list if changed else value
        finally:
            active.discard(oid)
    if isinstance(value, dict):
        active = _active if _active is not None else set()
        oid = id(value)
        if oid in active:
            return value if _in_card else _CYCLE
        active.add(oid)
        try:
            changed = False
            out_dict: dict[object, object] = {}
            for k, v in value.items():
                if isinstance(k, str) and not _is_valid_utf8_str(k):
                    changed = True
                    continue
                child_in_card = _in_card or (k in {"action", "repair_card"})
                cleaned_v = _drop_malformed_dict_keys(v, active, _in_card=child_in_card)
                if cleaned_v is _CYCLE:
                    changed = True
                    continue
                if cleaned_v is not v:
                    changed = True
                out_dict[k] = cleaned_v
            return out_dict if changed else value
        finally:
            active.discard(oid)
    return value


def _strip_surrogates_tree(value: object, _active: set[int] | None = None) -> object:
    if isinstance(value, str):
        return value if _is_valid_utf8_str(value) else _strip_surrogates(value)
    if isinstance(value, (list, tuple)):
        active = _active if _active is not None else set()
        oid = id(value)
        if oid in active:
            return _CYCLE
        active.add(oid)
        try:
            out_list: list[object] = []
            for item in value:
                cleaned = _strip_surrogates_tree(item, active)
                if cleaned is not _CYCLE:
                    out_list.append(cleaned)
            return out_list
        finally:
            active.discard(oid)
    if isinstance(value, dict):
        active = _active if _active is not None else set()
        oid = id(value)
        if oid in active:
            return _CYCLE
        active.add(oid)
        try:
            out_dict: dict[object, object] = {}
            for k, v in value.items():
                if isinstance(k, str) and not _is_valid_utf8_str(k):
                    continue
                cleaned_v = _strip_surrogates_tree(v, active)
                if cleaned_v is not _CYCLE:
                    out_dict[k] = cleaned_v
            return out_dict
        finally:
            active.discard(oid)
    return value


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
        # remediation values (e.g. 1e400, 10**5000) never raise prior to sanitization.
        raw_bytes = _safe_json_bytes(value)
        sanitized_input = _drop_malformed_dict_keys(value)
        normalized = _normalize_remediation_payload(sanitized_input)
        normalized_bytes = _safe_json_bytes(normalized)
        if normalized_bytes is None:
            normalized = _strip_surrogates_tree(normalized)
            serialized = json_text(normalized)
            normalized_bytes = len(serialized.encode("utf-8"))
        else:
            serialized = json_text(normalized)
        if (
            not _exceeds_tier_budgets(sanitized_input)
            and not _exceeds_tier_budgets(normalized)
            and self.fits_wire_budget(
                serialized, normalized if isinstance(normalized, dict) else None
            )
        ):
            return serialized

        # P0-10 / ADR-D3 / R6-09: Allocate mandatory P0 fields FIRST strictly <= P0_BUDGET_BYTES.
        raw_src = sanitized_input if isinstance(sanitized_input, dict) else {}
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

        # R11-09: Pass pre-count-capped raw card into byte-aware compaction so smaller fitting
        # facts after oversized keys are retained up to MAX_NUMERIC_FACTS_BP and <= 512 B.
        for card_key in ("repair_card", "action"):
            raw_card = (
                raw_src[card_key] if isinstance(raw_src.get(card_key), dict) else src.get(card_key)
            )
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
