"""JSON-RPC 2.0 over newline-delimited or Content-Length framed stdio."""

import json
import math
from collections.abc import Callable
from typing import Any, BinaryIO

from ecos_agent.security.output_budget import json_text

from .jsonrpc import _dispatch, _error

MAX_FRAME = 4 * 1024 * 1024
MAX_HEADER = 8192
MAX_DEPTH = 64
MAX_BATCH = 32
MAX_LIST = 512 * 1024


def _check_tree(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise ValueError("Too deeply nested")
    if isinstance(value, dict):
        for key, item in value.items():
            key.encode()
            _check_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_tree(item, depth + 1)
    elif isinstance(value, str):
        value.encode()
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Invalid number")


def _read_frame(source: BinaryIO, first: bytes) -> bytes:
    headers = [first]
    size = len(first)
    while True:
        if size >= MAX_HEADER:
            raise ValueError("Header too large")
        line = source.readline(MAX_HEADER - size + 1)
        size += len(line)
        if not line or size > MAX_HEADER:
            raise ValueError("Invalid header")
        if not line.strip():
            break
        headers.append(line)
    lengths = [
        value.strip()
        for header in headers
        for name, _, value in (header.partition(b":"),)
        if name.lower() == b"content-length"
    ]
    if len(lengths) != 1 or not lengths[0].isdigit():
        raise ValueError("Invalid Content-Length")
    length = int(lengths[0])
    if not 0 < length <= MAX_FRAME:
        raise ValueError("Invalid frame length")
    payload = source.read(length)
    if len(payload) != length:
        raise ValueError("Incomplete frame")
    return payload


def _reject_constant(value: str):
    raise ValueError(f"Invalid JSON constant: {value}")


def serve(
    source: BinaryIO,
    sink: BinaryIO,
    dispatch: Callable[[str, dict[str, Any]], object],
) -> None:
    while first := source.readline(MAX_FRAME + 1):
        if len(first) > MAX_FRAME:
            sink.write(json_text(_error(-32700, "Frame too large")).encode() + b"\n")
            sink.flush()
            return
        if not first.strip():
            continue
        framed = first.lower().startswith((b"content-length:", b"content-type:"))
        try:
            payload = _read_frame(source, first) if framed else first
            request = json.loads(payload.decode("utf-8"), parse_constant=_reject_constant)
            _check_tree(request)
            if isinstance(request, list) and len(request) > MAX_BATCH:
                raise ValueError("Excessive batch")
        except (ValueError, OverflowError, RecursionError):
            response = _error(-32700, "Parse error")
        else:
            if isinstance(request, list):
                server_owner = getattr(dispatch, "__self__", None)
                negotiated = getattr(server_owner, "negotiated_version", None)
                if negotiated == "2025-06-18":
                    response = _error(-32600, "JSON-RPC batching is disabled in MCP 2025-06-18")
                elif request:
                    response = [
                        result
                        for item in request
                        if (result := _dispatch(item, dispatch, framed=framed)) is not None
                    ] or None
                else:
                    response = _error(-32600, "Invalid Request")
            else:
                response = _dispatch(request, dispatch, framed=framed)
        if response is not None:
            try:
                encoded = json_text(response).encode("utf-8")
            except (ValueError, UnicodeError, RecursionError):
                encoded = json_text(_error(-32603, "Internal error")).encode("utf-8")
            if len(encoded) > MAX_LIST * (MAX_BATCH if isinstance(response, list) else 1):
                encoded = json_text(_error(-32603, "Response too large")).encode()
            if framed:
                sink.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii"))
            sink.write(encoded if framed else encoded + b"\n")
            sink.flush()
