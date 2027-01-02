"""Regression tests for Wave R1 review fixes (S2-P1-5, P2-5, P2-6, P3-4)."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from ecos_agent.adapters.ecc_backend import comparisons, quality, read, summaries
from ecos_agent.adapters.ecc_backend.brief import Brief
from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.rtl.files import file_list, file_patch
from ecos_agent.adapters.rtl.source_text import source_path
from ecos_agent.contracts.metadata import __version__
from ecos_agent.core.errors import ToolError
from ecos_agent.runtime.discovery import discover
from ecos_agent.security.environment import child_environment
from ecos_agent.security.output_budget import OutputBudgeter
from ecos_agent.security.path_guard import PathGuard
from ecos_agent.sessions.facade import LocalTune
from ecos_agent.sessions.provider import ownership
from ecos_agent.sessions.standalone.store import Store


def test_runtime_overrides_forwarded_and_discovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr("sys._MEIPASS", str(bundle), raising=False)

    runtime_root = tmp_path / "runtime"
    placeopt_bin = runtime_root / "ecc-placeopt" / "bin" / "ecc-placeopt"
    placeopt_bin.parent.mkdir(parents=True)
    placeopt_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    placeopt_bin.chmod(0o755)

    kepler_root = tmp_path / "kepler"
    kepler_root.mkdir()
    klayout_bin = tmp_path / "klayout"
    klayout_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    klayout_bin.chmod(0o755)

    monkeypatch.delenv("ECC_PLACEOPT_BINARY", raising=False)
    monkeypatch.delenv("CHIPCOMPILER_ECC_PLACEOPT_ROOT", raising=False)
    monkeypatch.setenv("ECOS_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("CHIPCOMPILER_RUNTIME_ROOT", str(bundle / "inside_bundle"))
    monkeypatch.setenv("CHIPCOMPILER_KEPLER_FORMAL_ROOT", str(kepler_root))
    monkeypatch.setenv("KLAYOUT_BIN", str(klayout_bin))
    monkeypatch.setenv("PATH", "")

    for role in ("backend", "worker"):
        env = child_environment(role)
        assert env["ECOS_RUNTIME_ROOT"] == str(runtime_root)
        assert "CHIPCOMPILER_RUNTIME_ROOT" not in env
        assert env["CHIPCOMPILER_KEPLER_FORMAL_ROOT"] == str(kepler_root)
        assert env["KLAYOUT_BIN"] == str(klayout_bin)

    frontend_env = child_environment("frontend")
    assert "ECOS_RUNTIME_ROOT" not in frontend_env
    assert "CHIPCOMPILER_KEPLER_FORMAL_ROOT" not in frontend_env
    assert "KLAYOUT_BIN" not in frontend_env

    # Relative override is rejected.
    monkeypatch.setenv("KLAYOUT_BIN", "relative/klayout")
    assert "KLAYOUT_BIN" not in child_environment("backend")

    assert discover("ecc-placeopt") == str(placeopt_bin)

    # Also verify CHIPCOMPILER_RUNTIME_ROOT fallback when ECOS_RUNTIME_ROOT is absent.
    monkeypatch.delenv("ECOS_RUNTIME_ROOT", raising=False)
    monkeypatch.setenv("CHIPCOMPILER_RUNTIME_ROOT", str(runtime_root))
    assert discover("ecc-placeopt") == str(placeopt_bin)


def test_generation_storage_dirs_excluded_and_unpatchable(tmp_path: Path) -> None:
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "top.v").write_text("module top; endmodule\n", encoding="utf-8")
    for hidden in (".generations", ".staging", ".quarantine"):
        hidden_dir = tmp_path / "ws" / "01_syn" / hidden / "gen1"
        hidden_dir.mkdir(parents=True)
        (hidden_dir / "out.v").write_text("module sealed; endmodule\n", encoding="utf-8")
        with pytest.raises(ToolError, match="protected generation storage"):
            source_path(f"ws/01_syn/{hidden}/gen1/out.v", patch=True)
        # Reading remains allowed when explicitly requested.
        assert source_path(f"ws/01_syn/{hidden}/gen1/out.v", patch=False).endswith("out.v")

    listed = file_list(PathGuard(tmp_path), {})
    assert listed["files"] == ["rtl/top.v"]

    # Selecting a protected generation dir directly as project root still blocks listing & patching.
    gen_guard = PathGuard(tmp_path / "ws" / "01_syn" / ".generations" / "gen1")
    assert file_list(gen_guard, {})["files"] == []
    with pytest.raises(ToolError, match="protected generation storage"):
        file_patch(gen_guard, {"path": "out.v", "content": "module hacked; endmodule\n"})


def test_reg2reg_frequency_extracted_and_prioritized() -> None:
    snapshot = {
        "flow": {"steps": [{"name": "sta", "state": "Success"}]},
        "metrics": [
            {"id": "sta_frequency_mhz", "value": 120.0, "unit": "MHz"},
            {"id": "sta_reg2reg_frequency_mhz", "value": 387.0, "unit": "MHz"},
            {"id": "sta_setup_wns", "value": 0.42, "unit": "ns"},
        ],
    }
    extracted = quality.measurements(snapshot, {"sta": "Success"})
    assert extracted["frequencyMhz"] == 120.0
    assert extracted["reg2regFrequencyMhz"] == 387.0

    # Comparisons prioritize both sta_frequency_mhz and sta_reg2reg_frequency_mhz.
    brief_cmp = Brief(OutputBudgeter(max_bytes=1200))
    comparisons.comparison(
        brief_cmp,
        {
            "record": "run_comparison",
            "status": "ok",
            "metrics": [
                {"id": "other_noise", "baseline": 1, "current": 2, "delta": 1},
                {"id": "sta_frequency_mhz", "baseline": 100, "current": 120, "delta": 20},
                {"id": "sta_reg2reg_frequency_mhz", "baseline": 300, "current": 387, "delta": 87},
            ],
        },
        {},
    )
    cmp_ids = [m["id"] for m in brief_cmp.data.get("metrics", [])]
    assert "sta_frequency_mhz" in cmp_ids
    assert "sta_reg2reg_frequency_mhz" in cmp_ids

    # Report summaries prioritize both Fmax metrics ahead of generic sta_ metrics.
    brief_rep = Brief(OutputBudgeter(max_bytes=1200))
    summaries.report(
        brief_rep,
        [
            {"step": "sta", "status": "ok", "kind": "metric", "metric": "sta_other", "value": 1},
            {"kind": "metric", "metric": "sta_frequency_mhz", "value": 120},
            {"kind": "metric", "metric": "sta_reg2reg_frequency_mhz", "value": 387},
        ],
        {},
    )
    rep_ids = [m["metric"] for m in brief_rep.data.get("metrics", [])]
    assert rep_ids[:2] == ["sta_frequency_mhz", "sta_reg2reg_frequency_mhz"]


def test_recycled_pid_permission_error_and_corrupt_entries_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) list_sessions skips corrupt / malformed / invalid-id files without crashing.
    store = Store(tmp_path)
    store.directory.mkdir()
    valid_id = "abcdef012345"
    valid_state = {
        **ownership(),
        "sessionId": valid_id,
        "workspaceId": "ws1",
        "label": "good",
        "status": "running",
        "stopReason": None,
        "_started": 100.0,
        "_workerPid": 999999,
        "rounds": [
            {"candidates": [{"workspaceId": f"cand_l2_{valid_id}_r1_1", "status": "running"}]}
        ],
    }
    (store.directory / f"{valid_id}.json").write_text(json.dumps(valid_state), encoding="utf-8")
    (store.directory / "not-a-valid-id.json").write_text("{}", encoding="utf-8")
    (store.directory / "000000000000.json").write_text("{corrupt json", encoding="utf-8")
    (store.directory / "111111111111.json").write_text(
        json.dumps({**valid_state, "sessionId": "111111111111", "_started": None}),
        encoding="utf-8",
    )
    (store.directory / "222222222222.json").write_text(
        json.dumps({**valid_state, "sessionId": "222222222222", "contractVersion": None}),
        encoding="utf-8",
    )

    listed_sessions = store.list_sessions(None)
    assert listed_sessions["total"] == 1
    assert [s["sessionId"] for s in listed_sessions["sessions"]] == [valid_id]

    # (b) PermissionError on recycled worker PID transitions active session to worker_interrupted.
    def _raise_perm(_pid: int, _sig: int) -> None:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "kill", _raise_perm)
    monkeypatch.setattr("ecos_agent.sessions.facade.refresh", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "ecos_agent.sessions.facade.receipt",
        lambda st: {"status": st["status"], "stopReason": st["stopReason"]},
    )
    fake_project = SimpleNamespace(path=tmp_path)
    fake_writer = SimpleNamespace(
        read=SimpleNamespace(project=lambda _args: fake_project),
        runner=None,
    )
    tune = LocalTune(fake_writer)  # type: ignore[arg-type]
    res = tune.call({"action": "status", "sessionId": valid_id})
    assert isinstance(res, dict)
    assert res["status"] == "failed"
    assert res["stopReason"] == "worker_interrupted"

    # (c) list_projects isolates unreadable/malformed project entries (even malformed root!).
    (tmp_path / "project.json").write_text("{broken root", encoding="utf-8")
    good_proj = tmp_path / "good_proj"
    good_proj.mkdir()
    (good_proj / "project.json").write_text(json.dumps({"name": "good"}), encoding="utf-8")
    bad_proj = tmp_path / "bad_proj"
    bad_proj.mkdir()
    (bad_proj / "project.json").write_text("{broken", encoding="utf-8")

    reader = read.LocalRead(tmp_path, cast(EccSubprocessRunner, object()), {})
    projects = reader.list_projects({})
    assert projects == [{"projectId": "good_proj", "name": "good"}]
    assert __version__ == "0.2.0-alpha.2.post2"
