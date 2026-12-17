import json
from contextvars import ContextVar


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


MAX_TOOL_BYTES = 16 * 1024
wire_request_id: ContextVar[object] = ContextVar("wire_request_id", default="0" * 36)


class OutputBudgeter:
    def __init__(self, max_bytes: int = 16384):
        if max_bytes < 1024:
            raise ValueError("max_bytes must be at least 1024")
        self.max_bytes = min(max_bytes, MAX_TOOL_BYTES)

    def fits_wire_budget(self, text: str) -> bool:
        response = {
            "jsonrpc": "2.0",
            "id": wire_request_id.get(),
            "result": {"content": [{"type": "text", "text": text}], "isError": False},
        }
        return len(json_text(response).encode("utf-8")) + 25 <= self.max_bytes  # stdio framing

    def encode(self, value: object) -> str:
        serialized = json_text(value)
        raw = serialized.encode("utf-8")
        if len(raw) <= self.max_bytes and self.fits_wire_budget(serialized):
            return serialized
        result = {
            "truncated": True,
            "original_bytes": len(raw),
            "max_bytes": self.max_bytes,
            "data": "",
            "hint": "JSON preview. Narrow the request or increase --max-output-bytes.",
        }
        lo, hi = 0, min(len(raw), self.max_bytes)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            result["data"] = raw[:mid].decode("utf-8", errors="ignore")
            if self.fits_wire_budget(json_text(result)):
                lo = mid
            else:
                hi = mid - 1
        result["data"] = raw[:lo].decode("utf-8", errors="ignore")
        return json_text(result)
