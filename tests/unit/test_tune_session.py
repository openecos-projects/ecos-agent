import json
import stat
import sys
import time
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from ecos_agent.adapters.cloud.rest.tools import CloudTools
from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.contracts.catalog import CANONICAL_TOOLS
from ecos_agent.core.models import PolicyTier
from ecos_agent.protocol.jsonrpc import RpcError
from ecos_agent.protocol.registry import Registry
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.sessions.standalone.managed import select

NAME = "ecc_tune_session"
SPEC = next(spec for spec in CANONICAL_TOOLS if spec.name == NAME)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"action": "start"},
        {"action": "cancel"},
        {"action": "status"},
        {"action": "list", "maxRounds": 6},
        {"action": "list", "maxWallSec": 59},
        {"action": "list", "targets": {"maxDrcCount": True}},
        {"action": "start", "workspaceId": "w", "targets": {"design.frequency_mhz": 50}},
        {"action": "start", "workspaceId": "w", "rtl": "top.v"},
    ],
)
def test_strict_schema(args):
    registry = Registry([(SPEC, dict)], [], [], PolicyTier.CANDIDATE, OutputBudgeter())
    with pytest.raises(RpcError):
        registry.call(NAME, args)


def test_cloud_routes_and_policy():
    client = Mock()
    tools = CloudTools(client, PolicyTier.CANDIDATE)
    payload = {"projectId": "p q", "workspaceId": "base"}
    base = "/api/projects/p%20q"
    for action in ("start", "status", "list", "cancel"):
        args = {
            **payload,
            "action": action,
            "sessionId": "s 1",
            "plannerMode": "managed_llm",
            "objective": "area",
            "from": "placement",
            "to": "harden",
            "targets": {"maxDrcCount": 1},
            "label": "area",
            "maxRounds": 2,
            "enableStagePruning": False,
        }
        expected = PolicyTier.READ_ONLY if action in {"status", "list"} else PolicyTier.CANDIDATE
        assert SPEC.policy_for(args) == expected
        tools.tune_session(args)
    assert client.request.call_args_list == [
        call(
            "POST",
            base + "/workspaces/base/tuning",
            body={
                "plannerMode": "managed_llm",
                "objective": "area",
                "fromStep": "placement",
                "toStep": "harden",
                "targets": {"maxDrcCount": 1},
                "label": "area",
                "budget": {"maxRounds": 2, "enableStagePruning": False},
            },
        ),
        call("GET", base + "/tuning/s%201"),
        call("GET", base + "/tuning", query={"workspaceId": "base"}),
        call("POST", base + "/tuning/s%201/cancel"),
    ]
    with pytest.raises(ValueError, match="projectId"):
        tools.tune_session({"action": "list"})


# Exercise the real asynchronous process boundary with a small ECC CLI double.
# Each invocation uses the same manifest and engineering-snapshot shapes as ECC.
_CLI = Path(__file__).with_name("tune_cli.py").read_text()


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.delenv("ECC_TUNE_PLANNER_BIN", raising=False)
    binary = tmp_path / "ecc-test"
    binary.write_text(f"#!{sys.executable}\n" + _CLI)
    binary.chmod(0o700)
    manifest = {
        "specTargets": {"minSetupWnsNs": 1, "notes": "private"},
        "workspaces": [{"workspace_id": "base", "workspace_path": "base"}],
    }
    (tmp_path / "project.json").write_text(json.dumps(manifest))
    base = tmp_path / "base/home/engineering-snapshot.json"
    base.parent.mkdir(parents=True)
    base.write_text(
        json.dumps(
            {"workspaceId": "base", "metrics": [{"id": "sta_setup_wns", "value": -2, "unit": "ns"}]}
        )
    )

    def invoke(args, policy="candidate", *, error=False):
        _, registry = _discover(
            _parser().parse_args(
                [
                    "--project",
                    str(tmp_path),
                    "--policy",
                    policy,
                    "--ecc-bin",
                    str(binary),
                    "--max-output-bytes",
                    "65536",
                ]
            )
        )
        assert registry is not None
        result = registry.call(NAME, args)
        assert (
            len(json_text({"jsonrpc": "2.0", "id": "x" * 36, "result": result}).encode()) + 1
            <= 16384
        )
        assert result["isError"] == error, result
        content = result["content"]
        assert isinstance(content, list)
        return json.loads(content[0]["text"])

    return invoke, base


def test_approval_lifecycle(local, tmp_path):
    invoke, baseline = local
    before = baseline.read_bytes()
    start = {
        "action": "start",
        "plannerMode": "step_approval",
        "workspaceId": "base",
        "targets": {"minSetupWnsNs": 0},
        "label": '"測試"',
    }
    invoke(start, "read-only", error=True)
    session = invoke(start)
    session_id = session["sessionId"]
    directory = tmp_path / ".ecc_agent_tuning"
    record = directory / (session_id + ".json")
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert "private" not in record.read_text()
    assert session["targets"] == {"minSetupWnsNs": 0}
    assert session["fromStep"] == "pre_floorplan"
    assert session["baselineMetrics"] == {"setupWnsNs": -2}
    assert session["status"] == "awaiting_approval"
    assert session["adoptRequiresConfirmation"]
    winner = session["rounds"][0]["candidates"][1]
    snapshot = tmp_path / winner["workspaceId"] / "home/engineering-snapshot.json"
    data = json.loads(snapshot.read_text())
    data["flow"]["steps"][0]["state"] = "Success"
    data["workspaceRevision"] += 1
    data["metrics"][0]["value"] = 0.5
    snapshot.write_text(json.dumps(data))
    status = invoke({"action": "status", "sessionId": session_id}, "read-only")
    assert status["bestMetrics"] == {"setupWnsNs": 0.5}
    assert status["bestCandidateWorkspaceId"] == winner["workspaceId"]
    assert status["effectiveParams"] == winner["params"]
    assert status["goalCheck"] == {"satisfied": True, "checks": {"minSetupWnsNs": True}}
    assert status["bestGoalSatisfied"] and status["candidatesEvaluated"] == 1
    assert invoke({"action": "list", "workspaceId": "base"}, "read-only") == {
        "sessions": [
            {k: status[k] for k in ("sessionId", "workspaceId", "label", "status", "stopReason")}
        ],
        "total": 1,
        "adoptRequiresConfirmation": True,
    }
    assert invoke({"action": "list", "workspaceId": "other"})["sessions"] == []
    cancelled = invoke({"action": "cancel", "sessionId": session_id})
    assert cancelled["status"] == "cancelled" and cancelled["stopReason"] == "user_cancelled"
    assert invoke({"action": "status", "sessionId": session_id}) == cancelled
    assert baseline.read_bytes() == before


def test_worker_completes_multiple_rounds_without_polling_to_advance(local, tmp_path):
    invoke, baseline = local
    before = baseline.read_bytes()
    session = invoke({"action": "start", "workspaceId": "base", "candidatesPerRound": 1})
    record = tmp_path / ".ecc_agent_tuning" / (session["sessionId"] + ".json")
    deadline = time.monotonic() + 30
    while json.loads(record.read_text())["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
    final = invoke({"action": "status", "sessionId": session["sessionId"]}, "read-only")
    assert (
        final["status"],
        final["stopReason"],
        final["candidatesEvaluated"],
        final["roundsCount"],
    ) == ("completed", "goal_satisfied", 2, 2)
    assert final["bestCandidateWorkspaceId"].endswith("_r2_1")
    assert final["rounds"][0]["candidates"][0]["removed"] is True
    assert baseline.read_bytes() == before


def test_guarded_session_paths(local, tmp_path):
    invoke, _ = local
    directory = tmp_path / ".ecc_agent_tuning"
    directory.symlink_to(tmp_path.parent, target_is_directory=True)
    assert "Symbolic" in invoke({"action": "start", "workspaceId": "base"}, error=True)["error"]
    directory.unlink()
    directory.mkdir()
    assert "Invalid" in invoke({"action": "cancel", "sessionId": "../base"}, error=True)["error"]
    (directory / ("a" * 12 + ".json")).symlink_to(tmp_path / "project.json")
    assert "Symbolic" in invoke({"action": "list"}, error=True)["error"]


def test_managed_planner_selects_only_from_shortlist(monkeypatch, tmp_path):
    binary = tmp_path / "planner"
    binary.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        "assert json.load(sys.stdin)['count'] == 1\nprint('[1]')"
    )
    binary.chmod(0o700)
    monkeypatch.setenv("ECC_TUNE_PLANNER_BIN", str(binary))
    state = {
        "targets": {},
        "bestMetrics": {},
        "effectiveParams": {},
        "baselineMetrics": {},
        "plannerMode": "managed_llm",
        "objective": "area",
        "rounds": [{}],
    }
    assert select(state, [{"a": 1}, {"b": 2}], 1) == [{"b": 2}]


@pytest.mark.parametrize("mode", ["deterministic", "step_approval"])
def test_fork_with_different_cpu_defaults_stops_before_execution(local, tmp_path, mode):
    invoke, base = local
    (tmp_path / "thread_drift").touch()
    snapshot = json.loads(base.read_text())
    snapshot["workspaceSpec"] = {
        "parameters": {
            "legalization:legalization.num_threads": 8,
            "placement:place.target_density": 0.60,
        }
    }
    base.write_text(json.dumps(snapshot))
    saved = base.read_bytes()
    result = invoke(
        {"action": "start", "workspaceId": "base", "plannerMode": mode, "candidatesPerRound": 2}
    )
    assert result["status"] == "failed" and result["stopReason"] == "parameter_mismatch"
    assert result["lastFailure"]["phase"] == "before_run"
    assert result["lastFailure"]["threadChanges"] == {
        "legalization:legalization.num_threads": {"expected": 8, "observed": 6}
    }
    assert result["candidatesEvaluated"] == 0 and not result["bestCandidateWorkspaceId"]
    (candidate,) = result["rounds"][0]["candidates"]
    assert candidate["status"] == "stopped"
    assert [p.name for p in tmp_path.glob("cand_l2_*")] == [candidate["workspaceId"]]
    assert not (tmp_path / "started_eda").exists() and base.read_bytes() == saved


@pytest.mark.parametrize("reason", ["pruned", "user_cancelled", "wall_limit"])
def test_active_run_stops_at_session_boundary(local, tmp_path, reason):
    from ecos_agent.sessions.standalone.store import Store

    invoke, _ = local
    (tmp_path / "pause_after_floorplan").touch()
    session = invoke(
        {
            "action": "start",
            "workspaceId": "base",
            "targets": {"maxDieAreaUm2": 100},
            "maxWallSec": 60,
            "maxRounds": 1,
            "candidatesPerRound": 1,
            "enableStagePruning": reason == "pruned",
        }
    )
    session_id = session["sessionId"]
    deadline = time.monotonic() + 15
    while not (tmp_path / "active").exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert (tmp_path / "active").exists()
    if reason == "user_cancelled":
        invoke({"action": "cancel", "sessionId": session_id})
    if reason == "wall_limit":
        store = Store(tmp_path)
        with store.locked():
            state = store.load(session_id)
            state["_started"] -= 61
            store.save(state)
    state = session
    while time.monotonic() < deadline:
        state = invoke({"action": "status", "sessionId": session_id}, "read-only")
        if state["stopReason"] and (tmp_path / "stopped").exists():
            break
        time.sleep(0.1)
    assert (tmp_path / "stopped").exists()
    assert state["stopReason"] == ("max_rounds" if reason == "pruned" else reason)
    if reason == "pruned":
        candidate = state["rounds"][0]["candidates"][0]
        assert (candidate["status"], candidate["metrics"]["dieAreaUm2"]) == ("pruned", 200)
        assert state["candidatesEvaluated"] == 1


def test_satisfied_baseline_skips_fork_and_stays_distinct_from_best(local, tmp_path):
    invoke, base = local
    d = json.loads(base.read_text())
    d["metrics"][0]["value"] = 1.1
    base.write_text(json.dumps(d))
    result = invoke({"action": "start", "workspaceId": "base"})
    assert result["baselineGoalSatisfied"] and result["stopReason"] == "baseline_satisfied"
    assert not result["bestGoalSatisfied"] and result["bestCandidateWorkspaceId"] is None
    assert not result["rounds"] and not list(tmp_path.glob("cand_l2_*"))
    assert invoke({"action": "status", "sessionId": result["sessionId"]}, "read-only") == result


def test_synthesis_change_cannot_be_skipped(local, tmp_path):
    invoke, _ = local
    (tmp_path / "synthesis").touch()
    result = invoke(
        {
            "action": "start",
            "workspaceId": "base",
            "plannerMode": "step_approval",
            "candidatesPerRound": 1,
        }
    )
    assert result["fromStep"] == "synthesis"
    assert result["rounds"][0]["candidates"][0]["params"] == {"synthesis.strategy": "DELAY 6"}
    invoke({"action": "cancel", "sessionId": result["sessionId"]})


def test_failure_receipt_survives_oversized_stderr_and_ends_session(local, tmp_path):
    invoke, base = local
    (tmp_path / "fail_fork_input").touch()
    before = base.read_bytes()
    result = invoke(
        {
            "action": "start",
            "workspaceId": "base",
            "from": "pre_floorplan",
            "maxRounds": 3,
            "candidatesPerRound": 1,
        }
    )
    deadline = time.monotonic() + 30
    while result["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.25)
        result = invoke({"action": "status", "sessionId": result["sessionId"]}, "read-only")
    assert result["status"] == "failed" and result["stopReason"] == "workspace_reuse_failed"
    assert result["candidatesEvaluated"] == result["roundsCount"] == 1
    assert result["lastFailure"]["failedStep"] == "placement"
    assert result["lastFailure"]["reason"] == "Invalid committed design path"
    assert not result["bestGoalSatisfied"] and not result["bestCandidateWorkspaceId"]
    raw = (tmp_path / ".ecc_agent_tuning" / (result["sessionId"] + ".json")).read_text()
    assert "never-show-this" not in raw and "/home/private" not in raw
    assert before == base.read_bytes()
    assert (tmp_path / result["lastFailure"]["workspaceId"]).is_dir()


def test_no_unverified_routing_fallback_or_range_expansion(local, tmp_path):
    invoke, _ = local
    result = invoke({"action": "start", "workspaceId": "base", "from": "sta", "to": "sta"})
    assert result["stopReason"] == "no_supported_changes"
    assert result["candidatesEvaluated"] == 0 and not list(tmp_path.glob("cand_l2_*"))


def test_failed_fork_keeps_session_for_safe_recovery(local, tmp_path):
    invoke, base = local
    before = base.read_bytes()
    (tmp_path / "deny_creation").touch()
    result = invoke({"action": "start", "workspaceId": "base"}, error=True)
    assert result["stopReason"] == "start_failed"
    assert result["lastFailure"]["reason"] == "ECC command exited with status 7"
    saved = invoke({"action": "status", "sessionId": result["sessionId"]}, "read-only")
    assert saved["lastFailure"] == result["lastFailure"]
    assert saved["rounds"][0]["candidates"][0]["status"] == "stopped"
    assert "do-not-repeat" not in str(saved)
    assert base.read_bytes() == before and not list(tmp_path.glob("cand_l2_*"))
