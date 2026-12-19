import json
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
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    out = []
    used = 0
    for ch in value:
        ch_bytes = len(ch.encode("utf-8"))
        if used + ch_bytes > max_bytes:
            break
        out.append(ch)
        used += ch_bytes
    return "".join(out)


def _compact_ecos_error_p0(raw: dict) -> dict:
    compact: dict = {}
    for key in (
        "schema_version",
        "occurrence_id",
        "code",
        "category",
        "retryable",
        "retry_mode",
        "request_id",
        "trace_id",
    ):
        if key in raw and raw[key] is not None:
            compact[key] = raw[key]
    if isinstance(raw.get("message"), str):
        compact["message"] = _clip_utf8(raw["message"], 256)
    if isinstance(raw.get("diagnostic"), dict):
        d = raw["diagnostic"]
        compact["diagnostic"] = {
            "occurrence_id": d.get("occurrence_id"),
            "fingerprint": d.get("fingerprint"),
            "code": d.get("code"),
            "category": d.get("category"),
            "severity": d.get("severity"),
            "confidence": d.get("confidence"),
            "origin": d.get("origin"),
            "summary": _clip_utf8(d["summary"], 200) if isinstance(d.get("summary"), str) else "",
            "outcome": d.get("outcome"),
        }
    return compact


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
    if isinstance(raw.get("numeric_facts_bp"), dict):
        bounded: dict[str, int] = {}
        for k, v in raw["numeric_facts_bp"].items():
            if len(bounded) >= MAX_NUMERIC_FACTS_BP:
                break
            if (
                isinstance(k, str)
                and len(k) <= 64
                and len(k.encode("utf-8")) <= 64
                and type(v) is int
            ):
                next_bounded = {**bounded, k: v}
                if (
                    len(json_text({**card, "numeric_facts_bp": next_bounded}).encode("utf-8"))
                    > max_bytes
                ):
                    break
                bounded[k] = v
        if bounded:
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
    # P0-10 / ADR-D3: Enforce RepairCard/action <= 512 B AND combined P0 fields <= 1,536 B!
    if "repair_card" in value and value["repair_card"] is not None:
        if len(json_text(value["repair_card"]).encode("utf-8")) > REPAIR_CARD_BUDGET_BYTES:
            return True
    if "action" in value and value["action"] is not None:
        if len(json_text(value["action"]).encode("utf-8")) > REPAIR_CARD_BUDGET_BYTES:
            return True
    p0_slice = {k: value[k] for k in _P0_KEYS if k in value and value[k] is not None}
    if p0_slice and len(json_text(p0_slice).encode("utf-8")) > P0_BUDGET_BYTES:
        return True
    p1_bytes = 0
    if "summary" in value and value["summary"] is not None:
        p1_bytes += len(json_text(value["summary"]).encode("utf-8"))
    if "facts" in value and value["facts"] is not None:
        p1_bytes += len(json_text(value["facts"]).encode("utf-8"))
    if p1_bytes > P1_BUDGET_BYTES:
        return True
    p2_bytes = 0
    if "evidence" in value and value["evidence"] is not None:
        p2_bytes += len(json_text(value["evidence"]).encode("utf-8"))
    if "repro_ref" in value and value["repro_ref"] is not None:
        p2_bytes += len(json_text(value["repro_ref"]).encode("utf-8"))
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
        serialized = json_text(value)
        raw = serialized.encode("utf-8")
        # P0-10 / ADR-D3: Enforce ALL tiered sub-budgets (P1 <= 1,968 B, P2 <= 1,024 B) AND <= 5,000 B business
        # payload cap AND <= maxBytes dual-payload wire frame before taking the fast path!
        if not _exceeds_tier_budgets(value) and self.fits_wire_budget(
            serialized, value if isinstance(value, dict) else None
        ):
            return serialized

        # P0-10 / ADR-D3: NEVER emit truncated broken JSON string previews (`raw[:lo]`).
        # Always return a valid structured priority-projected envelope:
        # P0 <= 1,536 B, P1 <= 1,968 B, P2 <= 1,024 B, total business payload <= 5,000 B.
        src = value if isinstance(value, dict) else {}
        p0: dict = {
            "truncated": True,
            "original_bytes": len(raw),
            "max_bytes": self.max_bytes,
            "hint": "Structured payload trimmed to fit MCP wire budget.",
        }
        for key in ("code", "occurrence_id", "fingerprint", "request_id", "trace_id", "status"):
            if key in src and src[key] is not None:
                p0[key] = src[key]
        if isinstance(src.get("ecos_error"), dict):
            compact_err = _compact_ecos_error_p0(src["ecos_error"])
            if len(json_text({**p0, "ecos_error": compact_err}).encode("utf-8")) <= P0_BUDGET_BYTES:
                p0["ecos_error"] = compact_err
        if isinstance(src.get("repair_card"), dict):
            compact_rc = _compact_repair_card_p0(src["repair_card"])
            if len(json_text({**p0, "repair_card": compact_rc}).encode("utf-8")) <= P0_BUDGET_BYTES:
                p0["repair_card"] = compact_rc
        elif isinstance(src.get("action"), dict):
            compact_ac = _compact_repair_card_p0(src["action"])
            if len(json_text({**p0, "action": compact_ac}).encode("utf-8")) <= P0_BUDGET_BYTES:
                p0["action"] = compact_ac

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
