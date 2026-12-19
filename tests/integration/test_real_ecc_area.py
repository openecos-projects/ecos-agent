"""Exercise the public ECC CLI through the same MCP bindings a local host uses."""

import json
import os

import pytest

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.security.output_budget import OutputBudgeter


def test_real_ecc_area(tmp_path):
    binary = os.getenv("ECOS_TEST_ECC_BIN")
    if not binary:
        pytest.skip("Set ECOS_TEST_ECC_BIN to an area-capable ECC with a configured PDK")
    args = _parser().parse_args(
        ["--project", str(tmp_path), "--ecc-bin", binary, "--policy", "candidate"]
    )
    _, registry = _discover(args)

    def call(name, **arguments):
        reply = registry.call(name, arguments)
        text = reply["content"][0]["text"]
        assert not reply["isError"], text
        assert OutputBudgeter().fits_wire_budget(text)
        return json.loads(text)

    rtl = tmp_path / "gate.v"
    rtl.write_text("module gate(input a, b, output y); assign y = a & b; endmodule\n")
    geometry = call("ecc_pdk_inspect")
    measurement = call("ecc_area_estimate", topModule="gate", noClock=True)
    assert measurement["schemaVersion"] == "ecc-area-measurement-v1"
    assert measurement["status"] == "complete"
    assert measurement["mappedStdCellAreaUm2"] > 0
    assert measurement["mappedStdCellCount"] > 0
    assert measurement["clocks"]["confirmedClockless"] is True
    assert measurement["timing"]["staAvailable"] is False
    assert measurement["timing"]["verifiedFmaxMhz"] is None
    assert measurement["nand2ReferenceAreaUm2"] == geometry["nand2ReferenceAreaUm2"] > 0
    for key in ("libraryDigest", "pdkDigest"):
        assert measurement["provenance"][key] == geometry[key]
    assert list(tmp_path.iterdir()) == [rtl]

    rtl.write_text("module gate(input a, output y); unknown_ip u(.a(a), .y(y)); endmodule\n")
    unknown = call("ecc_area_estimate", topModule="gate")
    assert unknown["status"] == "unresolved_blackbox"
    assert unknown["unresolvedInstances"][0]["master"] == "unknown_ip"

    rtl.write_text(
        "module gate(input clk, input [11:0] addr, input we, input [31:0] data, output [31:0] q);\n"
        "reg [31:0] mem[0:4095];\n"
        "always @(posedge clk) if (we) mem[addr] <= data;\n"
        "assign q = mem[addr]; endmodule\n"
    )
    memory = call("ecc_area_estimate", topModule="gate", clockPort="clk", frequencyMhz=100)
    assert memory["status"] == "unmapped_memory"
    assert memory["inferredMemories"][0]["bits"] == 131072
    assert list(tmp_path.iterdir()) == [rtl]
