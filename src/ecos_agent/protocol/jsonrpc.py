"""JSON-RPC 2.0 over newline-delimited or Content-Length framed stdio."""

import math
from collections.abc import Callable
from typing import Any

from ecos_agent.security.output_budget import json_text
from ecos_agent.security.wire_envelope import (
    MAX_ID_BYTES,
    content_length_framed,
    rpc_result,
    wire_request_id,
)


class RpcError(ValueError):
    def __init__(self, code: int, message: str, reason: str | None = None):
        super().__init__(message)
        self.code = code
        self.reason = reason


def _error(
    code: int, message: str, request_id: object = None, reason: str | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if reason:
        error["data"] = {"code": reason}
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _dispatch(
    request: Any, dispatch: Callable[[str, dict[str, Any]], object], *, framed: bool = True
):
    if not isinstance(request, dict):
        return _error(-32600, "Invalid Request")
    request_id = request.get("id")
    if (
        request.get("jsonrpc") != "2.0"
        or not isinstance(request.get("method"), str)
        or (isinstance(request_id, float) and not math.isfinite(request_id))
        or (request_id is not None and type(request_id) not in (str, int, float))
    ):
        return _error(-32600, "Invalid Request")

    if len(json_text(request_id).encode("utf-8")) > MAX_ID_BYTES:
        return _error(-32600, "Request ID exceeds maximum size", reason="mcp.request_id_too_large")
    if "id" not in request and request["method"] == "tools/call":
        return None
    token = wire_request_id.set(request_id)
    frame_token = content_length_framed.set(framed)
    notification = "id" not in request
    try:
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise RpcError(-32602, "Invalid params")
        response = rpc_result(request_id, dispatch(request["method"], params))
    except RpcError as exc:
        # An unrepresentable request ID must not overflow the rejection itself.
        reply_id = None if exc.reason == "mcp.request_id_too_large" else request_id
        response = _error(exc.code, str(exc), reply_id, exc.reason)
    except Exception:
        response = _error(-32603, "Internal error", request_id)
    finally:
        wire_request_id.reset(token)
        content_length_framed.reset(frame_token)
    return None if notification else response
