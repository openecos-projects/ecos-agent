"""Unclosed setup and hold paths must be checked together with worst slack."""

import pytest

from ecos_agent.sessions.standalone.planner import proposals
from ecos_agent.sessions.standalone.ranking import rank_finished

BASE = {
    "setupWnsNs": 0.258,
    "holdWnsNs": -0.042,
    "setupTnsNs": 0,
    "setupNvp": 0,
    "holdTnsNs": -0.5,
    "holdNvp": 150,
    "expectedCorners": 13,
    "staCorners": 13,
    "missingCorners": 0,
    "drcCount": 0,
    "lvsCount": 0,
}
CHANGE = {"timing_opt.hold_margin": 0.12}


def evaluate(*metrics, baseline=BASE, objective="balanced"):
    trials = [
        {"workspaceId": f"trial_{n}", "metrics": m, "params": CHANGE, "status": "succeeded"}
        for n, m in enumerate(metrics)
    ]
    state = {
        "workspaceId": "baseline",
        "baselineMetrics": baseline,
        "bestMetrics": baseline,
        "effectiveParams": {},
        "bestCandidateWorkspaceId": None,
        "improvedOverBaseline": False,
        "objective": objective,
        "targets": {"minSetupWnsNs": 0, "minHoldWnsNs": 0, "maxDrcCount": 0},
        "rounds": [{"candidates": [trial]} for trial in trials],
    }
    rank_finished(state)
    return state, trials


@pytest.mark.parametrize("objective", ["balanced", "timing", "power", "area"])
def test_fft_one_ps_worst_gain_cannot_hide_more_violations(objective):
    actual = dict(BASE, setupWnsNs=0.155, holdWnsNs=-0.041, holdTnsNs=-0.6, holdNvp=165)
    state, (row,) = evaluate(actual, objective=objective)
    assert row["comparison"] == "timing_tradeoff" and not row["goalSatisfied"]
    assert not state["improvedOverBaseline"] and state["bestCandidateWorkspaceId"] is None
    assert state["effectiveParams"] == {} and state["bestMetrics"] == BASE
    detail = state["lastTimingTradeoff"]
    assert detail["referenceWorkspaceId"] == "baseline" and detail["params"] == CHANGE
    assert detail["regressed"] == ["holdTnsNs", "holdNvp"]
    assert detail["reference"]["holdNvp"] == 150 and detail["candidate"]["holdNvp"] == 165
    row["removed"] = True
    rank_finished(state)
    assert state["lastTimingTradeoff"] == detail


@pytest.mark.parametrize("metric,value", [("holdTnsNs", -0.6), ("holdNvp", 151)])
def test_each_remaining_violation_measure_is_protected(metric, value):
    state, (row,) = evaluate(dict(BASE, holdWnsNs=-0.035, **{metric: value}))
    assert row["comparison"] == "timing_tradeoff"
    assert state["lastTimingTradeoff"]["regressed"] == [metric]


@pytest.mark.parametrize("metric,value", [("holdTnsNs", -0.1), ("holdNvp", 10)])
def test_lower_total_or_count_breaks_worst_slack_tie(metric, value):
    state, (row,) = evaluate({**BASE, metric: value})
    assert row["comparison"] == "improved"
    assert state["improvedOverBaseline"] and not state["bestGoalSatisfied"]


def test_queued_candidates_compete_with_incumbent_and_can_spend_positive_slack():
    better = dict(BASE, holdWnsNs=-0.030, holdNvp=90, holdTnsNs=-0.35)
    mixed = dict(BASE, holdWnsNs=-0.020, holdNvp=100, holdTnsNs=-0.25)
    state, (_, row) = evaluate(better, mixed)
    assert state["bestCandidateWorkspaceId"] == "trial_0"
    assert row["comparison"] == "timing_tradeoff"
    assert state["lastTimingTradeoff"]["referenceWorkspaceId"] == "trial_0"
    closed = dict(BASE, setupWnsNs=0.001, holdWnsNs=0.001, holdNvp=0, holdTnsNs=0)
    state, _ = evaluate(better, mixed, closed)
    assert state["bestCandidateWorkspaceId"] == "trial_2" and state["bestGoalSatisfied"]


def test_reduced_physical_errors_can_advance_even_with_unclosed_timing():
    source = dict(BASE, drcCount=6996, lvsCount=5084)
    candidate = dict(BASE, drcCount=900, lvsCount=810, holdNvp=241, holdTnsNs=-1)
    state, (row,) = evaluate(candidate, baseline=source)
    assert row["comparison"] == "physical_progress_only" and not state["bestGoalSatisfied"]
    assert not state["improvedOverBaseline"]
    assert state["bestCandidateWorkspaceId"] == row["workspaceId"]
    assert state["effectiveParams"] == CHANGE
    assert state["lastTimingTradeoff"]["regressed"] == ["holdTnsNs", "holdNvp"]


def test_missing_violation_totals_or_different_corner_count_cannot_win():
    missing = dict(BASE, holdWnsNs=0.1, holdTnsNs=0)
    del missing["holdNvp"]
    changed = dict(missing, holdNvp=0, staCorners=1, expectedCorners=1)
    state, (one, two) = evaluate(missing, changed)
    assert one["comparison"] == "incomplete_evidence"
    assert two["comparison"] == "incompatible_coverage"
    assert not state["bestCandidateWorkspaceId"]


def test_setup_tradeoffs_are_symmetric():
    baseline = dict(BASE, setupWnsNs=-0.5, setupNvp=15, setupTnsNs=-5)
    candidate = dict(baseline, setupWnsNs=-0.1, setupNvp=16, setupTnsNs=-4)
    state, _ = evaluate(candidate, baseline=baseline)
    assert state["lastTimingTradeoff"]["regressed"] == ["setupNvp"]


def test_fewer_physical_errors_cannot_reopen_a_repaired_gate():
    source = dict(BASE, drcCount=80, lvsCount=65)
    first = dict(BASE, drcCount=20, lvsCount=0)
    second = dict(BASE, drcCount=2, lvsCount=1)
    state, (_, row) = evaluate(first, second, baseline=source)
    assert row["comparison"] == "regressed_gate"
    assert state["bestCandidateWorkspaceId"] == "trial_0"


def test_reject_new_ecc_blockers_and_retain_existing_blockers_in_partial_progress():
    source = dict(BASE, blockedQualityGates=["quality.sta.hold_closed"])
    first = dict(source, holdWnsNs=-0.030)
    second = dict(source, holdWnsNs=-0.020, blockedQualityGates=["quality.new"])
    state, (_, row) = evaluate(first, second, baseline=source)
    assert row["comparison"] == "regressed_gate"
    assert state["bestCandidateWorkspaceId"] == "trial_0"
    assert not state["bestGoalSatisfied"]


def test_retract_stale_winner_when_measurement_no_longer_qualifies():
    closed = dict(BASE, holdWnsNs=0.005, holdTnsNs=0, holdNvp=0)
    state, (row,) = evaluate(closed)
    assert state["bestGoalSatisfied"]
    row["status"] = "failed"
    rank_finished(state)
    assert state["bestCandidateWorkspaceId"] is None and state["bestMetrics"] == BASE
    assert state["goalCheckSource"] == "baseline" and not state["goalCheck"]["satisfied"]
    assert state["effectiveParams"] == {} and not state["improvedOverBaseline"]
    assert state["bestComparison"] == "baseline"


def test_routing_progress_is_distinct_from_overall_improvement_until_setup_recovers():
    baseline = dict(
        BASE,
        holdWnsNs=0.092,
        holdTnsNs=0,
        holdNvp=0,
        setupWnsNs=-1.194,
        setupTnsNs=-16,
        setupNvp=81,
        drcCount=6996,
        lvsCount=5084,
    )
    first = dict(
        baseline,
        holdWnsNs=0.078,
        setupWnsNs=-16.596,
        setupTnsNs=-2792.7,
        setupNvp=1359,
        drcCount=692,
        lvsCount=527,
    )
    second = dict(first, setupWnsNs=-2, setupTnsNs=-20, setupNvp=98, drcCount=9, lvsCount=6)
    state, (one, two) = evaluate(first, second, baseline=baseline)
    assert (
        one["comparison"]
        == two["comparison"]
        == state["bestComparison"]
        == "physical_progress_only"
    )
    assert not state["improvedOverBaseline"] and not state["bestGoalSatisfied"]
    assert state["bestMetrics"] == second
    assert state["lastTimingTradeoff"]["referenceWorkspaceId"] == "baseline"
    assert state["lastTimingTradeoff"]["reference"]["drcCount"] == 6996
    assert state["lastTimingTradeoff"]["candidate"]["lvsCount"] == 6
    assert state["lastTimingTradeoff"]["regressed"] == ["setupWnsNs", "setupTnsNs", "setupNvp"]
    one["removed"] = True
    rank_finished(state)
    assert state["bestComparison"] == "physical_progress_only"
    recovered = dict(second, setupWnsNs=-0.1, setupTnsNs=-1, setupNvp=6)
    state, _ = evaluate(first, second, recovered, baseline=baseline)
    assert state["bestComparison"] == "improved" and state["improvedOverBaseline"]
    assert not state["bestGoalSatisfied"] and state["bestMetrics"] == recovered
    assert state["lastTimingTradeoff"]["workspaceId"] == "trial_1"


def test_latest_rejected_trial_is_explained_after_cleanup_and_repeated_polling():
    baseline = dict(BASE, drcCount=100)
    first = dict(baseline, drcCount=10, holdWnsNs=-0.06, holdNvp=186)
    mixed = dict(first, holdWnsNs=-0.025, holdNvp=190)
    state, (one, two) = evaluate(first, mixed, baseline=baseline)
    assert one["comparison"] == "physical_progress_only"
    assert two["comparison"] == "timing_tradeoff"
    two["removed"] = True
    rank_finished(state)
    assert state["lastTimingTradeoff"]["workspaceId"] == "trial_1"
    assert state["lastTimingTradeoff"]["referenceWorkspaceId"] == "trial_0"
    assert state["bestComparison"] == "physical_progress_only"


def test_persistent_congestion_can_advance_from_a_search_point_without_claiming_a_win():
    util = "floorplan.core_util"
    baseline = dict(
        BASE,
        setupWnsNs=-1.194,
        setupTnsNs=-16,
        setupNvp=81,
        drcCount=6996,
        lvsCount=5084,
        holdWnsNs=0.092,
        holdTnsNs=0,
        holdNvp=0,
        egrOverflow=16485,
        routeViolations=20955,
        routingShorts=5078,
    )
    reduced = dict(
        baseline,
        setupWnsNs=-16.596,
        setupTnsNs=-2792.7,
        setupNvp=1359,
        drcCount=692,
        lvsCount=527,
        holdWnsNs=0.078,
        egrOverflow=14040,
        routeViolations=2075,
        routingShorts=526,
    )
    state, (candidate,) = evaluate(reduced, baseline=baseline)
    candidate["params"] = {util: 0.65}
    state.update(
        _catalog=[
            {"param": util, "value": 0.70},
            {"param": "floorplan.die_builder.mode", "value": "die_util"},
        ],
        _range=["pre_floorplan"],
        plannerMode="deterministic",
        budget={"candidatesPerRound": 1},
    )
    rank_finished(state)
    assert state["bestComparison"] == "physical_progress_only"
    assert not state["improvedOverBaseline"] and not state["bestGoalSatisfied"]
    assert proposals(state) == [{util: 0.60}]
    assert state["decision"]["referenceWorkspaceId"] == candidate["workspaceId"]
    candidate["metrics"] = {**reduced, "routingShorts": 0}
    rank_finished(state)
    assert proposals(state) == []
    assert state["decision"]["coreUtilization"]["action"] == "preserve"
