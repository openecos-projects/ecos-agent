import pytest
from ecc_fixture import PLACEOPT_STEPS, write_json

from ecos_agent.adapters.ecc_backend.quality import measurements, read_snapshot
from ecos_agent.core.errors import ToolError
from ecos_agent.sessions.standalone.evidence import goal_check, snapshot_evidence
from ecos_agent.sessions.standalone.goals import resolve_goals
from ecos_agent.sessions.standalone.ranking import rank_finished

STEPS = dict.fromkeys(PLACEOPT_STEPS, "Success")
BASE = dict(
    setupWnsNs=0.03,
    holdWnsNs=0.04,
    drcCount=0,
    lvsCount=0,
    postRouteLec="pass",
    staCorners=13,
    expectedCorners=13,
    missingCorners=0,
    antennaCount=0,
    setupTnsNs=0,
    setupNvp=0,
    powerMw=1.0,
    dieAreaUm2=200,
)
DEFAULT = {"minSetupWnsNs": 0, "minHoldWnsNs": 0, "maxDrcCount": 0}


def row(key, value, unit="count", **extra):
    return {"id": key, "value": value, "unit": unit, **extra}


def test_snapshot_reads_authoritative_totals_units_corner_and_scope():
    snapshot = {
        "metrics": [
            row("lvs_count", 8272),
            row("drc_count", 11089),
            row("lvs_routing_short_count", 8266),
            row("route_dr_total_violation_count", 33198),
            row("place_congestion_egr_overflow_total", 15565),
            row("sta_setup_wns", -1, "ns", corner="slow"),
            row("sta_setup_wns", 0, "ns", corner="fast"),
            row("sta_setup_wns", -100, "ps"),
            row("sta_hold_wns", float("nan"), "ns"),
            row("sta_hold_wns", -0.5, "ns", stale=True),
            row("effective_std_cell_utilization", 0.79, "ratio", scope="placement"),
            row("effective_std_cell_utilization", 0.82, "ratio", scope="cts"),
            row("effective_std_cell_utilization", 0.85, "ratio", scope="routing"),
            row("effective_std_cell_utilization", 0.91, "ratio", scope="final_route"),
            row("power_analysis_computed_total_uw", 1046.7, "uW"),
            row("power_total_uw", 900, "uW"),
            row("antenna_violation_count", -1),
        ],
        "qorSnapshotExtension": {"power": {"totalUw": 1234.5}},
        "hotspotPreview": {"hotspots": [{}] * 100},
        "checklist": {"items": [{"id": "artifact.post_route_lec.result", "state": "pass"}]},
    }
    metrics = measurements(snapshot, STEPS)
    assert metrics == dict(
        lvsCount=8272,
        drcCount=11089,
        routingShorts=8266,
        routeViolations=33198,
        egrOverflow=15565,
        setupWnsNs=-1,
        setupCorner="slow",
        placementUtilization=0.79,
        ctsUtilization=0.82,
        routingUtilization=0.85,
        powerMw=pytest.approx(1.0467),
        postRouteLec="pass",
    )


@pytest.mark.parametrize(
    "scope,field",
    [
        ("placement", "placementUtilization"),
        ("cts", "ctsUtilization"),
        ("routing", "routingUtilization"),
        ("timing_optimization", "timingOptUtilization"),
    ],
)
def test_utilization_requires_current_evidence_for_its_own_stage(scope, field):
    metric = row("effective_std_cell_utilization", 0.8, "ratio", scope=scope)
    snapshot = {"metrics": [metric]}
    assert measurements(snapshot, {scope: "Success"}) == {field: 0.8}
    assert measurements(snapshot, {scope: "stale"}) == {}
    metric["unit"] = "%"
    assert measurements(snapshot, {scope: "Success"}) == {}


def test_stale_and_missing_steps_do_not_earn_credit(tmp_path):
    snapshot = {
        "flow": {
            "steps": [
                {"name": "sta", "state": "Success"},
                {"name": "drc", "state": "Invalid"},
                {"name": "power_analysis", "state": "Unstart"},
            ]
        },
        "metrics": [
            row("sta_hold_wns", 0.3, "ns"),
            row("drc_count", 0),
            row("power_analysis_computed_total_uw", 500, "uW"),
            row("synthesis_dynamic_uw", 100, "uW"),
            row("synthesis_leakage_uw", 250, "uW"),
        ],
        "qorSnapshotExtension": {"power": {"totalUw": 1}},
    }
    metrics, steps, _ = snapshot_evidence(
        tmp_path, snapshot, [{"step": "sta", "status": "success", "stale": True}]
    )
    assert steps["sta"] == "stale" and metrics == {}
    (tmp_path / "home").mkdir()
    write_json(tmp_path / "home/engineering-snapshot.json", {"workspaceId": "different"})
    with pytest.raises(ToolError):
        read_snapshot(tmp_path, "base")


def test_partial_targets_keep_closure_goals_and_choose_measurable_stage():
    manifest = {"specTargets": {"maxDieAreaUm2": 500, "comments": "private"}}
    goals, selected, required = resolve_goals(manifest, STEPS, {"targets": {"maxPowerMw": 2}})
    assert goals == {**DEFAULT, "maxPowerMw": 2, "maxDieAreaUm2": 500}
    assert selected[-1] == "power_analysis" and "postRouteLec" in required
    assert resolve_goals({}, STEPS, {"objective": "power"})[1][-1] == "power_analysis"
    assert resolve_goals({}, STEPS, {"targets": {"maxIrDropMv": 55}})[1][-1] == "emir"
    with pytest.raises(ToolError, match="cannot measure"):
        resolve_goals({}, STEPS, {"to": "sta", "objective": "power"})
    with pytest.raises(ToolError, match="requires"):
        resolve_goals({}, STEPS, {"to": "routing", "targets": {"maxDrcCount": 0}})


def test_warnings_and_missing_signoff_are_distinct():
    goals, _, required = resolve_goals({}, STEPS, {})
    advisory = goal_check({**BASE, "transitionViolations": 22}, goals, required)
    assert advisory["satisfied"] and advisory["advisories"] == {"transitionViolations": 22}
    for key in (
        "lvsCount",
        "postRouteLec",
        "antennaCount",
        "staCorners",
        "expectedCorners",
        "missingCorners",
    ):
        check = goal_check({k: v for k, v in BASE.items() if k != key}, goals, required)
        assert not check["satisfied"]
        assert None in check["physicalChecks"].values()
    for change in (
        {"setupTnsNs": -0.01},
        {"setupNvp": 1},
        {"lvsCount": 1},
        {"postRouteLec": "failed"},
        {"expectedCorners": 14},
        {"unparseableCorners": 1},
        {"blockedQualityGates": ["quality.unknown"]},
    ):
        assert not goal_check({**BASE, **change}, goals, required)["satisfied"]


def test_placeholder_ir_and_electrical_warnings_survive_goal_attainment(tmp_path):
    snapshot = {
        "metrics": [row("ir_drop_mv", 0.05, "mV"), row("sta_max_transition_violation_count", 2)],
        "flow": {"steps": [{"name": s, "state": "Success"} for s in STEPS]},
        "checklist": {
            "items": [
                {
                    "id": "quality.emir.technology",
                    "step": "emir",
                    "state": "warning",
                    "summary": "EMIR uses the packaged placeholder technology file.",
                }
            ]
        },
    }
    early, _, _ = snapshot_evidence(tmp_path, snapshot, through="sta")
    assert early == {"transitionViolations": 2}
    final, _, _ = snapshot_evidence(tmp_path, snapshot)
    check = goal_check(final, {"maxIrDropMv": 1})
    assert check["satisfied"] and check["advisories"] == {
        "transitionViolations": 2,
        "irModel": "synthetic",
    }
    assert "irSource" not in final


def test_ir_report_uses_bounds_and_ignores_uncommitted_or_unknown_paths(tmp_path):
    report = tmp_path / "20_emir/report/ir.rpt"
    report.parent.mkdir(parents=True)
    flow = {"steps": [{"name": "emir", "state": "Success", "directory": "20_emir"}]}
    spec = {"parameters": {"emir.technology_file_path": "config/ics55_synthetic.tech"}}
    data = {"flow": flow, "workspaceSpec": spec}
    for text in ("#only", "NaN 1.0", "bad data", "0.1", "1 0 " + "z" * 5000):
        report.write_text(text)
        assert "irDropMv" not in measurements(data, STEPS, root=tmp_path)
    report.write_text("# data\nDesign : core\n  0.00005 0.0 VSS (1, 2)\n")
    assert measurements(data, STEPS, root=tmp_path) == {
        "irModel": "synthetic",
        "irSource": "ir.rpt",
        "irDropMv": 0.05,
        "vssBounceMv": 0.05,
    }
    assert not measurements(data, {"emir": "stale"}, root=tmp_path)
    assert not measurements({}, {"emir": "Success"}, root=tmp_path)


def rank_state(baseline, candidates, objective="timing"):
    targets, _, required = resolve_goals({}, STEPS, {"objective": objective})
    state = dict(
        rounds=[{"candidates": candidates}],
        targets=targets,
        objective=objective,
        _required=required,
        baselineMetrics=baseline,
        bestMetrics=baseline,
        effectiveParams={},
        bestCandidateWorkspaceId=None,
        bestGoalSatisfied=False,
        improvedOverBaseline=False,
    )
    rank_finished(state)
    return state


def trial(index, metrics, status="succeeded"):
    return {
        "workspaceId": str(index),
        "metrics": metrics,
        "params": {"cts.max_fanout": 16},
        "status": status,
    }


def test_baseline_wins_ties_regressions_and_failed_trials():
    trials = [
        trial(1, BASE),
        trial(2, {**BASE, "setupWnsNs": 0.01}),
        trial(3, {**BASE, "setupWnsNs": 1, "holdWnsNs": -0.1}),
        trial(4, {**BASE, "setupWnsNs": 1, "lvsCount": 2}),
        trial(5, {**BASE, "setupWnsNs": 1, "postRouteLec": "failed"}),
        trial(6, {**BASE, "setupWnsNs": 1, "missingCorners": 1}),
        trial(7, {**BASE, "setupWnsNs": 1}, "failed"),
        trial(8, {"setupWnsNs": 0.3}),
    ]
    s = rank_state(BASE, trials)
    assert not s["bestGoalSatisfied"] and not s["bestCandidateWorkspaceId"]
    assert s["bestMetrics"] == BASE and s["candidatesEvaluated"] == len(trials)
    assert trials[0]["comparison"] == "no_improvement"
    assert trials[2]["comparison"] == "regressed_gate"
    assert trials[-1]["comparison"] == "incomplete_evidence"
    s = rank_state(BASE, [*trials, trial(9, {**BASE, "setupWnsNs": 1})])
    assert s["bestGoalSatisfied"] and s["bestCandidateWorkspaceId"] == "9"
    assert s["improvedOverBaseline"]


def test_progress_without_closure_and_objective_specific_comparisons():
    s = rank_state(
        {**BASE, "drcCount": 500, "lvsCount": 200},
        [trial(1, {**BASE, "drcCount": 2, "lvsCount": 1})],
    )
    assert s["improvedOverBaseline"] and not s["bestGoalSatisfied"]
    area = trial(1, {**BASE, "dieAreaUm2": 150, "powerMw": 1.01})
    power = trial(2, {**BASE, "dieAreaUm2": 201, "powerMw": 0.75})
    assert rank_state(BASE, [area, power], "area")["bestCandidateWorkspaceId"] == "1"
    assert rank_state(BASE, [area, power], "power")["bestCandidateWorkspaceId"] == "2"


def test_early_range_does_not_compare_later_baseline_gates(tmp_path):
    snapshot = {
        "flow": {"steps": [{"name": name, "state": "Success"} for name in STEPS]},
        "metrics": [
            row("die_area", 125, "um^2"),
            row("drc_count", 2),
            row("lvs_count", 3),
            row("sta_setup_wns", -0.4, "ns"),
            row("power_analysis_computed_total_uw", 500, "uW"),
        ],
        "checklist": {
            "items": [
                {
                    "id": "quality.sta.setup_closed",
                    "step": "sta",
                    "category": "quality_gate",
                    "blocked": True,
                }
            ]
        },
    }
    metrics, _, _ = snapshot_evidence(tmp_path, snapshot, through="pre_floorplan")
    assert metrics == {"dieAreaUm2": 125}
    metrics, _, _ = snapshot_evidence(tmp_path, snapshot, through="sta")
    assert metrics["setupWnsNs"] == -0.4 and "powerMw" not in metrics


def test_first_complete_measurement_never_claims_improvement_over_missing_values():
    measured = trial(1, BASE)
    state = rank_state({}, [measured])
    assert state["bestGoalSatisfied"] and not state["improvedOverBaseline"]
    assert measured["comparison"] == "first_measurement"


def test_progress_counts_only_the_requested_steps_and_keeps_pending_visible():
    from ecos_agent.sessions.standalone.evidence import progress

    steps = {
        "synthesis": "Success",
        "pre_floorplan": "Success",
        "placement": "Warning",
        "routing": "Unstart",
        "sta": "Unstart",
        "harden": "Unstart",
    }
    assert progress(steps, "pre_floorplan", "sta") == dict(
        completedSteps=2, totalSteps=4, lastCompletedStep="placement", firstPendingStep="routing"
    )
    assert progress(steps, "missing", "sta") == {}


def test_signoff_evidence_uses_worst_corner_and_report_units(tmp_path):
    from ecos_agent.runtime.project import LocalProject
    from ecos_agent.sessions.standalone.evidence import evidence

    write_json(
        tmp_path / "project.json", {"workspaces": [{"workspace_id": "w", "workspace_path": "w"}]}
    )
    report_dir = tmp_path / "w/20_emir_ecc/report"
    report_dir.mkdir(parents=True)
    (report_dir / "ir.rpt").write_text("#voltage #ideal_volt\n0.875 1.0 VDD ( 0, 1 ) M1\n")
    home = tmp_path / "w/home"
    home.mkdir()
    write_json(
        home / "engineering-snapshot.json",
        {
            "metrics": [
                {"id": "sta_setup_wns", "value": 1, "unit": "ns"},
                {"id": "sta_setup_wns", "value": -0.5, "unit": "ns"},
            ],
            "qorSnapshotExtension": {"power": {"totalUw": 1250}},
            "flow": {"steps": [{"name": "emir", "state": "Success", "directory": "20_emir_ecc"}]},
        },
    )
    metrics, _, _ = evidence(LocalProject(tmp_path, None), "w")
    assert metrics == {
        "setupWnsNs": -0.5,
        "powerMw": 1.25,
        "irDropMv": 125,
        "vddDropMv": 125,
        "vddDropRatio": 0.125,
        "worstVoltageDeviationRatio": 0.125,
        "irSource": "ir.rpt",
    }
    assert goal_check(metrics, {"maxDieAreaUm2": 42, "minSetupWnsNs": 0}) == {
        "satisfied": False,
        "checks": {"maxDieAreaUm2": None, "minSetupWnsNs": False},
    }
