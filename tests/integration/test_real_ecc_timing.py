"""Exercise a real ECC command through the local timing binding."""

import json
import os
import subprocess

import pytest

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser


def test_real_ecc_timing(tmp_path):
    binary = os.getenv("ECOS_TEST_ECC_BIN")
    if not binary:
        pytest.skip("Set ECOS_TEST_ECC_BIN to an ECC CLI")
    args = _parser().parse_args(
        ["--project", str(tmp_path), "--ecc-bin", binary, "--policy", "candidate"]
    )
    _, registry = _discover(args)
    rtl = tmp_path / "pipe.v"
    rtl.write_text(
        "module pipe(input clk, d, output reg q); reg a;\n"
        "always @(posedge clk) begin a <= d; q <= ~a; end endmodule\n"
    )
    reply = registry.call(
        "ecc_timing_estimate", {"top": "pipe", "clock": "clk", "frequency_mhz": 100}
    )
    text = reply["content"][0]["text"]
    assert registry.budget.fits_wire_budget(text)
    assert list(tmp_path.iterdir()) == [rtl]
    result = json.loads(text)
    if reply["isError"]:
        assert result.get("code") == "ECC_TIMING_ESTIMATE_UNSUPPORTED", text
        assert subprocess.run([binary, "timing-estimate", "--help"], timeout=15).returncode != 0
        return
    assert result["status"] == "complete"
    sta = result["postSynthSta"]
    assert sta["corner"] == "post_synthesis" and sta["wireloadModel"] == "zero_wireload"
    assert sta["verifiedSignoffFmaxMhz"] is None
    assert sta["pathGroups"] and 1 <= len(result["criticalPaths"]) <= 5
    assert result["areaSummary"]["mappedStdCellCount"] > 0

    def incomplete(source, expected):
        rtl.write_text(source)
        reply = registry.call("ecc_timing_estimate", {"top": "pipe"})
        text = reply["content"][0]["text"]
        assert not reply["isError"], text
        assert registry.budget.fits_wire_budget(text)
        result = json.loads(text)
        assert result["status"] == expected
        assert result["postSynthSta"] is None and result["criticalPaths"] == []
        assert list(tmp_path.iterdir()) == [rtl]
        return result["areaSummary"]

    unknown = incomplete(
        "module pipe(input a, output y); unknown_ip u(.a(a), .y(y)); endmodule\n",
        "unresolved_blackbox",
    )
    assert unknown["unresolvedInstances"][0]["master"] == "unknown_ip"
    memory = incomplete(
        "module pipe(input clk, input [11:0] addr, input we, input [31:0] d, output [31:0] q);\n"
        "reg [31:0] mem[0:4095]; always @(posedge clk) if (we) mem[addr] <= d;\n"
        "assign q = mem[addr]; endmodule\n",
        "unmapped_memory",
    )
    assert memory["inferredMemories"][0]["bits"] == 131072
