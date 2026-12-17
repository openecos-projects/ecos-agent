"""JSON-RPC 2.0 over newline-delimited or Content-Length framed stdio."""

import math
from collections.abc import Callable
from typing import Any

from ecos_agent.security.output_budget import json_text, wire_request_id

MAX_ID_BYTES = 1024


class RpcError(ValueError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _error(code: int, message: str, request_id: object = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _dispatch(request: Any, dispatch: Callable[[str, dict[str, Any]], object]):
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
        return _error(-32600, "Request ID exceeds maximum size")
    if "id" not in request and request["method"] == "tools/call":
        return None
    token = wire_request_id.set(request_id)
    notification = "id" not in request
    try:
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise RpcError(-32602, "Invalid params")
        response = {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": dispatch(request["method"], params),
        }
    except RpcError as exc:
        response = _error(exc.code, str(exc), request_id)
    except Exception:
        response = _error(-32603, "Internal error", request_id)
    finally:
        wire_request_id.reset(token)
    return None if notification else response
