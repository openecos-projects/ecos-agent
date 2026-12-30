import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from ecc_fixture import write_json

from ecos_agent.adapters.cloud.rest.tools import CloudTools
from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.configure import project_configure
from ecos_agent.adapters.ecc_backend.diagnostics import enrich_diagnosis
from ecos_agent.contracts.catalog import CANONICAL_TOOLS
from ecos_agent.core import toml as tomllib
from ecos_agent.core.models import PolicyTier
from ecos_agent.runtime.project import LocalProject


def test_configure_policy():
    tools = {spec.name: spec for spec in CANONICAL_TOOLS}
    assert len(tools) == 31
    spec = tools["ecc_project_configure"]
    assert [spec.policy_for({"action": a}) for a in ("discover", "configure")] == [
        PolicyTier.READ_ONLY,
        PolicyTier.WORKSPACE_WRITE,
    ]


@pytest.mark.parametrize(
    ("rtl", "clocks", "resets", "no_clock", "mpc"),
    [
        (
            "module leaf #(parameter N=4)(input [N-1:0] x); endmodule\n"
            "module top(input logic aclk, reset_n); leaf #(.N(1)) child(.x(aclk)); endmodule",
            ["aclk"],
            ["reset_n"],
            False,
            False,
        ),
        (
            "module top(input [7:0] a,b, output [7:0] y); assign y=a+b; endmodule",
            [],
            [],
            True,
            False,
        ),
        (
            "module top(clock, reset, io_in, io_out, io_oe); input clock, reset;"
            "input [65:0] io_in;"
            "output [65:0] io_out, io_oe; endmodule",
            ["clock"],
            ["reset"],
            False,
            True,
        ),
    ],
)
def test_discover(tmp_path, rtl, clocks, resets, no_clock, mpc):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/top.sv").write_text(rtl)
    result = project_configure(LocalProject(tmp_path, None), Mock(), {"action": "discover"})
    assert result["rtlFiles"] == ["rtl/top.sv"]
    assert result["recommendedTopModule"] == "top"
    assert [m for m in result["modules"] if m["topCandidate"]] == [
        {
            "name": "top",
            "clockPorts": clocks,
            "resetPorts": resets,
            "topCandidate": True,
            "mpc66Detected": mpc,
        }
    ]
    assert (
        result["recommendedClockPorts"],
        result["recommendedNoClock"],
        result["mpc66Detected"],
    ) == (
        clocks,
        no_clock,
        mpc,
    )


@pytest.fixture
def configure_project(tmp_path):
    root = tmp_path / "chip"
    root.mkdir()
    (root / "ecc.toml").write_text('[design]\nsdc="timing.toml"\n')
    (root / "timing.toml").write_text(
        'primary_clocks="create_clock -name clk -period 10 [get_ports clk]"'
    )
    return root, EccSubprocessRunner(
        (sys.executable, str(Path(__file__).with_name("configure_cli.py"))), root
    )


def test_configure_preview_apply_and_reuse(configure_project):
    root, runner = configure_project
    (root / "rtl").mkdir(exist_ok=True)
    (root / "rtl/alu.v").write_text("module alu(input a, output y); assign y=a; endmodule")

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}

    project = LocalProject(root, None)
    args = {
        "action": "configure",
        "topModule": "alu",
        "noClock": True,
        "frequencyMhz": 80,
        "flowPreset": "syn_sta",
        "rtlFiles": ["rtl/alu.v"],
    }
    before = snapshot()
    preview = project_configure(project, runner, {**args, "dryRun": True, "runFlow": True})
    assert snapshot() == before
    assert preview == {
        "dryRun": True,
        "workspaceId": "baseline",
        "willCreateWorkspace": True,
        "runFlow": True,
        "fromStep": "synthesis",
        "toStep": "harden",
        "proposedConfig": {
            "topModule": "alu",
            "clockPort": None,
            "frequencyMhz": 80,
            "flowPreset": "syn_sta",
            "noClock": True,
            "rtlFiles": ["rtl/alu.v"],
            "externalTimingInput": None,
        },
    }
    project_configure(project, runner, args)
    doc = tomllib.loads((root / "ecc.toml").read_text())
    assert doc["design"] == {
        "name": "chip",
        "top": "alu",
        "frequency_mhz": 80,
        "rtl": ["rtl/alu.v"],
    }
    assert doc["flow"]["no_clock"] is True
    updated = LocalProject(root, None)
    assert updated.workspace("baseline").is_dir()
    assert updated.manifest["base_design"]["top_module"] == "alu"
    capture = Mock()
    project_configure(updated, capture, {"action": "configure", "runFlow": True, "toStep": "sta"})
    assert capture.run.call_args == call(
        "run",
        "--project",
        str(root),
        "--workspace",
        "baseline",
        "--from",
        "synthesis",
        "--to",
        "sta",
        "--plain",
        plain=True,
        timeout=3600,
    )


@pytest.mark.parametrize(
    ("cell", "net", "check", "category"),
    [
        (3, 1, "setup", "logic_dominated"),
        (1, 3, "setup", "interconnect_dominated"),
        (3, 1, "hold", "hold_violation"),
    ],
)
def test_sta_artifact_attribution(tmp_path, cell, net, check, category):
    home = tmp_path / "home"
    home.mkdir()
    write_json(
        home / "flow.json", {"steps": [{"name": "sta", "state": "Success", "directory": "sta_ecc"}]}
    )
    analysis = tmp_path / "sta_ecc/analysis"
    analysis.mkdir(parents=True)
    path = {
        "issue_id": "p",
        "analysis_type": check,
        "slack_ns": -0.1,
        "dominant_stages": [
            {"kind": "cell_arc", "incremental_delay_ns": cell},
            {"kind": "net_arc", "incremental_delay_ns": net, "fanout": 9},
        ],
    }
    write_json(analysis / "sta_timing_issues.json", {"issues": [path] * 7})
    result = {}
    enrich_diagnosis(result, Mock(), [], tmp_path, tmp_path / "ecc.toml")
    rows = result["staAttribution"]
    assert (
        rows
        == [
            dict(
                pathId="p",
                logicLevels=1,
                cellDelayNs=cell,
                netDelayNs=net,
                netDelayRatio=net / 4,
                maxFanout=9,
                bottleneckCategory=category,
                hint=rows[0]["hint"],
            )
        ]
        * 5
    )
    assert rows[0]["hint"]


@pytest.mark.parametrize(("active", "expected"), [(True, "active2"), (False, "finished2")])
def test_cloud_workspace_jobs(active, expected):
    client = Mock()
    tools = CloudTools(client, PolicyTier.READ_ONLY)
    scope = {"projectId": "project", "workspaceId": "baseline"}
    jobs = [
        {**scope, "id": "finished1", "status": "failed", "queuedAt": "05", "finishedAt": "06"},
        {**scope, "id": "finished2", "status": "completed", "queuedAt": "03", "finishedAt": "07"},
        {**scope, "projectId": "other", "id": "foreign", "status": "running", "queuedAt": "09"},
    ]
    if active:
        jobs.extend(
            {**scope, "id": f"active{i}", "status": "running", "queuedAt": f"0{i}"} for i in (1, 2)
        )
    client.request.side_effect = [jobs, {"id": expected}, "output"]
    assert tools.job_status({**scope, "tail": True}) == {"job": {"id": expected}, "logs": "output"}
    assert client.request.call_args_list == [
        call("GET", "/api/jobs", query=scope),
        call("GET", "/api/jobs/" + expected),
        call("GET", f"/api/jobs/{expected}/logs", query={"tail": "true", "maxBytes": 16384}),
    ]


def test_cloud_configure_routes():
    client = Mock()
    cloud = CloudTools(client, PolicyTier.WORKSPACE_WRITE)
    client.request.side_effect = [
        {"suggested": "alu"},
        {"manifest": {"base_design": {"top_module": "old"}}, "workspaces": []},
        {"dryRun": True},
    ]
    selector = {"projectId": "p"}
    assert cloud.project_configure(
        {**selector, "action": "discover", "rtlFiles": ["rtl/alu.v"]}
    ) == {
        "suggested": "alu",
        "currentConfig": {"top_module": "old"},
        "workspaces": [],
    }
    assert cloud.project_configure({**selector, "action": "configure", "dryRun": True}) == {
        "dryRun": True
    }
    assert client.request.call_args_list == [
        call("POST", "/api/projects/p/hdl/discover", body={"rtlPaths": ["rtl/alu.v"]}),
        call("GET", "/api/projects/p"),
        call("POST", "/api/projects/p/configure", body={"dryRun": True}),
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"frequencyMhz": 0},
        {"frequencyMhz": float("nan")},
        {"clockPort": "clk", "noClock": True},
        {"rtlFiles": ["../chip.v"]},
    ],
)
def test_invalid_config_precedes_writes(tmp_path, changes):
    runner = Mock()
    with pytest.raises(ValueError):
        project_configure(LocalProject(tmp_path, None), runner, {"action": "configure", **changes})
    runner.run.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_stage_only_diagnosis_retains_attribution_within_wire_budget(tmp_path):
    result = {
        "criticalPaths": [
            {
                "pathId": "p",
                "stages": [{"kind": "cell_arc", "incremental_delay_ns": 0.25} for _ in range(500)],
            }
        ]
    }
    (tmp_path / "home").mkdir()
    write_json(
        tmp_path / "home/flow.json",
        {"steps": [{"name": "sta", "state": "Success", "directory": "sta_ecc"}]},
    )
    analysis = tmp_path / "sta_ecc/analysis"
    analysis.mkdir(parents=True)
    write_json(analysis / "sta_timing_issues.json", {"issues": result["criticalPaths"]})
    enrich_diagnosis(result, Mock(), [], tmp_path, tmp_path / "ecc.toml")
    assert result["criticalPaths"] == [{"pathId": "p", "stageCount": 500}]
    assert result["staAttribution"][0]["cellDelayNs"] == 125
    assert result["staAttribution"][0]["logicLevels"] == 500


@pytest.mark.parametrize(
    "warning_step,owner",
    [
        ("pre_floorplan", "routing"),
        ("placement", "cts"),
        ("cts", "placement"),
        ("routing", "routing"),
        ("legalization", "timing_optimization"),
    ],
)
def test_enrich_diagnosis_attaches_qor_v5_triage_summary(tmp_path, warning_step, owner):
    home = tmp_path / "home"
    home.mkdir()
    write_json(
        home / "qor_report.json",
        {
            "schema_version": 3,
            "scoring_engine": "qor-v4",
            "feasibility": {
                "status": "PHYSICAL_FAIL",
                "verdict": "TIMING_FAIL",
                "failure_domain": "timing_only",
                "closure_gap": "Setup -0.024 ns (0 DRC, 0 LVS)",
                "gates": [],
            },
            "quality_potential_summary": {
                "score": 78.4,
                "status": "YELLOW",
                "profile": "balanced",
                "weights": {},
            },
            "pre_route_early_warning": {
                "triggered": True,
                "severity": "WATCH",
                "reasons": ["std_ut=0.86 exceeds watch_std_ut=0.846"],
                "recommended_action": "Reduce core_util or hold_margin",
                "rerun_from_step": warning_step,
            },
            "critical_path_anatomy": {
                "worst_corner": "MAX_125/Cworst",
                "slack_ns": -0.024,
                "logic_levels": 12,
                "buffer_count": 3,
                "cell_delay_pct": 0.72,
                "net_delay_pct": 0.28,
                "is_io_path": False,
                "bottleneck_class": "logic_dominated",
                "start_point": "u_alu/a_reg:Q",
                "end_point": "u_alu/y_reg:D",
            },
            "power": {
                "normalized_uw_per_mhz_kgate": 1.664,
                "advisory_band": "TYPICAL",
                "reference_kind": "pdk_normalized",
            },
            "prescriptions": [
                {
                    "priority_rank": 1,
                    "priority_tier": 4,
                    "root_cause_code": "setup.caused_by_hold_bloat",
                    "title": "Relax hold_margin to recover setup",
                    "rerun_from_step": owner,
                    "recommended_recipe": "timing_9t",
                    "param_patch": {"timing_opt.hold_margin": 0.05},
                    "expected_impact": "Fmax +5.45%",
                    "guardrails": ["Do not set hold_margin=0.0"],
                    "confidence": "HIGH",
                }
            ],
        },
    )
    result = {}
    enrich_diagnosis(result, Mock(), [], tmp_path, tmp_path / "ecc.toml")
    triage = result["qorTriage"]
    assert triage["verdict"] == "TIMING_FAIL"
    assert triage["failureDomain"] == "timing_only"
    assert triage["closureGap"] == "Setup -0.024 ns (0 DRC, 0 LVS)"
    assert triage["qualityPotentialScore"] == 78.4
    assert triage["preRouteEarlyWarning"]["severity"] == "WATCH"
    assert triage["preRouteEarlyWarning"]["advisoryOnly"] is True
    assert triage["preRouteEarlyWarning"]["rerunFromStep"] == warning_step
    assert triage["prescriptions"][0]["rerunFromStep"] == owner
    assert triage["criticalPathAnatomy"]["logicLevels"] == 12
    assert triage["powerAdvisory"]["advisoryBand"] == "TYPICAL"
    assert triage["prescriptions"][0]["paramPatch"] == {"timing_opt.hold_margin": 0.05}
