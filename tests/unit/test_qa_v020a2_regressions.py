"""ECC QA regressions exercised with standalone CLI doubles and local artifacts."""

import json
import os
import sys
from unittest.mock import Mock

import pytest
from ecc_fixture import write_json

from ecos_agent.adapters.ecc_backend import summaries
from ecos_agent.adapters.ecc_backend.brief import bounded
from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.diagnostics import attach_sta_attribution
from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.adapters.ecc_backend.run_failure import failure_detail
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.core.models import PolicyTier
from ecos_agent.runtime.json_stream import _object
from ecos_agent.security.output_budget import OutputBudgeter, json_text


@pytest.fixture
def reader(tmp_path):
    (tmp_path / "cand_test").mkdir()
    entry = {"workspace_id": "cand_test", "workspace_path": "cand_test"}
    write_json(tmp_path / "project.json", {"workspaces": [entry]})
    return LocalRead(tmp_path, Mock(spec=EccSubprocessRunner), {"chipgeom_probe_cli": "/bin/probe"})


def test_geometry_manifest_selection(reader):
    def save(relative, content, stamp):
        path = reader.root / "cand_test" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        os.utime(path, (stamp, stamp))
        return path

    def selected():
        reader.geometry_probe({"workspaceId": "cand_test"})
        return reader.runner.run.call_args.args[1]

    save("17_harden_ecc/.generations/v/output/timing_models/manifest.json", '{"meta":{}}', 99)
    save("new/manifest.json", '{"meta":{},"corners":["slow"]}', 100)
    save("other/manifest.json", '{"summary":"shapes"}', 101)
    save("other/.staging/v/output/geometry.manifest", "", 102)
    for i, data in enumerate(
        [
            {"corners": []},
            {"meta": {"generator": "other"}},
            {},
            {"shapes": [0] * 4096, "libs": []},
            {"view": {}, "timing_models": {}},
        ]
    ):
        save(f"bad{i}/geometry/manifest.json", json.dumps(data), 110 + i)
    with pytest.raises(ToolError, match="manifest not found"):
        selected()
    for stamp, (relative, data) in enumerate(
        [
            ("old/manifest.json", "schema_version=1\nshapes=file.bin\n"),
            ("latest/manifest.json", '{"layers":[]}'),
            ("big/manifest.json", json.dumps({"schema_version": 1, "shapes": [0] * 4096})),
            ("output/Geometry/manifest.json", '{"sidmap":{}}'),
            ("last/manifest.json", '{"view":"design"}'),
        ],
        10,
    ):
        assert str(save(relative, data, stamp)) == selected()
    explicit = save("16_emir_ecc/.generations/v/output/geometry/geometry.manifest", "", 1)
    assert selected() == str(explicit)
    assert str(save("next/geometry-manifest.json", "{}", 2)) == selected()


def test_both_geometry_tools_keep_query_after_large_array(tmp_path, backend, monkeypatch):
    executable = tmp_path / "chipgeom-probe-cli"
    executable.write_text(r"""#!/usr/bin/env python3
import json, sys
print('{"design":"floo","connectivity":[', end='')
row = json.dumps({"name": 'a"b\\c[{,}]', "data": "x" * 1024}) + ","
for _ in range(21 * 1024):
    sys.stdout.write(row)
print('null],', end='')
print(json.dumps({
    "net_count": 42, "shape_count": 20000,
    "net_query": {"name":"clk", "shape_ids":list(range(10000)), "endpoints":["pin"]*2000},
    "name_query": None, "layers":[{"name":"M1","shape_count":23,"colors":"unused"}]
})[1:])
""")
    executable.chmod(0o755)
    (tmp_path / "geometry.manifest").touch()
    monkeypatch.setattr(
        "ecos_agent.bootstrap.discover_optional_tools",
        lambda: {"ecc_fe": None, "chipgeom_probe_cli": str(executable)},
    )
    registry = backend[0]()
    for name, key in (("ecc_geometry_probe", "manifestPath"), ("ecc_geom_probe", "path")):
        response = registry.call(name, {key: "geometry.manifest"})
        assert not response["isError"]
        payload = response["content"][0]["text"]
        assert len(payload.encode()) <= 5000
        brief = json.loads(payload)
        assert brief["net_count"] == 42 and brief["design"] == "floo"
        assert brief["omittedLargeFields"] == ["connectivity"]
        assert brief["net_query"]["shape_ids"] == list(range(32))
        assert brief["net_query"]["endpoints_truncated"]
        assert brief["net_query"]["shape_ids_truncated"]
        assert "name_query" not in brief
        assert brief["layers"] == [{"name": "M1", "shape_count": 23}]


def test_aggregate_member_limit():
    raw = json.dumps({"a": "x" * 20, "b": "y" * 20, "c": "z" * 20, "tail": 1})
    result = _object(iter(raw), frozenset(), 32, 32, total_limit=45)
    assert result == {"a": "x" * 20, "b": "y" * 20, "tail": 1, "omittedLargeFields": ["c"]}


@pytest.mark.parametrize("bad", ["[123456, ]", '{"nested":[123456,\n]}', '[{"x":123456, }]'])
def test_omitted_field_trailing_comma(bad):
    raw = '{"big":' + bad + ',"tail":1}'
    for width in range(1, len(raw) + 1):
        chunks = (raw[i : i + width] for i in range(0, len(raw), width))
        with pytest.raises(ValueError):
            _object(chunks, frozenset({"big"}), 3, 32)


def test_probe_error_and_non_object_fallback(tmp_path):
    probe = tmp_path / "chipgeom-probe"
    probe.symlink_to(sys.executable)
    runner = EccSubprocessRunner([], tmp_path)
    command = (str(probe), "-c")
    assert runner.run("print('[1,2]'); exit(3)", command=command, accepted=(3,)) == [1, 2]
    with pytest.raises(ToolError, match="invalid JSON"):
        runner.run("print('{\"bad\":}')", command=command)
    with pytest.raises(ToolError, match="ECC command returned invalid JSON"):
        runner.run("print('{}' + ' ' * 262144 + 'garbage')", command=command)
    with pytest.raises(StructuredToolError) as error:
        runner.run("""print('{"error":"bad_manifest"}'); exit(2)""", command=command)
    assert error.value.payload["code"] == "bad_manifest"


@pytest.mark.parametrize("checklist_size", [295, 452])
def test_failure_brief_keeps_triage_before_eight_corner_coverage(checklist_size):
    totals = dict(
        total_violating_endpoints=999,
        reported_violating_endpoints=150,
        details_truncated=True,
        endpoints_truncated=False,
        coverageTotal=8,
        missing_corners=["slow"],
    )
    coverage = [
        dict(
            corner=f"corner{i}",
            analysis_type="setup",
            coverage_status="partial",
            total_violating_endpoints=100,
            truncation_reason="x" * 145,
        )
        for i in range(8)
    ]
    triage = dict(
        verdict="blocked",
        failureDomain="timing",
        closureGap="large",
        qualityPotentialScore=73,
        qualityPotentialStatus="low",
        criticalPathAnatomy={"logicLevels": 12, "startPoint": "launch:Q"},
        preRouteEarlyWarning=dict(triggered=True, severity="PRUNE", rerunFromStep="cts"),
    )
    raw = dict(
        status="failed",
        root_cause={"code": "sta.setup"},
        metrics={"setupWnsNs": -2.3},
        qorTriage=triage,
        staCoverage={**totals, "coverage": coverage},
        staAttribution=[{"pathId": "critical"}] * 3,
        diagnostics=[{"summary": "x" * 200}] * 85,
        checklist={"failed": ["gate_" + str(i) for i in range(checklist_size)]},
    )
    assert len(json_text(raw)) > 22000
    result = bounded(lambda _: raw, OutputBudgeter(16384), summaries.diagnosis)(
        {"maxCriticalPaths": 1}
    )
    assert len(json_text(result).encode()) <= 5000
    assert result["qorTriage"] == {
        **triage,
        "preRouteEarlyWarning": {**triage["preRouteEarlyWarning"], "advisoryOnly": True},
    }
    assert result["staAttribution"] == [{"pathId": "critical"}]
    assert result["staCoverage"].items() >= totals.items()
    corners = result["staCoverage"]["coverage"]
    assert corners[0]["corner"] == "corner0"
    if checklist_size == 295:
        assert "truncation_reason" not in corners[0]
    else:
        assert "checklist" not in result and corners == coverage


def test_small_clockless_brief_and_core_triage():
    core = dict(verdict="blocked", failureDomain="timing", closureGap="large")
    raw = dict(
        no_clock=True,
        noClock=True,
        noClockBudgetNs=10,
        noClockBudgetSource="default_100mhz",
        qorTriage={**core, "criticalPathAnatomy": {"detail": "z" * 2000}},
    )
    result = bounded(lambda _: raw, OutputBudgeter(1024), summaries.diagnosis)({})
    assert result["no_clock"] is result["noClock"] is True
    assert result["noClockBudgetNs"] == 10 and result["noClockBudgetSource"] == "default_100mhz"
    assert result["qorTriage"] == core


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"start_point": "ddr_in[0]"}, "io_or_clock_constraint"),
        ({"launchClock": "core", "captureClock": "ddr"}, "io_or_clock_constraint"),
        ({"arrival_ns": 10}, "io_or_clock_constraint"),
        ({"slack_ns": -9}, "io_or_clock_constraint"),
        ({"logicLevels": 2, "arrivalNs": 2, "endPoint": "out"}, "io_or_clock_constraint"),
        ({"startPoint": "in", "analysisType": "hold"}, "hold_violation"),
        ({"startPoint": "in", "clockNetworkDelayDeltaNs": -1}, "clock_skew"),
        ({}, "interconnect_dominated"),
    ],
)
def test_ddr_sta_attribution(extra, expected):
    path = dict(logicLevels=0, cellDelayNs=0.02, netDelayNs=0.3, slackNs=-1, analysisType="setup")
    report = {"criticalPaths": [{**path, **extra}]}
    attach_sta_attribution(report)
    assert report["staAttribution"][0]["bottleneckCategory"] == expected


@pytest.mark.parametrize("arrival", [10.0, None])
def test_zero_level_io_with_dominant_routing_delay(arrival):
    path = dict(
        start_point="ddr_in",
        logic_levels=0,
        cellDelayNs=0.0,
        netDelayNs=9.95,
        arrival_ns=arrival,
        slack_ns=-1.0,
    )
    report = {"criticalPaths": [path]}
    attach_sta_attribution(report)
    row = report["staAttribution"][0]
    assert row["logicLevels"] == 0 and row["bottleneckCategory"] == "interconnect_dominated"


def failing_runner(root, data):
    script = f"print({json.dumps(data)!r}); raise SystemExit(4)"
    return EccSubprocessRunner([sys.executable, "-c", script], root)


@pytest.mark.parametrize(
    "source",
    ["/private/path", "../x", "logs/../x", "file:///file", r"logs\bad", "a:b", "a b", "a\nb"],
)
def test_structured_cli_error_allowlist_and_redaction(tmp_path, source):
    record = dict(
        kind="error",
        error="unknown_param",
        param="p" * 150,
        source=source,
        reason='token=hidden "/home/private file" file:///private/path',
        hint="open '/home/project stuff' /private/path " + "x" * 500,
        private="sensitive",
    )
    with pytest.raises(StructuredToolError) as exc:
        failing_runner(tmp_path, [{"status": "ok"}, record]).run("param", "list")
    data = exc.value.payload
    assert data["error"] == str(exc.value) == "unknown_param: token=[redacted] <path> <path>"
    assert data["exitCode"] == 4 and data["code"] == "unknown_param"
    assert data["param"] == "p" * 128 and len(data["hint"]) == 320
    assert data["hint"].startswith("open <path> <path> ")
    assert "private" not in data and "source" not in data


def test_missing_log_is_evidence_but_unknown_step_propagates(reader):
    args = dict(workspaceId="cand_test", stepId="sta", errorsOnly=True)
    reader.runner = failing_runner(
        reader.root, [{"log_status": "missing", "source": "log/sta.log"}]
    )
    (row,) = reader.read_log(args)
    assert row["step"] == "sta" and row["source"] == "log/sta.log"
    assert row["log_status"] == "missing" and "ecc_diagnose" in row["hint"]
    reader.runner = failing_runner(
        reader.root,
        [
            {"log_status": "missing"},
            {"error": "unknown_step", "step": "sta", "log_status": "missing"},
        ],
    )
    with pytest.raises(StructuredToolError, match="unknown_step: step 'sta'"):
        reader.read_log(args)


@pytest.mark.parametrize("extra", [{"code": 13}, {"code": 13.0}, {"error": 13}, {}])
def test_missing_log_permission_denied_propagates(reader, extra):
    record = {"log_status": "missing", "reason": "permission denied", **extra}
    reader.runner = failing_runner(reader.root, record)
    with pytest.raises(StructuredToolError, match="permission denied") as exc:
        reader.read_log(dict(workspaceId="cand_test", stepId="sta", errorsOnly=True))
    assert exc.value.payload.get("code") == ("13" if extra else None)
    reader.runner = failing_runner(
        reader.root,
        [{"log_status": "missing"}, {"reason": "permission denied"}],
    )
    with pytest.raises(StructuredToolError, match="permission denied"):
        reader.read_log(dict(workspaceId="cand_test", stepId="sta", errorsOnly=True))


def test_explicit_error_precedes_status_and_stderr_precedes_stdout(tmp_path):
    rows = [{"log_status": "ok"}, {"kind": "error", "error": "unknown_step"}]
    with pytest.raises(StructuredToolError, match="unknown_step"):
        failing_runner(tmp_path, rows).run("log")
    script = f"import sys; print({json.dumps(rows)!r}); print('No such command',file=sys.stderr); exit(2)"
    with pytest.raises(ToolError, match="status 2: unknown command"):
        EccSubprocessRunner([sys.executable, "-c", script], tmp_path).run("log")


def test_cli_error_falls_back_for_plain_unknown_or_oversized(tmp_path):
    runner = failing_runner(tmp_path, {"error": "bad"})
    with pytest.raises(ToolError, match="ECC command exited with status 4$"):
        runner.run("log", plain=True)
    runner = EccSubprocessRunner(
        [sys.executable, "-c", "print('unknown command'); exit(2)"], tmp_path
    )
    with pytest.raises(ToolError, match="status 2: unknown command"):
        runner.run("log")
    script = "import json; print(json.dumps(dict(reason='a'*262144))); exit(4)"
    with pytest.raises(ToolError, match="ECC command exited with status 4$"):
        EccSubprocessRunner([sys.executable, "-c", script], tmp_path).run("log")


@pytest.mark.parametrize(
    ("args", "options"),
    [
        ({"to": "sta"}, ["--to=sta", "--resume"]),
        ({"resume": True, "to": "sta"}, ["--to=sta", "--resume"]),
        ({"from": "cts", "to": "sta"}, ["--from=cts", "--to=sta"]),
        ({"force": True, "only": "cts"}, ["--only=cts", "--force"]),
    ],
)
def test_candidate_valid_selectors(reader, args, options):
    writer = LocalMutate(reader, PolicyTier.CANDIDATE)
    writer.candidate_run({"candidateId": "cand_test", **args})
    assert reader.runner.run.call_args.args[5:] == (*options, "--plain")


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"to": "sta", "resume": False}, "flow_range_requires_pair"),
        ({"only": "sta", "from": "cts"}, "selector_conflict"),
        ({"only": "sta", "to": "sta"}, "selector_conflict"),
        ({"only": "sta", "resume": True}, "selector_conflict"),
        ({"from": "cts", "resume": True}, "selector_conflict"),
        ({"to": "sta", "force": True}, "force_requires_only"),
    ],
)
def test_candidate_rejects_conflicts_before_launch(reader, args, code):
    writer = LocalMutate(reader, PolicyTier.CANDIDATE)
    with pytest.raises(StructuredToolError) as caught:
        writer.candidate_run({"candidateId": "cand_test", **args})
    detail = caught.value.payload
    assert detail["status"] == "failed" and detail["code"] == code
    assert detail["reason"] and detail["hint"]
    reader.runner.run.assert_not_called()


def test_plain_run_failure_preserves_selector_and_redacts_evidence():
    output = 'error=flow_range_requires_pair step=sta reason="token=hidden /private/path"'
    detail = failure_detail(2, output, {})
    assert detail["failedStep"] == "sta" and detail["code"] == "flow_range_requires_pair"
    assert "resume" in detail["hint"] and detail["reason"] == "token=[redacted] <path>"
    detail = failure_detail(2, output + "\nfailed_step=cts failure_kind=tool_error", {})
    assert detail["failedStep"] == "cts" and detail["failureKind"] == "tool_error"
    assert detail["code"] == "run_failed" and "reason" not in detail
    detail = failure_detail(2, output + "\nInvalid committed design path", {})
    assert detail["code"] == "workspace_reuse_failed"


def test_authoritative_failure_uses_only_its_own_fields():
    output = (
        'error=unknown_step step=old reason="stale failed_step=old" reason_log=old.log\n'
        "Invalid committed design path\n"
        """failure_kind=tool_error error=tool_failed reason='see "/home/private design"' """
        """hint="open file:///private/file" reason_log=file:///private/log"""
    )
    assert failure_detail(1, output, {}) == {
        "exitCode": 1,
        "code": "tool_failed",
        "failureKind": "tool_error",
        "reason": "see <path>",
        "hint": "open <path>",
    }
