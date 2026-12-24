"""Build identity checks for a live ECC executable and the detached worker."""

import json
import sys
import time
from pathlib import Path

import pytest

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.bootstrap import _discover
from ecos_agent.cli.mcp import _parser
from ecos_agent.sessions.standalone.runtime_identity import identify, verify_runtime


def install(path, code):
    path.write_text(f"#!{sys.executable}\n" + code)
    path.chmod(0o700)


def make_runner(tmp_path):
    return EccSubprocessRunner([str(tmp_path / "ecc")], tmp_path)


def test_version_changes_behind_a_stable_wrapper_stop_before_the_next_fork(tmp_path):
    runner = make_runner(tmp_path)
    version = tmp_path / "build"
    version.write_text("private-build-A")
    install(
        tmp_path / "ecc",
        """import json
from pathlib import Path
print(json.dumps({"commit":Path('build').read_text(),"path":"private-detail"}))
""",
    )
    state = {"_eccRuntime": identify(runner)}
    assert verify_runtime(runner, state, "before_fork")
    version.write_text("private-build-B")
    assert not verify_runtime(runner, state, "before_fork")
    error = state["lastFailure"]
    assert error["reportedVersionChanged"] and not error["launcherChanged"]
    assert error["phase"] == "before_fork" and state["stopReason"] == "ecc_runtime_changed"
    assert "private-" not in json.dumps(state)


def test_changed_launcher_is_not_invoked_for_version_or_cleanup(tmp_path):
    runner = make_runner(tmp_path)
    original = tmp_path / "original"
    install(original, "print('{}')")
    binary = tmp_path / "ecc"
    binary.symlink_to(original)
    state = {"_eccRuntime": identify(runner)}
    assert state["_eccRuntime"]["reportedVersion"] is None
    assert verify_runtime(runner, state, "before_fork")
    binary.unlink()
    install(binary, "from pathlib import Path\nPath('ran').touch()")
    assert not verify_runtime(runner, state, "before_cleanup")
    assert not (tmp_path / "ran").exists()
    assert state["lastFailure"]["launcherChanged"]
    assert state["lastFailure"]["reportedVersionChanged"] is None
    assert verify_runtime(runner, {}, "before_cleanup")


def test_losing_the_version_report_invalidates_known_identity(tmp_path):
    runner = make_runner(tmp_path)
    install(tmp_path / "ecc", "from pathlib import Path\nprint(Path('report').read_text())")
    version = tmp_path / "report"
    version.write_text('{"version":"1","time":"a"}')
    state = {"_eccRuntime": identify(runner)}
    version.write_text('{"version":"1","time":"b"}')
    assert verify_runtime(runner, state, "before_run")
    version.write_text("unknown")
    assert not verify_runtime(runner, state, "before_run")
    assert state["lastFailure"]["reportedVersionChanged"]


def client(tmp_path, trigger):
    source = Path(__file__).with_name("tune_cli.py").read_text()
    command = tmp_path / "ecc"
    extra = f"""
if args[0] == {trigger!r} and (args[0] == "run" or args[1] == "apply"):
    (root/"version").write_text("private-new-build")
"""
    install(command, source + extra)
    (tmp_path / "project.json").write_text(
        json.dumps({"workspaces": [{"workspace_id": "base", "workspace_path": "base"}]})
    )
    base = tmp_path / "base/home/engineering-snapshot.json"
    base.parent.mkdir(parents=True)
    base.write_text(
        json.dumps(
            {"workspaceId": "base", "metrics": [{"id": "sta_setup_wns", "value": -2, "unit": "ns"}]}
        )
    )
    _, registry = _discover(
        _parser().parse_args(
            ["--project", str(tmp_path), "--policy", "candidate", "--ecc-bin", str(command)]
        )
    )
    assert registry is not None

    def invoke(**args):
        result = registry.call("ecc_tune_session", args)
        assert not result["isError"] and "private-new-build" not in json.dumps(result)
        return json.loads(result["content"][0]["text"])

    return invoke, base


@pytest.mark.parametrize(
    "trigger,mode,phase",
    [
        ("param", "deterministic", "before_run"),
        ("param", "step_approval", "before_run"),
        ("run", "deterministic", "after_run"),
        ("replace", "step_approval", "before_run"),
    ],
)
def test_live_change_keeps_the_fork_and_excludes_its_measurement(tmp_path, trigger, mode, phase):
    invoke, base = client(tmp_path, trigger)
    before = base.read_bytes()
    state = invoke(
        action="start", workspaceId="base", plannerMode=mode, candidatesPerRound=1, maxRounds=2
    )
    assert state["runtimeCheck"] == {"launcher": True, "reportedVersion": True}
    if trigger == "replace":
        assert state["status"] == "awaiting_approval"
        install(tmp_path / "ecc", "raise RuntimeError('replaced')")
    deadline = time.monotonic() + 20
    while state["status"] in ("running", "awaiting_approval") and time.monotonic() < deadline:
        time.sleep(0.1)
        state = invoke(action="status", sessionId=state["sessionId"])
    assert state["status"] == "failed" and state["stopReason"] == "ecc_runtime_changed"
    assert state["lastFailure"]["phase"] == phase
    assert state["lastFailure"]["launcherChanged"] == (trigger == "replace")
    assert not state["bestCandidateWorkspaceId"] and not state["improvedOverBaseline"]
    assert state["candidatesEvaluated"] == int(phase == "after_run")
    assert (tmp_path / "started_eda").exists() == (phase == "after_run")
    fork = state["rounds"][0]["candidates"][0]
    assert fork["status"] == ("failed" if phase == "after_run" else "stopped")
    assert (tmp_path / fork["workspaceId"]).is_dir()
    assert len(json.loads((tmp_path / "project.json").read_text())["workspaces"]) == 2
    assert before == base.read_bytes()
