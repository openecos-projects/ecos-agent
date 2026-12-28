import json
from unittest.mock import Mock

import pytest
from ecc_fixture import write_json

from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.sessions.standalone.evidence import progress


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data)


def path(name, slack):
    return {"pathId": name, "slackNs": slack, "cellDelayNs": 1, "netDelayNs": 2}


@pytest.fixture
def workspace(tmp_path):
    write(tmp_path / "project.json", {"workspaces": [{"workspace_id": "w", "workspace_path": "w"}]})
    root = tmp_path / "w"
    write(
        root / "home/engineering-snapshot.json",
        {"flow": {"steps": [{"name": "sta", "directory": "18_sta", "state": "Success"}]}},
    )
    write(root / "orphan/analysis/sta_timing_issues.json", {"issues": [path("orphan", -99)]})
    write(root / "18_sta/feature/slow/RC/timing_paths.json", {"paths": [path("slow", -1)]})
    write(root / "18_sta/feature/fast/RC/timing_paths.json", {"paths": [path("fast", -9)]})
    return root


def diagnose(workspace, status=None):
    runner = Mock()
    runner.run.side_effect = [
        {"criticalPaths": [path("raw", -42)], "staAttribution": [{"pathId": "stale"}]},
        status or [],
        [],
    ]
    return LocalRead(workspace.parent, runner, {}).diagnose({"workspaceId": "w"})


def test_manifest_limits_fallback_and_legacy_stays_in_current_directory(workspace):
    manifest = workspace / "18_sta/feature/sta_published_corners.json"
    assert [r["pathId"] for r in diagnose(workspace)["staAttribution"]] == ["fast", "slow"]
    write(manifest, {"schema_version": 1, "corners": ["slow/RC"]})
    assert [r["pathId"] for r in diagnose(workspace)["staAttribution"]] == ["slow"]
    for labels in ([], ["../fast/RC"], ["unpublished"], None):
        write(manifest, {"schema_version": 1, "corners": labels})
        assert "staAttribution" not in diagnose(workspace)
    (manifest.parent / "linked").symlink_to(manifest.parent / "fast")
    write(manifest, {"corners": ["linked/RC"]})
    assert "staAttribution" not in diagnose(workspace)


@pytest.mark.parametrize("state", ["Failed", "Invalid", "Ongoing", "Unstart", "Skipped"])
def test_unsuccessful_current_state_disables_attribution(workspace, state):
    assert "staAttribution" not in diagnose(workspace, [{"step": "sta", "status": state}])
    write(
        workspace / "home/flow.json",
        {"steps": [{"name": "sta", "directory": "18_sta", "state": state}]},
    )
    assert "staAttribution" not in diagnose(workspace)


def test_stale_mismatched_or_missing_ownership(workspace):
    assert "staAttribution" not in diagnose(
        workspace, [{"step": "sta", "status": "success", "stale": True}]
    )
    snapshot = workspace / "home/engineering-snapshot.json"
    data = json.loads(snapshot.read_text())
    data["stalePredecessor"] = {"invalidatedStepIds": ["sta"]}
    write(snapshot, data)
    assert "staAttribution" not in diagnose(workspace)
    snapshot.unlink()
    assert "staAttribution" not in diagnose(workspace)
    write(workspace / "home/flow.json", data["flow"])
    assert "staAttribution" in diagnose(workspace)
    write(
        snapshot, {"flow": {"steps": [{"name": "sta", "state": "Success", "directory": "orphan"}]}}
    )
    assert "staAttribution" not in diagnose(workspace)


@pytest.mark.parametrize("total", [None, 240])
def test_issue_endpoint_totals_are_independent_of_sample_and_bounded(workspace, total):
    file = workspace / "18_sta/analysis/sta_timing_issues.json"
    coverage = dict(
        corner="slow/RC",
        analysis_type="hold",
        coverage_status="partial",
        details_truncated=True,
        endpoints_truncated=False,
        truncation_reason="path limit",
        total_violating_endpoints=total,
        reported_violating_endpoints=150,
    )
    write(
        file,
        {
            "issues": [path("current", -0.1)],
            "total_violating_endpoints": total,
            "reported_violating_endpoints": 150,
            "violating_endpoints": [{}] * 150,
            "details_truncated": True,
            "endpoints_truncated": False,
            "coverage": [coverage] * 35,
            "missing_corners": ["missing"],
        },
    )
    result = diagnose(workspace)
    assert [r["pathId"] for r in result["staAttribution"]] == ["current"]
    summary = result["staCoverage"]
    assert summary["total_violating_endpoints"] == total
    assert summary["reported_violating_endpoints"] == 150
    assert summary["details_truncated"] and not summary["endpoints_truncated"]
    assert summary["coverageTotal"] == 35 and summary["coverage"] == [coverage] * 8
    assert summary["missing_corners"] == ["missing"] and "violating_endpoints" not in summary
    write(file, {"issues": [], "total_violating_endpoints": 0})
    assert "staAttribution" not in diagnose(workspace)


def test_progress_keeps_last_change_until_step_finishes(workspace):
    events = workspace / "log/run.events.jsonl"
    events.parent.mkdir()
    steps = {"synthesis": "Success", "sta": "Ongoing"}
    row = {
        "step": "sta",
        "event": "step.progress",
        "data": {"completed_corners": 4, "total_corners": 9},
    }
    events.write_text(json.dumps(row) + "\n{}\ninvalid\n")
    for _ in range(2):
        result = progress(steps, "synthesis", "sta", workspace)
        assert result["completedCorners"] == 4 and result["totalCorners"] == 9
    with events.open("a") as stream:
        stream.write(json.dumps({"step": "sta", "event": "step.finished"}))
    assert "completedCorners" not in progress(steps, "synthesis", "sta", workspace)
