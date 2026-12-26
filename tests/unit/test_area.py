"""Exercise the Stage A tools at the registry, subprocess and stdio boundaries."""

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from ecc_fixture import write_json

from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.protocol.jsonrpc import RpcError
from ecos_agent.protocol.server import Server
from ecos_agent.protocol.stdio import serve
from ecos_agent.security.output_budget import BUSINESS_PAYLOAD_BUDGET_BYTES, OutputBudgeter


def call(registry, name="ecc_area_estimate", *, error=False, **args):
    reply = registry.call(name, args)
    text = reply["content"][0]["text"]
    assert reply["isError"] is error, text
    assert registry.budget.fits_wire_budget(text)
    return json.loads(text)


def measurement(**overrides):
    return {
        "schemaVersion": "ecc-area-measurement-v1",
        "profileId": "fast-estimate-v1",
        "status": "complete",
        "topModule": "alu",
        "mappedStdCellAreaUm2": 72,
        "mappedStdCellCount": 20,
        "gateEquivalentNand2": 50,
        "nand2ReferenceAreaUm2": 1.44,
        "nand2ReferenceMaster": "NAND2X1_9TSVT",
        "breakdown": {"combCount": 20, "combAreaUm2": 72},
        "vtAreaBreakdown": {"svtUm2": 72},
        "timing": {
            "method": "abc_mapping_proxy",
            "abcDelayPs": 325,
            "staAvailable": False,
            "verifiedFmaxMhz": None,
            "setupWnsNs": None,
            "holdWnsNs": None,
        },
        "warnings": [],
        "unresolvedInstances": [],
        "macroInventory": [],
        "inferredMemories": [],
        **overrides,
    }


def success(data):
    return subprocess.CompletedProcess([], 0, json.dumps(data), "")


def test_complete(backend, tmp_path):
    registry, run = backend
    project = tmp_path / "nested project"
    project.mkdir()

    def invoke(argv, **options):
        output = Path(argv[-2])
        assert output.is_dir() and not output.is_relative_to(project)
        assert output.stat().st_mode & 0o077 == 0
        write_json(output / "measurement.json", {})
        assert argv == [
            sys.executable,
            "area-estimate",
            "--project",
            str(project),
            "--profile",
            "fast-estimate-v1",
            "--top",
            "alu",
            "--clock",
            "clk",
            "--frequency-mhz",
            "100.5",
            "--output-dir",
            str(output),
            "--json",
        ]
        assert options["timeout"] == 90 and options["shell"] is False
        return success(measurement(dieAreaUm2=999, templateFit=True))

    run.side_effect = invoke
    assert (
        call(
            registry(), projectId=project.name, topModule="alu", clockPort="clk", frequencyMhz=100.5
        )
        == measurement()
    )
    assert not Path(run.call_args.args[0][-2]).exists()


@pytest.mark.parametrize(
    ("status", "field", "row"),
    [
        ("unmapped_memory", "inferredMemories", {"type": "$mem_v2", "name": "ram", "bits": 65536}),
        (
            "unresolved_blackbox",
            "unresolvedInstances",
            {"master": "SRAM", "count": 2, "category": "unknown_cell"},
        ),
        (
            "partial",
            "unresolvedInstances",
            {"master": "$mem", "count": 1, "category": "generic_yosys"},
        ),
    ],
)
def test_incomplete_mapping(backend, status, field, row):
    registry, run = backend
    run.return_value = success(
        measurement(
            status=status,
            **{field: [row]},
            warnings=["check mapping"],
            dieAreaUm2=1,
            templateFit=True,
        )
    )
    result = call(registry(), noClock=True)
    assert "--no-clock" in run.call_args.args[0]
    assert result["status"] == status and result[field] == [row]
    assert result["warnings"] == ["check mapping"]
    assert "dieAreaUm2" not in result and "templateFit" not in result
    assert result["timing"]["staAvailable"] is False
    assert result["timing"]["verifiedFmaxMhz"] is None
    if status == "unresolved_blackbox":
        assert result["code"] == "UNRESOLVED_MACRO_GEOMETRY"


@pytest.mark.parametrize("pdk", [None, "ics55"])
def test_geometry(backend, pdk):
    registry, run = backend
    geometry = {
        "siteWidthUm": 0.2,
        "siteHeightUm": 1.8,
        "tapDistanceUm": 58,
        "tapCellWidthUm": 1,
        "sideEndcapWidthUm": 1,
        "boundaryCapHeightUm": 1.8,
        "macroPlacementHaloUm": 3,
        "macroRoutingHaloUm": 3,
        "macroDieMarginUm": 2,
        "ioDieMarginUm": 140,
        "cornerWidthUm": 119.5,
        "signalPadWidthUm": 30,
        "routingLayers": ["MET2", "MET3", "MET4", "MET5"],
        "nand2ReferenceMaster": "NAND2X1_9TSVT",
        "nand2ReferenceAreaUm2": 1.44,
        "libraryDigest": "a" * 64,
        "pdkDigest": "b" * 64,
    }
    run.return_value = success({**geometry, "extra": "x" * 50000})
    assert (
        call(registry("read-only"), "ecc_pdk_inspect", **({"pdk": pdk} if pdk else {})) == geometry
    )
    options = ["--pdk", pdk] if pdk else []
    assert run.call_args.args[0] == [sys.executable, "pdk", "inspect", *options, "--json"]
    assert run.call_args.kwargs["timeout"] == 30
    run.return_value = success({**geometry, "siteWidthUm": False})
    assert "geometry" in call(registry(), "ecc_pdk_inspect", error=True)["error"]


def test_policy_and_arguments(backend, tmp_path):
    registry, run = backend
    (tmp_path / "link").symlink_to(tmp_path.parent)
    assert "candidate" in call(registry("read-only"), error=True)["error"]
    for args in [
        {"projectId": ".."},
        {"projectId": "link"},
        {"frequencyMhz": -1},
        {"frequencyMhz": 0},
        {"clockPort": "clk", "noClock": True},
        {"topModule": "--help"},
    ]:
        call(registry(), error=True, **args)
    call(registry(), "ecc_pdk_inspect", error=True, pdk="../pdk")
    for args in [
        {"frequencyMhz": float("inf")},
        {"outputDir": "."},
        {"profile": "other"},
        {"noClock": 1},
    ]:
        with pytest.raises(RpcError) as exc:
            registry().call("ecc_area_estimate", args)
        assert exc.value.code == -32602
    run.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"schemaVersion": "unknown"},
        {"profileId": "other"},
        {"status": "bogus"},
        {"mappedStdCellCount": True},
        {"gateEquivalentNand2": float("nan")},
        {"inferredMemories": "bogus"},
        {"timing": None},
        {"timing": {**measurement()["timing"], "staAvailable": True}},
        {"timing": {**measurement()["timing"], "verifiedFmaxMhz": 900}},
    ],
)
def test_rejects_bad_measurements(backend, change):
    registry, run = backend
    run.return_value = success(measurement(**change))
    result = call(registry(), error=True)
    assert result["code"] == "diagnostic.contract_invalid"
    assert "ecc-area-measurement-v1" in result["error"]


@pytest.mark.parametrize("structured", [True, False])
def test_older_ecc(backend, structured):
    registry, run = backend
    message = "No such command 'area-estimate'."
    envelope = {
        "schema_version": 1,
        "occurrence_id": "err_12345678",
        "code": "cli.usage_error",
        "message": message,
    }
    stderr = json.dumps({"ecos_error": envelope}) if structured else message
    run.return_value = subprocess.CompletedProcess([], 2, "", stderr)
    result = call(registry(), error=True)
    assert result["code"] == "tool.not_available"
    assert "Upgrade ECC" in result["error"]
    assert result["ecos_error"]["code"] == "tool.not_available"
    assert "cli.usage_error" not in json.dumps(result)
    assert not Path(run.call_args.args[0][-2]).exists()


def test_timeout_and_other_errors(backend):
    registry, run = backend
    run.side_effect = subprocess.TimeoutExpired([], 90)
    assert call(registry(), error=True)["code"] == "resource.wall_timeout"
    assert not Path(run.call_args.args[0][-2]).exists()
    run.side_effect = None
    run.return_value = subprocess.CompletedProcess([], 0, "garbage", "")
    assert "invalid JSON" in call(registry(), error=True)["error"]
    run.return_value = subprocess.CompletedProcess([], 1, "", "missing PDK token=secret-value")
    error = call(registry(), error=True)
    assert "missing PDK" not in json.dumps(error) and "secret-value" not in json.dumps(error)
    assert error["code"] == "operation.compilation_failed"


def test_error_envelope_budget(backend, crash_envelope):
    registry, run = backend
    payload = {
        "ecos_error": crash_envelope,
        "stderr": "private-value",
        "repair_card": {"action_id": "repair", "numeric_facts_bp": {str(i): i for i in range(100)}},
    }
    run.return_value = subprocess.CompletedProcess([], 2, json.dumps(payload), "")
    result = call(registry(), error=True)
    assert result["truncated"] and result["ecos_error"]["code"] == "tool.segfault"
    assert result["ecos_error"]["occurrence_id"] == "err_abcdefgh"
    assert len(result["repair_card"]["numeric_facts_bp"]) == 8


@pytest.mark.parametrize(("limit", "repeat"), [(1024, 8), (1024, 127), (16384, 200)])
def test_large_inventory_framed_stdio(backend, limit, repeat):
    registry, run = backend
    rows = [{"master": '晶"\\' * 20, "count": 1, "category": "unknown_cell"}] * 500
    run.return_value = success(
        measurement(status="unresolved_blackbox", unresolvedInstances=rows, warnings=["x" * 50000])
    )
    server = Server(registry(limit=limit))
    server.dispatch("initialize", {"protocolVersion": "2025-06-18"})
    request = {
        "jsonrpc": "2.0",
        "id": '測"' * repeat,
        "method": "tools/call",
        "params": {"name": "ecc_area_estimate", "arguments": {}},
    }
    body = json.dumps(request).encode()
    output = io.BytesIO()
    serve(
        io.BytesIO(f"Content-Length: {len(body)}\r\n\r\n".encode() + body), output, server.dispatch
    )
    wire = output.getvalue()
    assert len(wire) <= limit
    reply = json.loads(wire.split(b"\r\n\r\n")[1])
    assert reply["id"] == request["id"] and not reply["result"]["isError"]
    text = reply["result"]["content"][0]["text"]
    assert len(text.encode()) <= BUSINESS_PAYLOAD_BUDGET_BYTES
    assert OutputBudgeter(limit).fits_wire_budget(text)
    result = json.loads(text)
    assert result["truncated"] and result["status"] == "unresolved_blackbox"
    assert result["code"] == "UNRESOLVED_MACRO_GEOMETRY"
    assert result["timing"]["staAvailable"] is False
    assert result["timing"]["verifiedFmaxMhz"] is None
    if limit == 16384:
        assert result["inventoryCounts"]["unresolvedInstances"] == len(rows)
        assert result["unresolvedInstances"][0] == rows[0]
        assert result["mappedStdCellAreaUm2"] == 72


def test_measurements_require_local_ecc(monkeypatch):
    monkeypatch.setenv("ECC_API_TOKEN", "example")
    request = Mock()
    monkeypatch.setattr("ecos_agent.bootstrap.CloudClient.request", request)
    args = _parser().parse_args(
        ["--mode", "cloud", "--cloud-url", "https://example.invalid", "--policy", "candidate"]
    )
    _, registry = _discover(args)
    for name in ("ecc_area_estimate", "ecc_pdk_inspect", "ecc_timing_estimate"):
        assert "local mode" in call(registry, name, error=True)["error"]
    request.assert_not_called()


def test_error_card_is_sanitized_before_serialization(backend, crash_envelope):
    registry, run = backend
    payload = {
        "ecos_error": {**crash_envelope, "message": "token=private-value"},
        "repair_card": {"numeric_facts_bp": {"ok": 1, "bad": 2**53}},
    }
    run.return_value = subprocess.CompletedProcess([], 2, "", json.dumps(payload))
    result = call(registry(), "ecc_pdk_inspect", error=True)
    assert result["ecos_error"]["message"] == "token=[redacted]"
    assert result["repair_card"] == {"numeric_facts_bp": {"ok": 1}}


def test_missing_ecc_is_an_availability_error(backend, monkeypatch):
    registry, run = backend
    monkeypatch.setattr("ecos_agent.bootstrap.resolve_ecc_bin", lambda _: ())
    for name in ("ecc_area_estimate", "ecc_pdk_inspect", "ecc_timing_estimate"):
        result = call(registry(), name, error=True)
        assert result["code"] == "tool.not_available" and "ECC CLI unavailable" in result["error"]
    run.assert_not_called()


@pytest.mark.parametrize("status", ["failed", "resource_limit"])
def test_exit_one_keeps_bounded_facts(backend, status):
    registry, run = backend
    data = measurement(
        status=status,
        mappedStdCellCount=True,
        resourceUsage={"wallTimeSec": 30, "peakRssBytes": 2048, "stdout": "private-log"},
        warnings=["check mapping", "private-log", "stack trace"],
        error="private-log",
    )
    run.return_value = subprocess.CompletedProcess([], 1, json.dumps(data), "private-log")
    result = call(registry(), error=True)
    assert result["code"] == result["ecos_error"]["code"] == "operation.compilation_failed"
    assert result["status"] == status
    assert result["mappedStdCellAreaUm2"] == 72 and "mappedStdCellCount" not in result
    assert result["resourceUsage"] == {"wallTimeSec": 30, "peakRssBytes": 2048}
    assert result["warnings"] == ["check mapping"]
    assert "private-log" not in json.dumps(result) and "oom" not in json.dumps(result)


def test_success_projects_nested_fields(backend):
    registry, run = backend
    run.return_value = success(
        measurement(
            provenance={"libraryDigest": "abc", "raw": {"stderr": "private-log"}},
            breakdown={"combCount": 20, "seqCount": {"stack": "private-log"}},
            macroInventory=[{"master": "SRAM", "stderr": "private-log"}],
            warnings=["check mapping", "private-log"],
        )
    )
    result = call(registry())
    assert result["macroInventory"] == [{"master": "SRAM"}]
    assert result["breakdown"] == {"combCount": 20}
    assert result["provenance"] == {"libraryDigest": "abc"}
    assert result["warnings"] == ["check mapping"]
    assert "private-log" not in json.dumps(result)
