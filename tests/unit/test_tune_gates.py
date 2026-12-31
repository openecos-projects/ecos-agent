"""Exercise acceptance using ECC records at the public command boundary."""

import json
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest
from ecc_fixture import PLACEOPT_STEPS, write_json

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.preflight import preflight_summary
from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.adapters.ecc_backend.signoff import verify_lec
from ecos_agent.core.errors import ToolError
from ecos_agent.runtime.project import LocalProject
from ecos_agent.sessions.facade import LocalTune
from ecos_agent.sessions.standalone.goals import downstream_steps
from ecos_agent.sessions.standalone.planner import blocker
from ecos_agent.sessions.standalone.ranking import rank_finished

EMIR = dict(
    code="config-emir",
    cause_step="emir",
    severity="blocker",
    scope="workspace",
    facts={"detail": "emir_ecc.json"},
    actions=[{"label_fallback": "Provide device.tech"}],
)
RCX = dict(
    code="pdk-rcx",
    cause_step="rcx",
    severity="blocker",
    summary="Restore the process map",
    facts=dict(role="map", path="itf/rcx.map", kind="wrong_path", found_at=["maps/rcx.map"]),
)


def diagnosis(*rows):
    return {"preflight": {"status": "blocked", "diagnostics": list(rows)}}


def test_scope_checks_all_causes_and_preserves_remediation():
    warnings = []
    data = diagnosis(EMIR, RCX)
    data["preflight"]["earliest_blocked_step"] = "emir"
    stop = blocker(data, {"emir"}, warnings)
    assert stop["stopReason"] == "preflight_blocked"
    failure = stop["lastFailure"]
    assert failure["code"] == "pdk-rcx" and failure["failedStep"] == "rcx"
    assert failure["hint"] == RCX["summary"]
    assert RCX["facts"].items() <= failure.items()
    assert "base PDK" in failure["guidance"] and "GDS layer map" in failure["guidance"]
    assert warnings[0]["severity"] == "warning" and not warnings[0]["blocking"]
    assert warnings[0]["remediation"] == "Provide device.tech"
    assert warnings[0]["path"] == "emir_ecc.json"
    assert not blocker(data, {"emir", "rcx"})
    assert EMIR["severity"] == "blocker"


@pytest.mark.parametrize(
    "extra",
    [
        {"cause_step": "synthesis"},
        {"cause_step": None},
        {"category": "safety"},
        {"scope": "global"},
        {"code": "workspace_busy"},
        {"blocked_steps": ["sta"]},
        {"affected_steps": ["placement"]},
    ],
)
def test_unknown_global_and_upstream_blockers_are_never_downgraded(extra):
    row = {"severity": "blocker", "cause_step": "emir", "code": "unavailable", **extra}
    assert blocker(diagnosis(row), {"emir"})["stopReason"] == "preflight_blocked"


def test_legacy_and_topology_dependencies():
    steps = dict.fromkeys(["synthesis", "placement", "rcx", "sta", "emir"])
    preflight = {"status": "blocked", "earliest_blocked_step": "rcx"}
    assert not blocker({"preflight": preflight}, downstream_steps({}, steps, ["placement"]))
    assert blocker({"preflight": preflight}, downstream_steps({}, steps, ["sta"]))
    nodes = {
        "sta": {"needs": {"parasitics": "rcx"}},
        "rcx": {"design_source": "placement"},
        "placement": {"design_source": "synthesis"},
    }
    snapshot = {"flow": {"topology": {"steps": nodes}}}
    assert downstream_steps(snapshot, steps, ["sta"]) == {"emir"}
    checks = [{"id": "config-emir", "step": "emir", "status": "blocker"}]
    assert preflight_summary({"diagnostics": [EMIR], "checks": checks})["blockerCount"] == 1
    assert not blocker({"preflight": {"checks": checks}}, {"emir"})


@pytest.mark.parametrize("step", ["placement", "cts", "routing"])
def test_placeopt_preflight_blocks_dependent_stages(step):
    flow = dict.fromkeys(PLACEOPT_STEPS)
    downstream = downstream_steps({}, flow, ["sta"])
    issue = dict(code="tool.not_available", cause_step=step, severity="blocker")
    failure = blocker(diagnosis(issue), downstream)
    assert failure["lastFailure"]["failedStep"] == step


@pytest.fixture
def project(tmp_path):
    write_json(
        tmp_path / "project.json",
        {
            "workspaces": [{"workspace_id": "base", "workspace_path": "base"}],
        },
    )
    home = tmp_path / "base/home"
    home.mkdir(parents=True)
    write_json(
        home / "engineering-snapshot.json",
        {
            "flow": {
                "steps": [
                    {"name": name, "state": "Success"}
                    for name in ("synthesis", "post_route_lec", "rcx", "sta", "emir")
                ]
            },
            "metrics": [{"id": "sta_setup_wns", "value": 1, "unit": "ns"}],
            "checklist": {"items": [{"id": "artifact.post_route_lec.result", "state": "pass"}]},
        },
    )
    return LocalProject(tmp_path, None)


def engine(project, gate, diagnosis_result):
    runner = EccSubprocessRunner(["ecc"], project.path)

    def run(*args, **kwargs):
        if args[:2] == ("signoff", "check"):
            assert args[2:] == (
                "--profile",
                "physical_signoff",
                "--project",
                str(project.path),
                "--workspace",
                "base",
                "--json",
            )
            assert kwargs["accepted"] == (0, 6, 7)
            return [{"gate": "lec_proven", **gate}]
        if args[0] == "diagnose":
            return diagnosis_result
        return []

    runner.run = run
    return LocalTune(Mock(read=LocalRead(project.path, runner, {}), runner=runner))


def test_historical_workspace_remains_readable_without_starting_a_new_run(project, backend):
    registry, run = backend
    names = [
        *PLACEOPT_STEPS[:4],
        "preplace",
        "diff_opt",
        "diff_sizing",
        "placement",
        "legalization",
        "cts",
        "timing_optimization",
        *PLACEOPT_STEPS[6:],
    ]
    assert len(names) == 22
    steps = [{"name": step, "state": "Success"} for step in names]
    metric = dict(id="effective_std_cell_utilization", scope="timing_optimization")
    snapshot = project.workspace("base") / "home/engineering-snapshot.json"
    write_json(
        snapshot, dict(flow=dict(steps=steps), metrics=[dict(metric, unit="ratio", value=0.8)])
    )
    saved = snapshot.read_bytes()
    replies = {
        "diagnose": {},
        "status": steps,
        "log": [],
        "report": [{"step": "legalization"}],
        "version": {"version": "1.0"},
    }
    run.side_effect = lambda argv, **_: CompletedProcess(argv, 0, json.dumps(replies[argv[1]]))
    reader = registry("read-only")
    args = {"workspaceId": "base"}
    result = reader.call("ecc_diagnose", args)
    assert json.loads(result["content"][0]["text"])["metrics"]["timingOptUtilization"] == 0.8
    result = reader.call("ecc_read_report", {**args, "stepId": "legalization"})
    assert json.loads(result["content"][0]["text"]) == replies["report"]
    result = registry("candidate").call("ecc_tune_session", {**args, "action": "start"})
    assert result["isError"] and "17-step PlaceOpt" in result["content"][0]["text"]
    assert snapshot.read_bytes() == saved and not list(project.path.glob("cand_*"))


@pytest.mark.parametrize(
    ("gate", "satisfied"),
    [
        (dict(status="fail", reason="lec_stale"), False),
        (dict(status="fail", reason="lec_not_proven"), False),
        (dict(status="unknown", reason="lec_evidence_invalid"), False),
        (dict(status="unknown", reason="lec_not_required", required=False), True),
        (dict(status="pass", reason="lec_proven", source="parent/lec"), True),
    ],
)
def test_baseline_shortcut_reconciles_saved_pass_and_scoped_blockers(project, gate, satisfied):
    tune = engine(project, gate, diagnosis(EMIR))
    result = tune.call({"action": "start", "workspaceId": "base", "targets": {"minSetupWnsNs": 0}})
    assert result["baselineGoalSatisfied"] is satisfied
    assert (result["stopReason"] == "baseline_satisfied") is satisfied
    assert result["preflightWarnings"][0]["code"] == "config-emir"
    assert result["baselineMetrics"]["lecReason"] == gate["reason"]


@pytest.mark.parametrize(
    "args",
    [
        {"to": "emir", "targets": {"minSetupWnsNs": 0}},
        {"targets": {"maxIrDropMv": 20}},
        {"targets": {"maxVssBounceRatio": 0.1}},
    ],
)
def test_explicit_or_required_emir_blocks_even_when_other_checks_pass(project, args):
    tune = engine(project, {"status": "pass"}, diagnosis(EMIR))
    result = tune.call({"action": "start", "workspaceId": "base", **args})
    assert result["stopReason"] == "preflight_blocked"
    assert result["lastFailure"]["code"] == "config-emir"


@pytest.mark.parametrize(
    ("code", "status", "reason", "expected", "comparison"),
    [
        (0, "pass", "lec_proven", "pass", "improved"),
        (6, "pass", "lec_proven", "pass", "improved"),
        (7, "unknown", "lec_not_required", "waived", "improved"),
        (6, "fail", "lec_stale", "fail", "invalid_signoff_evidence"),
        (6, "fail", "lec_not_proven", "fail", "invalid_signoff_evidence"),
        (7, "unknown", "lec_evidence_invalid", "unknown", "incomplete_evidence"),
        (2, "pass", "lec_proven", "unknown", "incomplete_evidence"),
    ],
)
def test_candidates_use_individual_gate(
    project, monkeypatch, code, status, reason, expected, comparison
):
    gate = dict(
        gate="lec_proven", status=status, reason=reason, required=reason != "lec_not_required"
    )
    raw = [{"signoff": "check", "status": "fail"}, {"gate": "gds", "status": "fail"}, gate]
    run = Mock(return_value=CompletedProcess([], code, json.dumps(raw), ""))
    monkeypatch.setattr("ecos_agent.adapters.ecc_backend.client.run_bounded", run)
    metrics = {"postRouteLec": "pass", "setupWnsNs": 1}
    trial = dict(workspaceId="base", params={}, status="succeeded", metrics=metrics)
    state = dict(
        rounds=[{"candidates": [trial]}],
        targets={"minSetupWnsNs": 0},
        objective="timing",
        _required=["postRouteLec"],
        baselineMetrics={"setupWnsNs": -1, "postRouteLec": "pass"},
    )
    rank_finished(state, EccSubprocessRunner(["ecc"], project.path), project)
    assert metrics["postRouteLec"] == expected
    assert trial["comparison"] == comparison
    assert state["bestGoalSatisfied"] is (comparison == "improved")


def test_legacy_cli_and_malformed_reports(project):
    runner = EccSubprocessRunner([], project.path)
    metrics = {"postRouteLec": "pass"}
    verify_lec(runner, project, "base", metrics, [])
    assert metrics == {"postRouteLec": "pass"}
    runner.command = ("ecc",)
    runner.run = Mock(side_effect=ToolError("ECC command exited with status 2: unknown command"))
    verify_lec(runner, project, "base", metrics, [])
    assert metrics == {"postRouteLec": "pass"}
    runner.run = Mock(return_value=[{"gate": "other", "status": "pass"}])
    verify_lec(runner, project, "base", {}, [])
    runner.run.assert_not_called()
    verify_lec(runner, project, "base", metrics, [])
    assert metrics["postRouteLec"] == "unknown"


@pytest.mark.parametrize(
    ("message", "kind", "locations"),
    [
        (
            "RCX mapping_file wrong_path: expected expected.map, found other/map under the PDK root.",
            "wrong_path",
            ["other/map"],
        ),
        ("Restore missing RCX mapping_file: expected.map.", "missing", []),
    ],
)
def test_reduced_ecc_rcx_records_keep_file_guidance(message, kind, locations):
    from ecos_agent.adapters.ecc_backend.brief import Brief
    from ecos_agent.adapters.ecc_backend.summaries import diagnosis as compact
    from ecos_agent.security.output_budget import OutputBudgeter

    row = {**RCX, "facts": {"detail": "expected.map"}, "summary": message}
    out = Brief(OutputBudgeter(16384))
    compact(out, {**diagnosis(row), "flow": {"log": "x" * 20000}}, {})
    item = out.data["preflight"]["blockers"][0]
    assert item["code"] == "pdk-rcx" and item["role"] == "mapping_file"
    assert item["path"] == "expected.map" and item["kind"] == kind
    assert item["found_at"] == locations and item["remediation"] == message


def test_required_raw_issues_and_nonrequired_warnings():
    issue = dict(component="pdk-rcx", status="fail", required=True, detail="map", **RCX["facts"])
    preflight = {"issues": [issue, {**issue, "required": False}]}
    rows = preflight_summary(preflight)["blockers"]
    assert len(rows) == 1 and RCX["facts"].items() <= rows[0].items()


def test_out_of_scope_preflight_does_not_prevent_candidate_planning(project):
    tune = engine(project, {"status": "pass"}, diagnosis(EMIR))
    tune.create_round = Mock(side_effect=lambda _p, state, _s: state.update(status="completed"))
    result = tune.call({"action": "start", "workspaceId": "base", "targets": {"minSetupWnsNs": 2}})
    tune.create_round.assert_called_once()
    assert result["toStep"] == "sta" and result["preflightWarnings"][0]["code"] == "config-emir"


def test_fresh_gate_overrides_only_the_saved_proof(project):
    runner = EccSubprocessRunner(["ecc"], project.path)
    gate = {"gate": "lec_proven", "status": "pass", "reason": "lec_proven"}
    runner.run = Mock(return_value=[gate])
    metrics = {
        "postRouteLec": "fail",
        "blockedQualityGates": ["artifact.post_route_lec.result", "other"],
    }
    verify_lec(runner, project, "base", metrics, [])
    assert metrics["postRouteLec"] == "pass" and metrics["blockedQualityGates"] == ["other"]
    gate["stale"] = True
    verify_lec(runner, project, "base", metrics, [])
    assert metrics["postRouteLec"] == "fail"
