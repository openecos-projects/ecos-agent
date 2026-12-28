"""Large tool output must still tell a host which workspace and gates to inspect."""

import json

import pytest

from ecos_agent.adapters.ecc_backend import summaries
from ecos_agent.adapters.ecc_backend.brief import bounded
from ecos_agent.contracts.catalog import CANONICAL_TOOLS
from ecos_agent.core.models import PolicyTier
from ecos_agent.protocol.registry import Registry
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.wire_envelope import rpc_result, wire_request_id
from ecos_agent.sessions.standalone.summary import tune_summary


def invoke(name, raw, reducer, *, limit=16384, policy=PolicyTier.READ_ONLY, **args):
    spec = next(s for s in CANONICAL_TOOLS if s.name == "ecc_" + name)
    budget = OutputBudgeter(limit)
    handler = bounded(lambda _: raw, budget, reducer)
    registry = Registry([(spec, handler)], [], [], policy, budget)
    response = registry.call(spec.name, args or {"workspaceId": "base"})
    assert not response["isError"]
    size = len(json_text(rpc_result(wire_request_id.get(), response)).encode())
    assert size + len(f"Content-Length: {size}\r\n\r\n") <= limit
    payload = response["content"][0]["text"]
    assert len(payload.encode()) <= 5000
    return json.loads(payload)


@pytest.mark.parametrize("limit", [1024, 16384])
def test_diagnosis_preserves_circuit_breaker_and_facts_before_log_text(monkeypatch, limit):
    monkeypatch.setenv("TEST_SECRET", "gated-secret-value")
    core = dict(setupWnsNs=-0.6, holdWnsNs=0.05, drcCount=5, lvsCount=8272)
    diagnosis = {
        "status": "blocked",
        "circuitBreaker": {"halted": True, "reason": "tool_crash", "automatic_allowed": False},
        "root_cause": {
            "code": "checklist.prerequisite_blocked",
            "summary": "token=gated-secret-value",
        },
        "metrics": {**core, "setupCorner": "slow/RCworst"},
        "metricsSource": "home/engineering-snapshot.json",
        "preflight": {"status": "ready", "checks": [{"text": "測試\n\t" + "z" * 20000}]},
        "diagnostics": [{"code": "sta.timing_violation", "summary": "gated-secret-value"}] * 50,
        "staAttribution": [{"pathId": "path-a", "bottleneckCategory": "logic_dominated"}] * 5,
        "qorTriage": {"preRouteEarlyWarning": {"triggered": True, "severity": "PRUNE"}},
    }
    result = invoke(
        "diagnose",
        diagnosis,
        summaries.diagnosis,
        limit=limit,
        workspaceId="base",
        maxCriticalPaths=1,
        maxFindings=2,
    )
    assert result["truncated"] and result["circuitBreaker"]["halted"]
    assert result["metrics"].items() >= core.items()
    assert "gated-secret-value" not in json_text(result)
    if limit > 1024:
        assert result["diagnosticsTotal"] == 50 and len(result["diagnostics"]) == 2
        assert len(result["staAttribution"]) == 1
        assert result["qorTriage"]["preRouteEarlyWarning"]["advisoryOnly"] is True
    assert len(diagnosis["diagnostics"]) == 50


def test_step_and_status_keep_final_blockers_and_units_even_when_last():
    rows = (
        [{"step": "sta", "status": "success", "report": "step", "view": "detail"}]
        + [{"section": "feature", "kind": "fact", "key": "noise", "value": "z" * 500}] * 150
        + [
            {
                "section": "analysis",
                "kind": "metric",
                "metric": "sta_setup_wns",
                "unit": "ns",
                "value": -4.3,
                "source": "slow/qor_summary.json",
            },
            {"section": "checklist", "blocked": True, "id": "quality.sta.setup_closed"},
        ]
    )
    result = invoke("read_report", rows, summaries.report, stepId="sta", workspaceId="base")
    assert result["metrics"] == [
        {"metric": "sta_setup_wns", "unit": "ns", "value": -4.3, "source": "slow/qor_summary.json"}
    ]
    assert result["blockedItems"] == ["quality.sta.setup_closed"]
    status = (
        [{"workspace_id": "base", "status": "partial"}]
        + [{"step": str(i), "status": "success", "log_cmd": "x" * 500} for i in range(20)]
        + [
            {
                "step": "sta",
                "status": "success",
                "checklist_status": "blocked",
                "checklist_blocked": True,
            }
        ]
    )
    result = invoke("workspace_status", status, summaries.status, limit=1024)
    assert result["blockedSteps"] == ["sta"] and result["steps"][0]["step"] == "sta"
    assert result["stepCount"] == 21


def test_small_results_keep_shape_and_large_catalog_keeps_current_values():
    rows = [{"param": "unrelated", "description": "g" * 100}]
    assert invoke("param_list", rows, summaries.parameters) == rows
    big = rows * 90 + [
        {"param": "place.target_density", "current_value": 0.5, "value": 0.4, "range": [0.1, 1.0]}
    ]
    result = invoke("param_list", big, summaries.parameters)
    assert result["parameters"][0] == big[-1]
    assert result["total"] == 91 and result["truncated"]


def test_native_support_and_first_affected_survive_a_truncated_catalog():
    support = dict(schemaVersion=1, catalogued=True, native="unsupported", recommendable=False)
    rows = [{"param": "other", "description": "x" * 200}] * 40
    flag = dict(param="route.RT.-enable_timing", firstAffected="routing", support=support)
    result = invoke("param_list", [*rows, flag], summaries.parameters)
    assert result["truncated"] and result["parameters"][0] == flag


def test_signoff_inspection_prioritizes_risks_over_report_paths():
    rows = [
        {"signoff": "inspect", "status": "attention", "report": "x" * 8000},
        {"group": "initial", "status": "ready", "expected": 4, "available": 4},
        {"risk": "warning", "title": "Model", "reason": "Placeholder technology file"},
    ]
    result = invoke(
        "read_report", rows, summaries.report, workspaceId="base", report="signoff", limit=1024
    )
    assert result["status"] == "attention" and result["riskCount"] == 1
    assert result["risks"] == rows[-1:] and result["groups"] == [rows[1]]


@pytest.mark.parametrize("limit", [1024, 16384])
def test_long_mutation_outputs_retain_ids_to_avoid_repeated_forks(limit):
    kwargs = {"policy": PolicyTier.CANDIDATE, "limit": limit}
    huge = "token=masked-value " + "x" * 12000
    candidate = {
        "candidateId": "cand_v1",
        "workspace": [{"workspace_id": "cand_v1", "meta": huge}],
        "parameters": [{"workspace_revision": 8, "param": "cts.skew_bound"}],
    }
    result = invoke("candidate_create", candidate, summaries.creation, **kwargs)
    assert result["candidateId"] == "cand_v1" and result["parameters"][0]["workspace_revision"] == 8
    output = {"workspaceId": "cand_v1", "output": huge}
    result = invoke("candidate_run", output, summaries.run_result, **kwargs, candidateId="cand_v1")
    assert result["workspaceId"] == "cand_v1" and "masked-value" not in json_text(result)
    raw = {
        "sourceWorkspaceId": "base",
        "created": [
            {**candidate, "run": {**output, "status": "succeeded"}},
            {
                "candidateId": "cand_v2",
                "run": {"status": "failed", "failure": {"code": "workspace_reuse_failed"}},
            },
        ],
    }
    result = invoke(
        "sweep_create",
        raw,
        summaries.creation,
        **kwargs,
        workspaceId="base",
        prefix="cand_v",
        variants=[{"sets": [f"cts.max_fanout={n}"]} for n in (16, 24)],
    )
    assert [c["candidateId"] for c in result["created"]] == ["cand_v1", "cand_v2"]
    assert result["created"][1]["run"]["failure"]["code"] == "workspace_reuse_failed"


def test_session_compaction_keeps_current_candidates_and_comparison():
    state = {
        "sessionId": "abcde1234567",
        "status": "awaiting_approval",
        "workspaceId": "base",
        "bestCandidateWorkspaceId": None,
        "baselineGoalSatisfied": True,
        "bestGoalSatisfied": False,
        "adoptRequiresConfirmation": True,
        "lastFailure": {"code": "workspace_reuse_failed"},
        "bestComparison": "baseline",
        "lastTimingTradeoff": {"workspaceId": "cand_1", "regressed": ["holdNvp"]},
        "rounds": [
            {
                "round": i,
                "candidates": [
                    {
                        "workspaceId": f"cand_{i}",
                        "params": {"cts.max_fanout": 16},
                        "metrics": {"preview": "z" * 3000},
                    }
                ],
            }
            for i in range(1, 5)
        ],
    }
    result = invoke(
        "tune_session", state, tune_summary, action="status", sessionId=state["sessionId"]
    )
    assert result["sessionId"] == state["sessionId"] and result["adoptRequiresConfirmation"]
    assert result["bestCandidateWorkspaceId"] is None and not result["bestGoalSatisfied"]
    assert result["lastFailure"]["code"] == "workspace_reuse_failed"
    assert result["bestComparison"] == "baseline"
    assert result["lastTimingTradeoff"] == state["lastTimingTradeoff"]
    assert result["rounds"] == [
        {"round": 4, "candidates": [{"workspaceId": "cand_4", "params": {"cts.max_fanout": 16}}]}
    ]


@pytest.mark.parametrize("limit", [1024, 16384])
def test_search_only_progress_cannot_look_like_a_win_in_a_small_receipt(limit):
    state = {
        "sessionId": "abcde1234567",
        "status": "running",
        "workspaceId": "base",
        "bestCandidateWorkspaceId": "cand_l2_abcde1234567_r1_1",
        "bestComparison": "physical_progress_only",
        "bestGoalSatisfied": False,
        "improvedOverBaseline": False,
        "adoptRequiresConfirmation": True,
        "lastTimingTradeoff": {
            "comparison": "physical_progress_only",
            "regressed": ["setupWnsNs", "setupTnsNs", "setupNvp"],
            "reference": {"setupWnsNs": -1.194, "drcCount": 6996, "lvsCount": 5084},
            "candidate": {"setupWnsNs": -16.596, "drcCount": 692, "lvsCount": 527},
        },
        "rounds": [{"round": 2, "candidates": [{"metrics": {"text": "x" * 18000}}]}],
    }
    result = invoke(
        "tune_session",
        state,
        tune_summary,
        limit=limit,
        action="status",
        sessionId=state["sessionId"],
    )
    assert result["bestComparison"] == "physical_progress_only"
    assert not result["improvedOverBaseline"] and not result["bestGoalSatisfied"]
    if limit == 16384:
        assert result["lastTimingTradeoff"] == state["lastTimingTradeoff"]


def test_comparison_keeps_placeopt_and_historical_utilization_scopes():
    from ecos_agent.adapters.ecc_backend.comparisons import comparison

    scopes = ["pre_floorplan", "placement", "cts", "routing", "timing_optimization"]
    metrics = [
        dict(id=metric, scope=step, baseline=0.75, current=0.8, delta=0.05)
        for metric in ("die_area", "effective_std_cell_utilization")
        for step in [*scopes, "sta"]
    ]
    raw = dict(record="run_comparison", metrics=metrics, steps=[{"details": "x" * 20000}])
    result = invoke(
        "compare_workspaces", raw, comparison, workspaceId="base", otherWorkspaceId="cand_one"
    )
    assert result["metrics"] == [
        row
        for row in metrics
        if row["scope"] == "pre_floorplan"
        or (row["id"] == "effective_std_cell_utilization" and row["scope"] in scopes)
    ]


def test_comparison_preserves_incompatibility_and_missing_measurements():
    from ecos_agent.adapters.ecc_backend.comparisons import comparison

    raw = [
        {
            "record": "run_comparison",
            "status": "success",
            "compatibility": {
                "comparable": False,
                "reasons": ["different_workspace", "current_has_invalidated_steps"],
            },
            "baseline": {"workspace_id": "base", "workspace_revision": 22},
            "current": {"workspace_id": "cand_one", "workspace_revision": 19},
            "steps": [{"name": "sta", "details": "z" * 20000}],
            "metrics": [
                {
                    "id": "sta_hold_wns",
                    "corner": "fast",
                    "scope": "all_configured_corners",
                    "baseline_unit": "ns",
                    "current_unit": "ns",
                    "baseline": -0.002,
                    "current": None,
                    "delta": None,
                }
            ],
            "summary": {"overall": "unknown"},
            "warnings": ["Check inputs."],
        }
    ]
    result = invoke(
        "compare_workspaces", raw, comparison, workspaceId="base", otherWorkspaceId="cand_one"
    )
    assert result["compatibility"] == raw[0]["compatibility"]
    assert (
        result["summary"]["overall"] == "unknown"
        and result["current"]["workspace_id"] == "cand_one"
    )
    assert result["metrics"] == raw[0]["metrics"]


def test_small_cli_run_error_returns_only_recognized_failure_fields(tmp_path):
    import sys

    from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
    from ecos_agent.core.errors import StructuredToolError

    command = EccSubprocessRunner(
        [
            sys.executable,
            "-c",
            """import sys
print('token=private-on-stderr',file=sys.stderr)
print('failed_step=routing failure_kind=tool_error reason="Failure token=redact-this /private/project/design.def"')
raise SystemExit(4)""",
        ],
        tmp_path,
    )
    with pytest.raises(StructuredToolError) as caught:
        command.run("run", "--plain", plain=True)
    detail = caught.value.payload
    assert detail["failedStep"] == "routing" and detail["exitCode"] == 4
    assert not any(
        text in str(detail) for text in ("private-on-stderr", "/private/", "redact-this")
    )
