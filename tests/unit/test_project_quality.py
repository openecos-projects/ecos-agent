"""Contract examples for ECC's optional parameter support and tuning reports."""

import json
import sys
import time
from unittest.mock import Mock

import pytest
from ecc_fixture import tune_cli_source, write_json

from ecos_agent.adapters.ecc_backend.knobs import MARGIN, SKEW, catalog_for_session
from ecos_agent.adapters.ecc_backend.quality import measurements
from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.core.errors import ToolError
from ecos_agent.security.environment import child_environment
from ecos_agent.sessions.standalone.planner import proposals
from ecos_agent.sessions.standalone.project_quality import preview
from ecos_agent.sessions.standalone.strategy import focus

SUPPORT = {"schemaVersion": 1, "catalogued": True, "native": "unknown", "recommendable": True}
OWNER = "routing"


def setup_state(**metadata):
    catalog = [
        dict(param=MARGIN, value=0, firstAffected=OWNER, support=SUPPORT) | metadata,
        dict(param=SKEW, value="0.08", firstAffected="cts", support=SUPPORT),
    ]
    return dict(
        _catalog=catalog_for_session(catalog, {}),
        _range=["cts", OWNER, "sta"],
        workspaceId="base",
        _baselineRevision=15,
        objective="balanced",
        targets={},
        bestMetrics=dict(holdWnsNs=-0.2),
        effectiveParams={},
        plannerMode="deterministic",
        rounds=[],
        budget=dict(candidatesPerRound=2),
    )


@pytest.mark.parametrize(
    "metadata",
    [
        {"support": {**SUPPORT, "native": "unsupported"}},
        {"support": {**SUPPORT, "catalogued": False}},
        {"support": {**SUPPORT, "recommendable": False}},
        {"support": {**SUPPORT, "schemaVersion": 2}},
        {"support": None},
        {"firstAffected": "sta"},
        {"firstAffected": None},
    ],
)
def test_explicitly_unsupported_knobs_and_unknown_schemas_are_not_scheduled(metadata):
    state = setup_state(**metadata)
    assert all(SKEW in choice for choice in proposals(state))
    assert proposals(setup_state())[0] == {MARGIN: 0.05}


@pytest.mark.parametrize(
    "stages,metadata,expected",
    [
        (["placement", "cts", "routing"], {}, "routing"),
        (["cts", "routing"], {"firstAffected": "cts"}, "cts"),
        (["placement", "cts", "routing"], {"firstAffected": "placement"}, "placement"),
        (["placement", "cts"], {}, "cts"),
        (["placement"], {}, "placement"),
        (["routing"], {"firstAffected": "timing_optimization"}, "routing"),
        (["cts", "timing_optimization", "routing"], {}, "timing_optimization"),
        (["cts", "timing_optimization", "routing"], {"firstAffected": "cts"}, "cts"),
    ],
)
def test_hold_proposal_and_preview_use_same_owner(stages, metadata, expected):
    state = setup_state()
    state["_range"] = stages
    state["_catalog"] = catalog_for_session(
        [dict(param=MARGIN, value=0, support=SUPPORT, **metadata)], {}
    )
    candidate = {"params": proposals(state)[0]}
    assert candidate["params"] == {MARGIN: 0.05}
    change = dict(key=MARGIN, before=0, after=0.05, firstAffected=expected, changed=True)
    block = dict(valid=True, errors=[], firstAffected=expected, changes=[change])
    quality = dict(
        schemaVersion=1, workspaceId="base", workspaceRevision=15, parameters=dict(preview=block)
    )
    runner, project = Mock(timeout=60), Mock()
    runner.run.return_value = [{"quality": quality}]
    project.cli_args.return_value = []
    assert preview(runner, project, state, candidate)
    assert candidate["parameterPreview"] == {"valid": True, "firstAffected": expected}
    block["firstAffected"] = "sta"
    assert not preview(runner, project, state, candidate)


@pytest.mark.parametrize("support", [True, False])
def test_invalid_catalog_owner_stops_preview_before_calling_ecc(support):
    state = setup_state(firstAffected="sta")
    if not support:
        del state["_catalog"][0]["support"]
    runner = Mock()
    assert not preview(runner, Mock(), state, {"params": {MARGIN: 0.05}})
    assert state["lastFailure"]["reason"] == "invalid_owner"
    runner.run.assert_not_called()


@pytest.mark.parametrize(
    "field,replacement",
    [
        ("changed", False),
        ("before", 0.05),
        ("after", 0.14),
        ("key", "wrong"),
        ("firstAffected", "placement"),
        ("workspaceRevision", 14),
        ("workspaceId", "other"),
    ],
)
def test_stale_or_ineffective_preview_is_not_a_license_to_fork(field, replacement):
    state = setup_state()
    change = dict(key=MARGIN, before=0, after=0.05, firstAffected=OWNER, changed=True)
    block = dict(valid=True, errors=[], firstAffected=OWNER, changes=[change])
    q = dict(
        schemaVersion=1, workspaceId="base", workspaceRevision=15, parameters=dict(preview=block)
    )
    (q if field in q else change)[field] = replacement
    runner, project = Mock(timeout=60), Mock()
    runner.run.return_value = [{"quality": q}]
    project.cli_args.return_value = ["--workspace", "base"]
    assert not preview(runner, project, state, {"params": {MARGIN: 0.05}})
    assert state["status"] == "failed" and state["stopReason"] == "parameter_preview_failed"
    assert state["lastFailure"]["phase"] == "before_fork"


def test_cumulative_preview_is_relative_to_original_source_and_checks_all_settings():
    s = setup_state()
    changes = [
        dict(key=MARGIN, before=0, after=0.05, firstAffected=OWNER, changed=True),
        dict(key=SKEW, before="0.080", after="0.06", firstAffected="cts", changed=True),
    ]
    block = dict(valid=True, errors=[], firstAffected="cts", changes=changes)
    q = dict(
        schemaVersion=1, workspaceId="base", workspaceRevision=15, parameters=dict(preview=block)
    )
    r, p = Mock(timeout=90), Mock()
    r.run.return_value = [{"quality": q}]
    p.cli_args.return_value = ["--workspace", "base"]
    c = {"params": {MARGIN: 0.05, SKEW: 0.06}}
    assert preview(r, p, s, c)
    assert c["parameterPreview"] == {"valid": True, "firstAffected": "cts"}
    r.run.assert_called_once_with(
        "report",
        "tuning",
        "--workspace",
        "base",
        "--set=timing_opt.hold_margin=0.05",
        "--set=cts.skew_bound=0.06",
        "--json",
        timeout=60,
    )
    changes[1] = changes[0]
    assert not preview(r, p, s, c)


def test_unknown_tuning_subcommand_falls_back_without_swallowing_other_errors():
    state = setup_state()
    r, p = Mock(timeout=60), Mock()
    p.cli_args.return_value = ["--workspace", "base"]
    c = {"params": {MARGIN: 0.05}}
    r.run.side_effect = ToolError("ECC command exited with status 2: unknown command")
    assert preview(r, p, state, c) and c["parameterPreview"] == {"available": False}
    r.run.side_effect = ToolError("private-cli-diagnostic")
    assert not preview(r, p, state, c)
    assert "private-cli" not in str(state)


def test_layer_overflow_has_priority_over_legacy_placement_proxy():
    data = dict(metrics=[dict(id="route_la_total_overflow", value=18, unit="count")])
    assert measurements(data, {"routing": "Success"})["layerOverflow"] == 18
    assert "layerOverflow" not in measurements(data, {"routing": "stale"})
    legacy = dict(egrOverflow=81, routeViolations=55, lvsCount=52, drcCount=50, routingShorts=43)
    assert focus(legacy, "balanced", {}, []) == "routing_congestion"
    assert focus({**legacy, "layerOverflow": 0}, "balanced", {}, []) == "physical_violations"
    assert focus({"layerOverflow": 3, "drcCount": 2}, "balanced", {}, []) == "routing_congestion"
    assert focus({"layerOverflow": 3, "drcCount": 1}, "balanced", {}, []) == "physical_violations"


def test_input_proof_requires_a_deliberate_backend_opt_in(monkeypatch):
    for value in ("", "0", "true", "1 anything", " 1"):
        monkeypatch.setenv("ECC_TUNING_VERIFY_INPUTS", value)
        assert "ECC_TUNING_VERIFY_INPUTS" not in child_environment()
    monkeypatch.setenv("ECC_TUNING_VERIFY_INPUTS", "1")
    for role in ("backend", "worker"):
        assert child_environment(role)["ECC_TUNING_VERIFY_INPUTS"] == "1"
    for role in ("frontend", "planner"):
        assert "ECC_TUNING_VERIFY_INPUTS" not in child_environment(role)


def client(root, match):
    binary = root / "ecc"
    coverage = [
        dict(id="sta_" + k, value=n, unit="count")
        for k, n in (
            ("corner_count", 13),
            ("expected_corner_count", 13),
            ("missing_corner_count", 0),
        )
    ]
    write_json(root / "quality.json", dict(match=match, coverage=coverage, support=SUPPORT))
    binary.write_text(f"#!{sys.executable}\n" + tune_cli_source(root))
    binary.chmod(0o700)
    write_json(
        root / "project.json", {"workspaces": [{"workspace_id": "base", "workspace_path": "base"}]}
    )
    base = root / "base/home/engineering-snapshot.json"
    base.parent.mkdir(parents=True)
    write_json(
        base,
        {
            "workspaceId": "base",
            "workspaceRevision": 15,
            "metrics": [{"id": "sta_setup_wns", "unit": "ns", "value": -2}, *coverage],
        },
    )
    _, registry = _discover(
        _parser().parse_args(
            ["--project", str(root), "--policy", "candidate", "--ecc-bin", str(binary)]
        )
    )
    assert registry

    def invoke(**args):
        res = registry.call("ecc_tune_session", args)
        assert not res["isError"], res
        text = res["content"][0]["text"]
        assert "/private/path" not in text
        return json.loads(text)

    return invoke


@pytest.mark.parametrize(
    "match", ["verified", "observational", "incompatible", "insufficient", "excluded", "noop"]
)
def test_public_session_respects_preview_and_project_comparison(tmp_path, monkeypatch, match):
    monkeypatch.setenv("ECC_TUNING_VERIFY_INPUTS", "1")
    invoke = client(tmp_path, match)
    result = invoke(
        action="start",
        workspaceId="base",
        plannerMode="deterministic",
        targets={"minSetupWnsNs": 0},
        maxRounds=1,
        candidatesPerRound=1,
    )
    end = time.monotonic() + 20
    while result["status"] == "running" and time.monotonic() < end:
        time.sleep(0.1)
        result = invoke(action="status", sessionId=result["sessionId"])
    if match == "noop":
        assert result["stopReason"] == "parameter_preview_failed"
        assert result["rounds"][0]["candidates"] == [] and not list(tmp_path.glob("cand_*"))
        return
    (c,) = result["rounds"][0]["candidates"]
    assert c["parameterPreview"] == {"valid": True, "firstAffected": "placement"}
    assert c["projectComparison"]["reasons"] == ["tools_changed"]
    if match in ("incompatible", "insufficient"):
        assert result["stopReason"] == "project_comparison_failed"
        assert c["status"] == "failed" and (tmp_path / c["workspaceId"]).exists()
        assert not result["improvedOverBaseline"]
    elif match == "excluded":
        assert c["comparison"] == "project_excluded" and not result["bestGoalSatisfied"]
    else:
        assert result["stopReason"] == "goal_satisfied" and result["bestGoalSatisfied"]
        assert (
            result["bestProjectComparison"]["match"] == match
            and result["adoptRequiresConfirmation"]
        )
