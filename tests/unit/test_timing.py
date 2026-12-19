"""Test timing measurements through the MCP registry and framed transport."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ecos_agent.protocol.jsonrpc import RpcError
from ecos_agent.protocol.server import Server
from ecos_agent.protocol.stdio import serve
from ecos_agent.security.output_budget import BUSINESS_PAYLOAD_BUDGET_BYTES

_NAME = "ecc_timing_estimate"


def measurement(**changes):
    return {
        "schemaVersion": "ecc-timing-measurement-v1",
        "profileId": "fast-timing-v1",
        "synthesisStrategy": "DELAY 1",
        "status": "complete",
        "topModule": "alu",
        "sdcSource": "generated_from_args",
        "sdcSummary": {
            "clockPort": "clk",
            "clockPeriodNs": 10,
            "targetFrequencyMhz": 100,
            "isVirtualClock": False,
            "sdcDigest": None,
        },
        "postSynthSta": {
            "corner": "post_synthesis",
            "wireloadModel": "zero_wireload",
            "targetFrequencyMhz": 100,
            "clockPeriodNs": 10,
            "setupWnsNs": -0.5,
            "setupTnsNs": -1.5,
            "setupNvp": 4,
            "postSynthFmaxMhz": 95.24,
            "verifiedSignoffFmaxMhz": None,
            "holdWnsNs": 0.18,
            "holdTnsNs": 0,
            "holdNvp": 0,
            "drvViolations": {"maxTransition": 1, "maxCapacitance": 0, "maxFanout": 0},
            "pathGroups": [
                {
                    "group": "reg2reg",
                    "worstSlackNs": -0.5,
                    "worstArrivalNs": 10.5,
                    "worstRequiredNs": 10,
                    "violatingCount": 4,
                    "pathCount": 5,
                }
            ],
        },
        "criticalPaths": [
            {
                "rank": 1,
                "pathGroup": "reg2reg",
                "startpoint": "a/Q",
                "endpoint": "b/D",
                "slackNs": -0.5,
                "arrivalNs": 10.5,
                "requiredNs": 10,
                "logicLevels": 35,
                "cellDelayNs": 10.5,
                "netDelayNs": 0,
                "bottleneckHint": "logic_depth",
                "topCells": [{"instance": "u1", "master": "NAND", "delayNs": 0.42}],
            }
        ],
        "areaMeasurement": {
            "schemaVersion": "ecc-area-measurement-v1",
            "status": "complete",
            "mappedStdCellAreaUm2": 72,
            "mappedStdCellCount": 20,
            "gateEquivalentNand2": 50,
            "nand2ReferenceAreaUm2": 1.44,
        },
        "warnings": [],
        **changes,
    }


def success(data):
    return subprocess.CompletedProcess([], 0, json.dumps(data), "")


def call(registry, *, error=False, **args):
    reply = registry.call(_NAME, args)
    text = reply["content"][0]["text"]
    assert reply["isError"] is error, text
    assert registry.budget.fits_wire_budget(text)
    return json.loads(text)


def test_complete(backend, tmp_path):
    registry, run = backend
    project = tmp_path / "nested project"
    project.mkdir()
    data = measurement()

    def invoke(argv, **options):
        output = Path(argv[-2])
        assert not output.is_relative_to(project) and output.stat().st_mode & 0o077 == 0
        assert argv == [
            sys.executable,
            "timing-estimate",
            "--project",
            str(project),
            "--profile",
            "fast-timing-v1",
            "--top",
            "alu",
            "--clock",
            "clk",
            "--frequency-mhz",
            "100",
            "--top-paths",
            "5",
            "--output-dir",
            str(output),
            "--json",
        ]
        assert options["timeout"] == 90 and options["shell"] is False
        (output / "timing.rpt").write_text("raw dump")
        for obj in (
            data,
            data["areaMeasurement"],
            data["postSynthSta"],
            data["postSynthSta"]["pathGroups"][0],
            data["criticalPaths"][0],
            data["criticalPaths"][0]["topCells"][0],
        ):
            obj["rawReport"] = "raw dump"
        return success(data)

    run.side_effect = invoke
    result = call(registry(), projectId=project.name, top="alu", clock="clk", frequency_mhz=100)
    run.assert_called_once()
    assert not Path(run.call_args.args[0][-2]).exists()
    assert "raw dump" not in json.dumps(result)
    assert "areaMeasurement" not in result and result["areaSummary"]["mappedStdCellCount"] == 20
    for key in (
        "schemaVersion",
        "profileId",
        "sdcSource",
        "sdcSummary",
        "postSynthSta",
        "criticalPaths",
    ):
        assert result[key] == measurement()[key]


def test_sdc_and_profile(backend, tmp_path):
    registry, run = backend
    p = tmp_path / "timing.sdc"
    p.write_text("create_clock -period 10 [get_ports clk]")

    def invoke(argv, **kwargs):
        snapshot = Path(argv[argv.index("--sdc") + 1])
        assert snapshot.parent == Path(argv[-2]) and snapshot.read_bytes() == p.read_bytes()
        assert argv[4:6] == ["--profile", "timing-opt-v1"]
        assert argv[-5:-3] == ["--top-paths", "10"]
        return success(
            measurement(
                profileId="timing-opt-v1", synthesisStrategy="DELAY 4", sdcSource="user_sdc"
            )
        )

    run.side_effect = invoke
    result = call(registry(), profile="timing-opt-v1", sdc=p.name, top_paths=10)
    assert result["sdcSource"] == "user_sdc"
    assert not Path(run.call_args.args[0][-2]).exists()


@pytest.mark.parametrize(
    "status,field,row",
    [
        ("unmapped_memory", "inferredMemories", {"name": "ram", "type": "$mem", "bits": 65536}),
        (
            "unresolved_blackbox",
            "unresolvedInstances",
            {"master": "SRAM", "category": "unknown_cell", "count": 3},
        ),
    ],
)
def test_incomplete(backend, status, field, row):
    registry, run = backend
    data = measurement(
        status=status, postSynthSta=None, criticalPaths=[], warnings=["check mapping"]
    )
    data["areaMeasurement"].update(status=status, **{field: [row] * 1000})
    run.return_value = success(data)
    result = call(registry(), no_clock=True)
    assert "--no-clock" in run.call_args.args[0]
    assert result["status"] == status and result["truncated"]
    assert result["postSynthSta"] is None and result["criticalPaths"] == []
    assert result["areaSummary"][field][0] == row
    assert result["areaSummary"]["inventoryCounts"][field] == 1000
    assert result["warnings"] == ["check mapping"]
    if status == "unresolved_blackbox":
        assert result["code"] == "UNRESOLVED_MACRO_GEOMETRY"


def test_no_constrained_paths(backend):
    registry, run = backend
    run.return_value = success(
        measurement(
            status="no_constrained_paths", postSynthSta=None, criticalPaths=[], areaMeasurement=None
        )
    )
    result = call(registry())
    assert result["status"] == "no_constrained_paths" and result["postSynthSta"] is None


@pytest.mark.parametrize("status", ["sta_failed", "resource_limit", "failed"])
def test_measurement_failure(backend, status):
    registry, run = backend
    data = measurement(
        status=status,
        postSynthSta=None,
        criticalPaths=[],
        warnings=["check mapping", "private-log"],
    )
    data["areaMeasurement"]["stdout"] = "private-log"
    run.return_value = subprocess.CompletedProcess([], 1, json.dumps(data), "private-log")
    result = call(registry(), error=True)
    assert result["status"] == status and result["postSynthSta"] is None
    assert result["areaSummary"]["mappedStdCellCount"] == 20
    assert result["code"] == result["ecos_error"]["code"] == "operation.compilation_failed"
    assert result["warnings"] == ["check mapping"] and "private-log" not in json.dumps(result)


def test_arguments_and_policy(backend, tmp_path):
    registry, run = backend
    (tmp_path / "link").symlink_to(tmp_path.parent)
    assert "candidate" in call(registry("read-only"), error=True)["error"]
    for args in [
        {"projectId": ".."},
        {"clock": "clk", "no_clock": True},
        {"top": "--bad"},
        {"frequency_mhz": 0},
        {"clockPort": "clk", "clock": "clk2"},
        {"sdc": "link/test.sdc"},
        {"sdc": "../file.sdc"},
        {"sdc": "."},
        {"sdc": "/etc/passwd"},
        {"sdc": "missing.sdc"},
    ]:
        call(registry(), error=True, **args)
    for args in [
        {"frequency_mhz": float("inf")},
        {"profile": "fast-estimate-v1"},
        {"top_paths": 11},
        {"top_paths": 0},
        {"top_paths": True},
        {"topPaths": 11},
        {"no_clock": 1},
        {"outputDir": "."},
    ]:
        with pytest.raises(RpcError) as exc:
            registry().call(_NAME, args)
        assert exc.value.code == -32602
    run.assert_not_called()


def test_aliases_and_path_count(backend):
    registry, run = backend
    data = measurement()
    data["criticalPaths"] *= 10
    run.return_value = success(data)
    result = call(registry(), topModule="alu", noClock=True, frequencyMhz=50, topPaths=2)
    assert len(result["criticalPaths"]) == 2 and result["truncated"]
    assert run.call_args.args[0][6:-3] == [
        "--top",
        "alu",
        "--frequency-mhz",
        "50",
        "--no-clock",
        "--top-paths",
        "2",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"schemaVersion": "bogus"},
        {"status": "bogus"},
        {"profileId": "timing-opt-v1"},
        {"postSynthSta": None},
        {"status": "failed"},
        {"criticalPaths": [1]},
        {"areaMeasurement": {"schemaVersion": "incorrect"}},
        *[
            {"postSynthSta": {**measurement()["postSynthSta"], **bad}}
            for bad in [
                {"corner": "signoff"},
                {"wireloadModel": "spef"},
                {"verifiedSignoffFmaxMhz": 200},
                {"setupWnsNs": float("nan")},
                {"setupNvp": True},
                {"pathGroups": [{"group": "other"}]},
            ]
        ],
    ],
)
def test_invalid(backend, change):
    registry, run = backend
    run.return_value = success(measurement(**change))
    result = call(registry(), error=True)
    assert result["code"] == "diagnostic.contract_invalid"
    assert "ecc-timing-measurement-v1" in result["error"]


@pytest.mark.parametrize("structured", [False, True])
def test_older_ecc(backend, structured):
    registry, run = backend
    msg = "No such command 'timing-estimate'."
    envelope = {
        "schema_version": 1,
        "occurrence_id": "err_12345678",
        "code": "cli.usage_error",
        "message": msg,
    }
    stderr = json.dumps({"ecos_error": envelope}) if structured else msg
    run.return_value = subprocess.CompletedProcess([], 2, "", stderr)
    result = call(registry(), error=True)
    assert result["code"] == "tool.not_available" and "Upgrade ECC" in result["error"]
    assert result["ecos_error"]["code"] == "tool.not_available"
    assert "cli.usage_error" not in json.dumps(result)
    assert not Path(run.call_args.args[0][-2]).exists()


def test_error_paths(backend, crash_envelope):
    registry, run = backend
    run.side_effect = subprocess.TimeoutExpired([], 90)
    assert call(registry(), error=True)["code"] == "resource.wall_timeout"
    assert not Path(run.call_args.args[0][-2]).exists()
    run.side_effect = None
    payload = {
        "ecos_error": crash_envelope,
        "stderr": "private-value",
        "repair_card": {"numeric_facts_bp": {str(i): i for i in range(100)}},
    }
    run.return_value = subprocess.CompletedProcess([], 2, json.dumps(payload), "")
    result = call(registry(), error=True)
    assert result["truncated"] and "private-value" not in json.dumps(result)
    assert result["ecos_error"]["code"] == "tool.segfault"
    assert result["ecos_error"]["occurrence_id"] == "err_abcdefgh"
    assert len(result["repair_card"]["numeric_facts_bp"]) == 8


@pytest.mark.parametrize(("limit", "repeat"), [(1024, 8), (1024, 127), (16384, 200)])
def test_wire_budget(backend, limit, repeat):
    registry, run = backend
    data = measurement(warnings=["x" * 50000])
    long_name = '晶"\\' * 1000
    data["criticalPaths"] = [
        {**data["criticalPaths"][0], "rank": i, "startpoint": long_name} for i in range(1, 21)
    ]
    run.return_value = success(data)
    server = Server(registry(limit=limit))
    server.dispatch("initialize", {"protocolVersion": "2025-06-18"})
    request = {
        "jsonrpc": "2.0",
        "id": '測"' * repeat,
        "method": "tools/call",
        "params": {"name": _NAME, "arguments": {"top_paths": 10}},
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
    result = json.loads(text)
    assert result["truncated"] and result["status"] == "complete"
    sta = result["postSynthSta"]
    assert sta["verifiedSignoffFmaxMhz"] is None and sta["corner"] == "post_synthesis"
    assert sta["wireloadModel"] == "zero_wireload" and sta["setupWnsNs"] == -0.5
    if limit == 16384:
        assert result["areaSummary"]["mappedStdCellAreaUm2"] == 72
        assert sta["pathGroups"] == data["postSynthSta"]["pathGroups"]
        assert [row["rank"] for row in result["criticalPaths"]] == list(range(1, 11))
