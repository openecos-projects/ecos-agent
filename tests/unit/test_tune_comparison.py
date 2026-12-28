from pathlib import Path

import pytest
from ecc_fixture import write_json

from ecos_agent.core.errors import BoundaryError
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.environment import child_environment
from ecos_agent.sessions.standalone.comparison import input_digest, mismatch, verify_candidate


def snapshot(freq=100, margin=0):
    return {
        "workspaceRevision": 7,
        "workspaceSpec": {
            "design": {"topModule": "core"},
            "pdk": {"familyId": "ics55", "version": "v2"},
            "parameters": {
                "design.frequency_mhz": freq,
                "timing_opt.hold_margin": margin,
                "placement:place.target_density": 0.45,
            },
        },
        "workspaceBindings": {"pdk": {"root": "/pdk/test/v2"}},
    }


def store(root: Path, data):
    path = root / "home/engineering-snapshot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data)


@pytest.fixture
def experiment(tmp_path):
    write_json(
        tmp_path / "project.json",
        {
            "workspaces": [
                {"workspace_id": "base", "workspace_path": "base"},
                {
                    "workspace_id": "cand_one",
                    "workspace_path": "cand_one",
                    "source_workspace_id": "base",
                },
            ]
        },
    )
    for key in ("base", "cand_one"):
        root = tmp_path / key
        (root / "origin/rtl").mkdir(parents=True)
        (root / "origin/rtl/core.v").write_text("module core; endmodule")
        (root / "origin/clock.timing.toml").write_text("period = 10")
        store(root, snapshot(margin=0 if key == "base" else "0.050"))
    state = {
        "workspaceId": "base",
        "_baselineRevision": 7,
        "_inputDigest": input_digest(tmp_path / "base", snapshot()),
    }
    candidate = {
        "workspaceId": "cand_one",
        "status": "succeeded",
        "params": {"timing_opt.hold_margin": 0.05},
        "revision": 7,
    }
    return LocalProject(tmp_path, None), state, candidate


def test_fork_paths_can_differ_but_inputs_must_match(experiment):
    project, state, candidate = experiment
    assert mismatch(*experiment) is None
    verify_candidate(*experiment)
    assert candidate["comparisonScope"] == "saved_inputs"
    (project.workspace("cand_one") / "origin/rtl/core.v").write_text("module changed; endmodule")
    verify_candidate(*experiment)
    assert state["stopReason"] == "input_mismatch" and candidate["status"] == "failed"
    assert "module changed" not in str(state)


def test_constraints_profile_and_applied_parameters(experiment):
    project, _, _ = experiment
    root = project.workspace("cand_one")
    store(root, snapshot(freq=90, margin=0.05))
    assert mismatch(*experiment) == "input_mismatch"
    changed = snapshot(margin=0.05)
    changed["workspaceBindings"]["pdk"]["root"] = "/pdk/another"
    store(root, changed)
    assert mismatch(*experiment) == "input_mismatch"
    store(root, snapshot(margin=0))
    assert mismatch(*experiment) == "parameter_mismatch"
    store(root, {**snapshot(margin=0.05), "workspaceRevision": 8})
    assert mismatch(*experiment) == "candidate_changed"


def test_rebased_bindings_must_still_select_the_same_files(experiment):
    project, state, _ = experiment
    for name, margin in (("base", 0), ("cand_one", 0.05)):
        root = project.workspace(name)
        data = snapshot(margin=margin)
        for filename in ("a.sdc", "b.sdc"):
            (root / "origin" / filename).write_text(filename)
        data["workspaceBindings"]["inputs"] = {
            "sdc": str(root / "origin/a.sdc"),
            "rtl": [str(root / "origin/rtl/core.v")],
        }
        if name == "base":
            state["_inputDigest"] = input_digest(root, data)
        store(root, data)
    assert mismatch(*experiment) is None
    target = project.workspace("cand_one")
    for wrong in (
        str(target / "origin/b.sdc"),
        str(project.workspace("base") / "origin/a.sdc"),
        str(target.parent / "external.sdc"),
    ):
        data["workspaceBindings"]["inputs"]["sdc"] = wrong
        store(target, data)
        assert mismatch(*experiment) == "input_mismatch"


def test_source_mutation_cannot_win(experiment):
    project, _, _ = experiment
    (project.workspace("base") / "origin/clock.timing.toml").write_text("period = 12")
    assert mismatch(*experiment) == "baseline_changed"
    project.entry("cand_one")["source_workspace_id"] = "unexpected"
    assert mismatch(*experiment) == "lineage_changed"


def test_unplanned_parameters_differ_from_display_and_rebased_paths(experiment):
    project, _, _ = experiment
    for name, margin in (("base", 0), ("cand_one", 0.05)):
        root = project.workspace(name)
        data = snapshot(margin=margin)
        data["workspaceSpec"]["parameters"].update(
            {
                "flow.skip_display_plots": name == "cand_one",
                "emir.technology_file_path": str(root / "config/test.tech"),
                "sta.max_parallel_corners": 1,
            }
        )
        store(root, data)
    assert mismatch(*experiment) is None
    for key, value in (
        ("sta.max_parallel_corners", 3),
        ("emir.technology_file_path", str(project.workspace("base") / "config/test.tech")),
        ("emir.technology_file_path", str(project.workspace("cand_one") / "config/other.tech")),
        ("another.setting", 1),
        ("cts.max_fanout", 32),
    ):
        trial = snapshot(margin=0.05)
        trial["workspaceSpec"]["parameters"] = {**data["workspaceSpec"]["parameters"], key: value}
        store(project.workspace("cand_one"), trial)
        assert mismatch(*experiment) == "parameter_mismatch"


def test_never_hash_external_input_links(experiment):
    project, _, _ = experiment
    (project.workspace("cand_one") / "origin/leak").symlink_to(project.path / "project.json")
    with pytest.raises(BoundaryError):
        mismatch(*experiment)


def test_verified_thread_budget_reaches_only_ecc_and_worker(monkeypatch):
    monkeypatch.setenv("ECC_THREADS", " 8 ")
    monkeypatch.setenv("OTHER_ECC_SETTING", "private")
    for role in ("worker", "backend"):
        env = child_environment(role)
        assert env["ECC_THREADS"] == "8" and "OTHER_ECC_SETTING" not in env
    for role in ("frontend", "planner", "rtl"):
        assert "ECC_THREADS" not in child_environment(role)
    for value in ("", "0", "000", "-1", "1.5", "1 2", "8;other", "１２"):
        monkeypatch.setenv("ECC_THREADS", value)
        assert "ECC_THREADS" not in child_environment("backend")


def test_check_applied_revision_again_before_starting_queued_fork(experiment):
    _, state, candidate = experiment
    candidate.update(status="pending", appliedRevision=7)
    assert verify_candidate(*experiment, before_run=True)
    assert "comparisonScope" not in candidate
    candidate["appliedRevision"] = 6
    assert not verify_candidate(*experiment, before_run=True)
    assert state["stopReason"] == "candidate_changed"
    assert candidate["status"] == "stopped" and "comparisonScope" not in candidate


@pytest.mark.parametrize(
    "key",
    [
        "placeopt.num_threads",
        "placeopt.sta_threads",
        "placeopt.rt_threads",
        "placement:placeopt.num_threads",
        "cts:placeopt.num_threads",
        "routing:placeopt.num_threads",
        "cts.num_threads",
        "routing.num_threads",
        "legalization.num_threads",
        "legalization:legalization.num_threads",
    ],
)
def test_comparison_reports_only_changed_thread_budgets(experiment, key):
    project, state, _ = experiment
    base, trial = snapshot(), snapshot(margin=0.05)
    base["workspaceSpec"]["parameters"][key] = 8
    trial["workspaceSpec"]["parameters"][key] = 8
    store(project.workspace("base"), base)
    store(project.workspace("cand_one"), trial)
    assert mismatch(*experiment) is None
    trial["workspaceSpec"]["parameters"][key] = 6
    store(project.workspace("cand_one"), trial)
    assert not verify_candidate(*experiment)
    assert state["lastFailure"]["threadChanges"] == {key: {"expected": 8, "observed": 6}}


def test_post_run_mismatch_does_not_expose_unreviewed_parameters(experiment):
    project, state, candidate = experiment
    target = snapshot(margin=0.05)
    target["workspaceSpec"]["parameters"]["legalization.num_threads"] = "/private/secret"
    target["workspaceSpec"]["parameters"]["other.private"] = "private"
    store(project.workspace("cand_one"), target)
    assert not verify_candidate(*experiment)
    assert state["lastFailure"]["phase"] == "after_run" and candidate["status"] == "failed"
    assert "private" not in str(state) and "threadChanges" not in state["lastFailure"]


def _pending_sdc_pair(experiment, filename="pre_CTS/TYP.tcl"):
    project, state, candidate = experiment
    base, trial = (project.workspace(w) / "origin" / filename for w in ("base", "cand_one"))
    for file in (base, trial):
        file.parent.mkdir(parents=True, exist_ok=True)
    header = "# ECC-generated SDC file\ncreate_clock -period 10 CLK\n"
    base.write_text(header + "set_output_delay 3.0 [all_outputs]\n")
    trial.write_text(
        header + 'error "ECC must load the design before selecting timing IO constraints"\n'
    )
    state["_inputDigest"] = input_digest(project.workspace("base"), snapshot())
    candidate.update(appliedRevision=7, status="pending")
    return base, trial


@pytest.mark.parametrize("folder", ["pre_CTS", "post_CTS"])
def test_only_runtime_sdc_comparison_waits_for_eda(experiment, folder):
    base, trial = _pending_sdc_pair(experiment, f"{folder}/corner.tcl")
    assert verify_candidate(*experiment, before_run=True)
    assert verify_candidate(*experiment, before_run=True)
    assert "comparisonScope" not in experiment[2]
    assert mismatch(*experiment) == "input_mismatch"
    trial.write_text(base.read_text())
    assert verify_candidate(*experiment)
    assert experiment[2]["comparisonScope"] == "saved_inputs"


@pytest.mark.parametrize("change", ["timing", "rtl", "template", "ordinary_sdc", "missing_file"])
def test_pending_sdc_cannot_mask_real_input_changes(experiment, change):
    project, state, _ = experiment
    root = project.workspace("cand_one") / "origin"
    _, trial = _pending_sdc_pair(experiment)
    assert verify_candidate(*experiment, before_run=True)
    if change == "timing":
        (root / "clock.timing.toml").write_text("period = 12")
    elif change == "rtl":
        (root / "rtl/core.v").write_text("module other; endmodule")
    elif change == "template":
        trial.write_text(trial.read_text().replace("period 10", "period 12"))
    elif change == "ordinary_sdc":
        trial.write_text("create_clock -period 15 CLK")
    else:
        trial.unlink()
    assert not verify_candidate(*experiment, before_run=True)
    assert state["stopReason"] == "input_mismatch"
    assert "_appliedInputDigest" not in state["lastFailure"]


@pytest.mark.parametrize("reason", ["directory", "original", "timing_source", "user_sdc"])
def test_unrecognized_constraint_change_rejected_at_first_check(experiment, reason):
    project, state, _ = experiment
    directory = "inputs" if reason == "directory" else "post_CTS"
    base, trial = _pending_sdc_pair(experiment, f"{directory}/corner.tcl")
    if reason == "original":
        base.write_text("create_clock -period 10 CLK")
    elif reason == "timing_source":
        for ws in ("base", "cand_one"):
            (project.workspace(ws) / "origin/clock.timing.toml").unlink()
    elif reason == "user_sdc":
        trial.write_text("create_clock -period 20 CLK")
    state["_inputDigest"] = input_digest(project.workspace("base"), snapshot())
    assert not verify_candidate(*experiment, before_run=True)
    assert state["stopReason"] == "input_mismatch"
