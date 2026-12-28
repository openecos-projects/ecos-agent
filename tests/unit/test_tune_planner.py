import pytest
from ecc_fixture import PLACEOPT_STEPS

from ecos_agent.adapters.ecc_backend.knobs import (
    DENSITY,
    MARGIN,
    MODE,
    PADDING,
    UTIL,
    assignments,
    catalog_for_session,
    owning_step,
)
from ecos_agent.core.errors import ToolError
from ecos_agent.sessions.standalone.planner import plan_space, proposals
from ecos_agent.sessions.standalone.ranking import rank_finished


def test_plan_space_filters_real_catalog_records():
    catalog = [
        {
            "param": "place.target_density",
            "step_scoped": True,
            "applies_to": "placement",
            "type": "float",
            "range": [0.55, 0.6],
        },
        {"param": "cts.skew_bound", "type": "str", "value": "0.08", "range": None},
    ]
    steps = dict.fromkeys(["synthesis", "placement", "cts", "sta"])
    assert plan_space(catalog, steps, {}, {}) == [
        {"cts.skew_bound": 0.06},
        {"placement:place.target_density": 0.6},
        {"cts.skew_bound": 0.05},
        {"placement:place.target_density": 0.55},
        {"cts.skew_bound": 0.04},
        {"cts.skew_bound": 0.07},
        {"cts.skew_bound": 0.1},
    ]


@pytest.mark.parametrize(
    "scope",
    [
        {"applies": "floorplan, placement"},
        {"steps": ["floorplan", "placement"]},
        {"steps": ("floorplan", "placement")},
    ],
)
def test_plan_space_accepts_scope_metadata_variants(scope):
    row = {
        "param": "place.target_density",
        "step_scoped": True,
        "range": [],
        "current_value": "0.550",
        **scope,
    }
    steps = dict.fromkeys(["synthesis", "placement", "sta"])
    assert plan_space([row], steps, {}, {}) == [
        {"placement:place.target_density": value} for value in (0.65, 0.6, 0.7, 0.52, 0.75)
    ]


def test_plan_space_supports_high_leverage_ics55_knobs():
    catalog = [
        {
            "param": "synthesis.strategy",
            "choices": ["DELAY 4", "DELAY 6", "AREA 2"],
            "value": "DELAY 4",
        },
        {
            "param": "place.cell_padding_sites",
            "step_scoped": True,
            "applies_to": "placement",
            "range": [0, 4],
            "value": 0,
        },
        {
            "param": "place.routability_opt_flag",
            "step_scoped": True,
            "applies_to": "placement",
            "type": "int",
            "value": 0,
        },
        {
            "param": "place.timing_objective_lane",
            "step_scoped": True,
            "applies_to": "placement",
            "value": "timing_only",
        },
        {"param": "timing_opt.hold_margin", "range": [0.05, 0.2], "value": 0.1},
        {"param": "route.RT.-enable_timing", "choices": ["0", "1"], "value": "0"},
        {
            "param": "qor.profile",
            "choices": ["balanced", "timing_critical", "low_power"],
            "value": "balanced",
        },
    ]
    planned = plan_space(catalog, STEPS, {}, {})
    assert {"placement:place.cell_padding_sites": 1} in planned
    assert {"placement:place.routability_opt_flag": 1} in planned
    assert {"placement:place.timing_objective_lane": "timing_slew_cap"} in planned
    assert {"synthesis.strategy": "AREA 2"} in planned
    assert {"synthesis.strategy": "DELAY 6"} in planned
    assert {"timing_opt.hold_margin": 0.05} in planned
    assert {"timing_opt.hold_margin": 0.14} in planned
    assert all("route.RT.-enable_timing" not in change for change in planned)
    assert all("qor.profile" not in change for change in planned)
    assert {"synthesis.strategy": "DELAY 4"} not in planned
    assert {"synthesis.strategy": "AREA 6"} not in planned


STEPS = dict.fromkeys(PLACEOPT_STEPS)
PRESSURE = dict(egrOverflow=100, routeViolations=400, drcCount=115, lvsCount=40, routingShorts=39)
CATALOG = [
    {"param": MODE, "value": "die_util"},
    {"param": UTIL, "value": 0.5, "range": [0.01, 1]},
    {"param": PADDING, "value": 1},
    {"param": DENSITY, "value": "0.4"},
    {"param": "cts.max_fanout", "value": 32},
    {"param": "cts.skew_bound", "value": "0.080"},
    {"param": "timing_opt.hold_margin", "value": 0},
    {"param": "synthesis.strategy", "value": "DELAY 4"},
    {"param": "route.RT.-enable_timing", "value": "0"},
    {"param": "qor.profile", "value": "balanced"},
]


def state(metrics, **parameters):
    return dict(
        _catalog=catalog_for_session(CATALOG, parameters),
        _range=list(STEPS),
        bestMetrics=metrics,
        targets={},
        objective="balanced",
        plannerMode="deterministic",
        effectiveParams={},
        rounds=[],
        budget={"candidatesPerRound": 4},
    )


@pytest.mark.parametrize(
    "metrics",
    [
        {},
        {"setupWnsNs": -1.0},
        {"holdWnsNs": -0.002},
        {"drcCount": 1, "egrOverflow": 10000},
        {"egrOverflow": 1000},
        {**PRESSURE, "routingShorts": 0},
        {**PRESSURE, "egrOverflow": 0},
        {**PRESSURE, "drcCount": 1},
        {**PRESSURE, "lvsCount": 0},
        {**PRESSURE, "routeViolations": 0},
    ],
)
def test_core_area_is_not_a_generic_timing_or_early_warning_knob(metrics):
    diagnosis = {
        "metrics": metrics,
        "qorTriage": {"preRouteEarlyWarning": {"triggered": True, "recommendedAction": "PRUNE"}},
    }
    for objective in ("balanced", "timing", "power", "area"):
        choices = plan_space(CATALOG, STEPS, {"objective": objective}, diagnosis)
        assert not any(UTIL in change for change in choices)


def test_congestion_changes_by_one_step_only_after_feedback():
    s = state(PRESSURE)
    s["workspaceId"] = "base"
    trials = proposals(s)
    assert trials[0] == {UTIL: 0.45}
    assert s["decision"]["referenceWorkspaceId"] == "base"
    assert s["decision"]["currentValues"][UTIL] == 0.50
    assert not any(c.get(UTIL) == 0.4 for c in trials)
    s["rounds"].append({"candidates": [{"params": trials[0]}]})
    # Trying a value is not evidence that it helped.
    assert all(UTIL not in c for c in proposals(s))
    assert s["decision"]["coreUtilization"] == {
        "action": "preserve",
        "current": 0.50,
        "reason": "already_tried",
    }
    assert UTIL not in s["decision"]["currentValues"]
    s["effectiveParams"] = {UTIL: 0.45}
    s["bestCandidateWorkspaceId"] = "cand_1"
    s["bestMetrics"] = {**PRESSURE, "routingShorts": 10}
    assert proposals(s)[0] == {UTIL: 0.4}
    assert s["decision"]["referenceWorkspaceId"] == "cand_1"
    assert s["decision"]["currentValues"][UTIL] == 0.45
    s["bestMetrics"] = {"setupWnsNs": -0.4}
    assert all(c[UTIL] == 0.45 for c in proposals(s))
    assert UTIL not in s["decision"]["currentValues"]
    s["bestMetrics"] = PRESSURE
    s["effectiveParams"] = {UTIL: 0.4}
    assert all(c[UTIL] == 0.4 for c in proposals(s))
    assert s["decision"]["coreUtilization"]["reason"] == "automatic_floor"


def test_managed_choice_only_documents_what_will_be_tried(monkeypatch):
    s = state(PRESSURE)
    monkeypatch.setattr(
        "ecos_agent.sessions.standalone.planner.select", lambda _s, opts, _limit: [opts[1]]
    )
    assert proposals(s) == [{PADDING: 2}]
    assert s["decision"]["currentValues"] == {PADDING: 1}
    assert s["decision"]["coreUtilization"]["reason"] == "not_selected"


@pytest.mark.parametrize(
    "ratio,expected",
    [(0.70, 0.65), (0.50, 0.45), (0.46, 0.41), (0.42, 0.40), (0.40, None), (0.30, None)],
)
def test_one_step_and_automatic_floor(ratio, expected):
    values = proposals(state(PRESSURE, **{UTIL: ratio}))
    assert [c[UTIL] for c in values if UTIL in c] == ([] if expected is None else [expected])


def test_fresh_default_preserves_ecc_and_user_values():
    s = state({})

    def choose(meta):
        s["_catalog"] = catalog_for_session(
            [CATALOG[0], {"param": UTIL, **meta}], {}, fresh_floorplan=True
        )
        return proposals(s)

    assert choose({}) == [{UTIL: 0.45}]
    assert choose({"default": 0.4}) == []
    assert choose({"current_value": "0.5"}) == []
    assert choose({"value": 0.31}) == []
    s["targets"] = {"maxDieAreaUm2": 100}
    assert choose({}) == []


@pytest.mark.parametrize("limit", [95, 109])
def test_area_bounds_fixed_shape_and_catalog_restrictions(limit):
    s = state({**PRESSURE, "dieAreaUm2": 100, "coreAreaUm2": 90})
    s["targets"] = {"maxDieAreaUm2": limit}
    assert all(UTIL not in c for c in proposals(s))
    assert s["decision"]["coreUtilization"]["reason"] == "area_budget"
    for params in ({MODE: "die_size"}, {MODE: None}):
        assert all(UTIL not in c for c in proposals(state(PRESSURE, **params)))
    for meta in (
        {"locked": True},
        {"range": [0.49, 1]},
        {"supported": False},
        {"status": "inactive"},
    ):
        s = state(PRESSURE)
        next(r for r in s["_catalog"] if r["param"] == UTIL).update(meta)
        assert all(UTIL not in c for c in proposals(s))


def test_scoped_effective_value_beats_generic_and_no_op_is_normalized():
    generic = {
        "param": "place.cell_padding_sites",
        "value": 0,
        "step_scoped": True,
        "applies": "placement",
    }
    scoped = {"param": PADDING, "current_value": "1.0", "value": 0}
    for catalog in ([generic, scoped], [scoped, generic]):
        assert plan_space(catalog, STEPS, {}, {"metrics": {"drcCount": 1}}) == [{PADDING: 2}]
    choices = plan_space(CATALOG, STEPS, {}, {"metrics": {"holdWnsNs": -0.03}})
    assert choices[0] == {"timing_opt.hold_margin": 0.05}
    assert {"cts.skew_bound": 0.08} not in choices
    assert proposals(state({"setupWnsNs": -0.5}))[0] == {"synthesis.strategy": "DELAY 6"}
    assert plan_space(CATALOG, STEPS, {"objective": "area"}, {})[0] == {
        "synthesis.strategy": "AREA 2"
    }
    assert plan_space(CATALOG, STEPS, {"objective": "power"}, {})[0] == {"cts.max_fanout": 16}


def test_hold_margin_requires_an_active_owner_in_range():
    assert owning_step(MARGIN) == "routing"
    catalog = [{"param": MARGIN, "value": 0}]
    diagnosis = {"metrics": {"holdWnsNs": -0.1}}
    for stage in ("routing", "cts", "placement"):
        args = {"from": stage, "to": stage}
        assert plan_space(catalog, STEPS, args, diagnosis)[0] == {MARGIN: 0.05}
        with pytest.raises(ToolError, match="No supported physical"):
            plan_space(catalog, {**STEPS, stage: "Skipped"}, args, diagnosis)
    # Explicit active firstAffected outside the selected range must not silently shift downstream.
    assert owning_step(MARGIN, ["routing", "sta"], {"firstAffected": "cts"}) is None
    assert (
        owning_step(MARGIN, ["routing", "sta"], {"firstAffected": "timing_optimization"})
        == "routing"
    )


def test_range_filters_before_planning_and_assignment_whitelist():
    with pytest.raises(ToolError, match="No supported physical"):
        plan_space(CATALOG, STEPS, {"from": "routing"}, {"metrics": PRESSURE})
    for invalid in (
        {UTIL: 0.2},
        {UTIL: 0.1},
        {UTIL: float("nan")},
        {"route.RT.-enable_timing": "1"},
        {"qor.profile": "low_power"},
        {PADDING: True},
    ):
        with pytest.raises(ToolError):
            assignments(invalid)


def test_quality_failure_is_tunable_while_blocked_preflight_halts():
    from ecos_agent.sessions.standalone.planner import blocker

    assert not blocker({"status": "blocked", "preflight": {"status": "ready"}})
    failure = blocker(
        {
            "status": "failed",
            "preflight": {"status": "blocked", "earliest_blocked_step": "synthesis"},
        }
    )
    assert failure["lastFailure"]["failedStep"] == "synthesis"
    assert blocker({"circuitBreaker": {"halted": True}})["stopReason"] == "circuit_breaker"


def test_equivalence_corner_and_fixed_geometry_problems_do_not_trigger_an_unrelated_trial():
    for metrics, reason in (
        ({**PRESSURE, "postRouteLec": "failed"}, "equivalence_failed"),
        ({"expectedCorners": 13, "staCorners": 12, "missingCorners": 1}, "incomplete_coverage"),
    ):
        s = state(metrics)
        assert not proposals(s) and s["decision"]["focus"] == reason
    s = state({"dieAreaUm2": 500}, **{MODE: "die_size"})
    s["objective"] = "area"
    assert not proposals(s)
    s = state({"irDropMv": 70})
    s["targets"] = {"maxIrDropMv": 50}
    assert not proposals(s) and s["decision"]["focus"] == "ir_drop"


def test_skipped_stages_do_not_produce_dead_changes():
    steps = {**STEPS, "synthesis": "Skipped", "cts": "Skipped"}
    options = plan_space(CATALOG, steps, {"objective": "timing"}, {})
    assert all(
        "synthesis.strategy" not in change and "cts.skew_bound" not in change for change in options
    )


def test_feedback_stops_area_growth_when_routing_clears_and_retains_measured_deltas():
    baseline = {
        **PRESSURE,
        "setupWnsNs": -0.7,
        "holdWnsNs": 0.03,
        "dieAreaUm2": 100000,
        "staCorners": 13,
        "expectedCorners": 13,
        "missingCorners": 0,
        "postRouteLec": "pass",
    }
    s = state(baseline, **{UTIL: 0.70})
    s.update(
        workspaceId="source",
        bestCandidateWorkspaceId=None,
        baselineMetrics=baseline,
        budget={"candidatesPerRound": 1},
        targets={"minSetupWnsNs": 0, "minHoldWnsNs": 0, "maxDrcCount": 0},
        _required=["coverage", "lvsCount", "postRouteLec"],
    )

    def run(expected, **metrics):
        assert proposals(s) == [expected]
        candidate = {
            "workspaceId": f"cand_{len(s['rounds']) + 1}",
            "params": expected,
            "status": "succeeded",
            "metrics": {**s["bestMetrics"], **metrics},
        }
        s["rounds"].append({"candidates": [candidate]})
        rank_finished(s)

    run({UTIL: 0.65}, drcCount=90, lvsCount=30, routingShorts=28, dieAreaUm2=108000)
    assert s["improvedOverBaseline"] and not s["bestGoalSatisfied"]
    run({UTIL: 0.60}, drcCount=0, lvsCount=0, routingShorts=0, routeViolations=0, dieAreaUm2=116000)
    assert s["decision"]["referenceWorkspaceId"] == "cand_1"
    assert s["bestCandidateWorkspaceId"] == "cand_2" and not s["bestGoalSatisfied"]
    run({UTIL: 0.60, "synthesis.strategy": "DELAY 6"}, setupWnsNs=0.01)
    assert s["decision"]["focus"] == "setup"
    assert s["decision"]["coreUtilization"]["action"] == "preserve"
    assert s["bestCandidateWorkspaceId"] == "cand_3" and s["bestGoalSatisfied"]
