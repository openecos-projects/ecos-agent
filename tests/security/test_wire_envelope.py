"""Check exact emitted byte limits, including JSON quoting and transport framing."""

import json

import pytest

from ecos_agent.security.output_budget import OutputBudgeter, json_text, wire_request_id
from ecos_agent.security.wire_envelope import WireAllowance, content_length_framed


@pytest.mark.parametrize("framed", [False, True])
@pytest.mark.parametrize("is_error", [False, True])
@pytest.mark.parametrize("limit", [1024, 10000, 16384])
def test_remaining_allowance_matches_emitted_bytes(limit, is_error, framed):
    request_id = '测\\"\n' * 53
    request_token = wire_request_id.set(request_id)
    frame_token = content_length_framed.set(framed)
    try:
        wire = WireAllowance.for_tool(limit, is_error)
        text = json_text({"message": '測\\\t"abc'})
        used = len(json_text(text).encode()) - 2
        text = text.replace("abc", "abc" + "a" * (wire.escaped_bytes - used))
        body = json_text(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": is_error},
            }
        ).encode()
        frame_size = len(body) + (len(f"Content-Length: {len(body)}\r\n\r\n") if framed else 1)
        assert frame_size == limit
        assert wire.fits(text) is (len(text.encode()) <= 5000)
        assert not wire.fits(text + "a")
    finally:
        content_length_framed.reset(frame_token)
        wire_request_id.reset(request_token)


@pytest.mark.parametrize("code", [None, "INVALID", "tool." + "a" * 200])
def test_compaction_never_fabricates_codes(code):
    payload = {"ecos_error": {"code": code, "message": "x" * 2000}}
    compact = json.loads(OutputBudgeter(1024).encode(payload, is_error=True))
    assert compact["ecos_error"]["code"] == "diagnostic.contract_invalid"


def test_no_phantom_structured_content_copy():
    data = {"notes": "x" * 650}
    assert OutputBudgeter(1024).fits_wire_budget(json_text(data), data)
    assert OutputBudgeter(1024).encode(data) == json_text(data)
