import pytest
from ecc_fixture import write_json

from ecos_agent.adapters.ecc_backend.quality import measurements
from ecos_agent.contracts.catalog import TOOLS
from ecos_agent.core.errors import ToolError
from ecos_agent.sessions.standalone.contract import IR_TARGETS
from ecos_agent.sessions.standalone.evidence import goal_check
from ecos_agent.sessions.standalone.goals import resolve_goals
from ecos_agent.sessions.standalone.strategy import focus

STEPS = dict.fromkeys(("synthesis", "sta", "emir"), "Success")


@pytest.mark.parametrize(("key", "metric"), IR_TARGETS.items())
def test_rail_targets_are_measurable_only_through_emir(key, metric):
    schema = TOOLS["ecc_tune_session"].input_schema["properties"]["targets"]
    assert schema["properties"][key] == {"type": "number"}
    targets = {key: 0.02}
    assert resolve_goals({"specTargets": targets}, STEPS, {})[1][-1] == "emir"
    with pytest.raises(ToolError, match="cannot measure emir"):
        resolve_goals({}, STEPS, {"targets": targets, "to": "sta"})
    assert goal_check({metric: 0.02}, targets)["satisfied"]
    assert not goal_check({metric: 0.03}, targets)["satisfied"]
    assert focus({metric: 0.03}, "balanced", targets, []) == "ir_drop"


def test_ratio_only_never_invents_voltage():
    data = {
        "metrics": [
            {"id": "emir_ir_drop_ratio", "unit": "ratio", "value": 0.08},
            {"id": "emir_vss_worst_bounce_ratio", "unit": "ratio", "value": 0.08},
            {"id": "emir_vdd_worst_drop_ratio", "unit": "ratio", "value": 0.02},
            {"id": "emir_vdd_worst_drop_ratio", "unit": "ratio", "value": 0.01},
            {"id": "emir_ir_drop_ratio", "unit": "ratio", "value": 0.9, "stale": True},
            {"id": "emir_ir_drop_ratio", "unit": "mV", "value": 200},
        ]
    }
    metrics = measurements(data, STEPS)
    assert metrics == dict(worstVoltageDeviationRatio=0.08, vssBounceRatio=0.08, vddDropRatio=0.02)
    assert goal_check(metrics, {"maxIrDropMv": 100})["checks"]["maxIrDropMv"] is None
    assert not measurements(data, {"emir": "stale"})


@pytest.mark.parametrize(
    "feature",
    [
        {"exploratory": True},
        {"supply_coverage": {"allow_unmapped_pg_pins": True}},
        {"supply_coverage": {"coverage_percent": 80}},
        {"technology_is_synthetic": True},
    ],
)
def test_mixed_rails_scan_all_rows_and_preserve_model_advisories(tmp_path, feature):
    report = tmp_path / "emir/report/ir.rpt"
    report.parent.mkdir(parents=True)
    report.write_text(
        "0.08 0 VSS xyz\n0.98 1 VDD xyz\n"
        + "# header\n" * 50
        + "not a row\n0.76 0.8 VDD2 xyz\n-0.09 0 VSS2 xyz\n"
    )
    detail = tmp_path / "emir/feature/emir.step.json"
    detail.parent.mkdir()
    write_json(detail, {"emir": feature})
    data = {"flow": {"steps": [{"name": "emir", "state": "Success", "directory": "emir"}]}}
    metrics = measurements(data, STEPS, root=tmp_path)
    assert metrics["irDropMv"] == metrics["vssBounceMv"] == 90
    assert metrics["vddDropMv"] == 40 and metrics["vddDropRatio"] == 0.05
    assert (
        metrics["worstVoltageDeviationRatio"] == metrics["vssBounceRatio"] == pytest.approx(0.1125)
    )
    assert not goal_check(metrics, {"maxIrDropMv": 80})["satisfied"]
    check = goal_check(metrics, {"maxVddDropMv": 40, "maxIrDropMv": 90})
    assert check["satisfied"]
    model = "synthetic" if "technology_is_synthetic" in feature else "exploratory"
    assert check["advisories"]["irModel"] == model
