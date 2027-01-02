"""Read the same measured, unit-checked evidence for local diagnosis and tuning."""

import sys
from contextlib import suppress
from pathlib import Path

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary
from ecos_agent.security.path_guard import PathGuard, read_object

SNAPSHOT = "home/engineering-snapshot.json"

# A step can finish successfully with a failing quality gate. Conversely, results
# from an invalidated step must never count towards a new candidate's goals.
COMPLETE = {"success", "succeeded", "warning"}

UTILIZATION_FIELDS = {
    "placement": "placementUtilization",
    "cts": "ctsUtilization",
    "routing": "routingUtilization",
    "timing_optimization": "timingOptUtilization",
}

# Canonical field, expected unit, conservative corner reduction, owning step.
_METRICS = {
    "synthesis_cell_count": ("cellCount", "count", max, "synthesis"),
    "die_area": ("dieAreaUm2", "um^2", max, "pre_floorplan"),
    "core_area": ("coreAreaUm2", "um^2", max, "pre_floorplan"),
    "place_congestion_egr_overflow_total": ("egrOverflow", "count", max, "placement"),
    "route_la_total_overflow": ("layerOverflow", "count", max, "routing"),
    "route_dr_total_violation_count": ("routeViolations", "count", max, "routing"),
    "drc_count": ("drcCount", "count", max, "drc"),
    "lvs_count": ("lvsCount", "count", max, "lvs"),
    "lvs_routing_short_count": ("routingShorts", "count", max, "lvs"),
    "lvs_routing_open_count": ("routingOpens", "count", max, "lvs"),
    "antenna_violation_count": ("antennaCount", "count", max, "antenna_check"),
    "sta_frequency_mhz": ("frequencyMhz", "MHz", min, "sta"),
    "sta_reg2reg_frequency_mhz": ("reg2regFrequencyMhz", "MHz", min, "sta"),
    "sta_setup_wns": ("setupWnsNs", "ns", min, "sta"),
    "sta_hold_wns": ("holdWnsNs", "ns", min, "sta"),
    "sta_setup_tns": ("setupTnsNs", "ns", min, "sta"),
    "sta_hold_tns": ("holdTnsNs", "ns", min, "sta"),
    "sta_setup_violation_count": ("setupNvp", "count", max, "sta"),
    "sta_hold_violation_count": ("holdNvp", "count", max, "sta"),
    "sta_corner_count": ("staCorners", "count", min, "sta"),
    "sta_expected_corner_count": ("expectedCorners", "count", max, "sta"),
    "sta_missing_corner_count": ("missingCorners", "count", max, "sta"),
    "sta_coverage_available_count": ("staCorners", "count", min, "sta"),
    "sta_coverage_expected_count": ("expectedCorners", "count", max, "sta"),
    "sta_coverage_missing_count": ("missingCorners", "count", max, "sta"),
    "sta_coverage_unparseable_count": ("unparseableCorners", "count", max, "sta"),
    "sta_max_transition_violation_count": ("transitionViolations", "count", max, "sta"),
    "sta_max_capacitance_violation_count": ("capacitanceViolations", "count", max, "sta"),
    "sta_max_fanout_violation_count": ("fanoutViolations", "count", max, "sta"),
    "emir_ir_drop": ("irDropMv", "mV", max, "emir"),
    "emir_ir_drop_ratio": ("worstVoltageDeviationRatio", "ratio", max, "emir"),
    "emir_vdd_worst_drop_ratio": ("vddDropRatio", "ratio", max, "emir"),
    "emir_vss_worst_bounce_ratio": ("vssBounceRatio", "ratio", max, "emir"),
    "emir_vdd_worst_drop_mv": ("vddDropMv", "mV", max, "emir"),
    "emir_vss_worst_bounce_mv": ("vssBounceMv", "mV", max, "emir"),
    "ir_drop_mv": ("irDropMv", "mV", max, "emir"),
    "power_total_uw": ("totalUw", "uW", max, "power_analysis"),
    "power_analysis_computed_total_uw": ("computedUw", "uW", max, "power_analysis"),
}


def number(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -sys.float_info.max <= value <= sys.float_info.max
    ):
        return float(value)
    return None


def read_snapshot(root: Path, workspace: str) -> Arguments:
    path = PathGuard(root).resolve_unlinked(SNAPSHOT)
    snapshot = read_object(path) if path.is_file() else {}
    if snapshot.get("workspaceId", workspace) != workspace:
        raise ToolError("Unexpected workspace in engineering snapshot")
    return snapshot


def step_states(snapshot: Arguments, status: object = None) -> Arguments:
    saved = {
        s["name"]: "stale" if s.get("stale") else s.get("state", "unknown")
        for s in snapshot.get("flow", {}).get("steps", [])
        if isinstance(s, dict) and isinstance(s.get("name"), str)
    }
    if isinstance(status, dict):
        status = status.get("steps")
    if not isinstance(status, list):
        return saved
    live = {}
    for row in status:
        if not isinstance(row, dict):
            continue
        step = row.get("step") or row.get("name") or row.get("stepId")
        state = row.get("status", row.get("state"))
        if isinstance(step, str) and (state is not None or row.get("stale")):
            live[step] = "stale" if row.get("stale") else state
    # Keep CLI flow order when the saved snapshot is partial. A stale flag or
    # unfinished step from either source invalidates the associated metrics.
    steps = {**live, **saved}
    for key, value in live.items():
        if str(value).lower() not in COMPLETE:
            steps[key] = value
    return steps


def available(steps: Arguments, step: str) -> bool:
    return step not in steps or str(steps[step]).lower() in COMPLETE


def _physical_checks(snapshot: Arguments, steps: Arguments, metrics: Arguments) -> None:
    for item in (snapshot.get("checklist") or {}).get("items", []):
        if not isinstance(item, dict) or not available(steps, item.get("step", "")):
            continue
        if item.get("id") == "artifact.post_route_lec.result" and available(
            steps, "post_route_lec"
        ):
            metrics["postRouteLec"] = item.get("state", "unknown")
        if item.get("blocked") is True and item.get("category") == "quality_gate":
            metrics.setdefault("blockedQualityGates", []).append(str(item.get("id", ""))[:120])


def _rail_measurements(report: Path) -> Arguments:
    """Stream every row. Ground normalization requires a measured supply voltage."""
    values: Arguments = {}
    nominal = None
    with open_binary(report) as stream:
        while line := stream.readline(4096):
            if len(line) == 4096:
                # Discard an oversized record including any numeric-looking continuations.
                while line and not line.endswith(b"\n"):
                    line = stream.readline(4096)
                continue
            try:
                actual, ideal = map(float, line.split()[:2])
            except ValueError:
                continue
            deviation = number(1000 * abs(actual - ideal))
            if deviation is None or ideal < 0:
                continue
            values["irDropMv"] = max(values.get("irDropMv", 0), round(deviation, 12))
            if ideal == 0:
                values["vssBounceMv"] = max(values.get("vssBounceMv", 0), round(deviation, 12))
            else:
                nominal = min(nominal, ideal) if nominal is not None else ideal
                drop = max(0.0, ideal - actual)
                values["vddDropMv"] = max(values.get("vddDropMv", 0), round(1000 * drop, 12))
                values["vddDropRatio"] = max(
                    values.get("vddDropRatio", 0), min(1, round(drop / ideal, 15))
                )
    if nominal is not None and "vssBounceMv" in values:
        values["vssBounceRatio"] = min(1, values["vssBounceMv"] / 1000 / nominal)
    return values


def worst_ir_drop(report: Path) -> float | None:
    """Return the legacy combined mV deviation for callers of the v1 reader."""
    return _rail_measurements(report).get("irDropMv")


def _ir(snapshot: Arguments, steps: Arguments, metrics: Arguments, root: Path | None) -> None:
    if not available(steps, "emir"):
        return
    feature: Arguments = {}
    if root and "emir" in steps:
        guard = PathGuard(root)
        for row in snapshot.get("flow", {}).get("steps", []):
            if not isinstance(row, dict) or row.get("name") != "emir" or not row.get("directory"):
                continue
            directory = guard.resolve_unlinked(row["directory"])
            with suppress(OSError, ValueError):
                report = guard.resolve_unlinked(directory / "report/ir.rpt")
                for key, value in _rail_measurements(report).items():
                    if key not in metrics:
                        metrics[key] = value
                        metrics["irSource"] = "ir.rpt"
            with suppress(OSError, ValueError):
                data = read_object(guard.resolve_unlinked(directory / "feature/emir.step.json"))
                if isinstance(data.get("emir"), dict):
                    feature = data["emir"]
            break
    for combined, rails in (
        ("irDropMv", ("vddDropMv", "vssBounceMv")),
        ("worstVoltageDeviationRatio", ("vddDropRatio", "vssBounceRatio")),
    ):
        if measured := [metrics[k] for k in (*rails, combined) if k in metrics]:
            metrics[combined] = max(measured)
    if "emir" not in steps and not {"irDropMv", "worstVoltageDeviationRatio"} & metrics.keys():
        return
    supply = feature.get("supply_coverage")
    if not isinstance(supply, dict):
        supply = {}
    percent = number(supply.get("coverage_percent"))
    coverage = (
        percent / 100 if percent is not None else number(feature.get("supply_power_coverage"))
    )
    if (
        feature.get("exploratory")
        or supply.get("allow_unmapped_pg_pins")
        or (coverage is not None and coverage < 0.95)
    ):
        metrics["irModel"] = "exploratory"
    params = (snapshot.get("workspaceSpec") or {}).get("parameters") or {}
    if (
        feature.get("technology_is_synthetic")
        or "synthetic" in str(params.get("emir.technology_file_path", "")).lower()
        or any(
            isinstance(row, dict)
            and row.get("id") == "quality.emir.technology"
            and (
                row.get("state") == "warning"
                or "placeholder" in str(row.get("summary", "")).lower()
            )
            for row in (snapshot.get("checklist") or {}).get("items", [])
        )
    ):
        metrics["irModel"] = "synthetic"


def measurements(snapshot: Arguments, steps: Arguments, *, root: Path | None = None) -> Arguments:
    metrics: Arguments = {}
    components: dict[tuple[str, str], dict[str, float]] = {}
    for row in snapshot.get("metrics", (snapshot.get("qorAssessment") or {}).get("metrics", [])):
        if not isinstance(row, dict) or row.get("stale"):
            continue
        value = number(row.get("value"))
        metric = row.get("id")
        unit = row.get("unit")
        if value is None or not isinstance(metric, str):
            continue
        if unit == "count" and (value < 0 or not value.is_integer()):
            continue
        if metric in _METRICS:
            key, expected, reduce, owner = _METRICS[metric]
            if unit != expected or not available(steps, owner) or (owner == "emir" and value < 0):
                continue
            if key in metrics and reduce(metrics[key], value) == metrics[key]:
                continue
            metrics[key] = int(value) if unit == "count" else value
            if key in ("setupWnsNs", "holdWnsNs"):
                corner = key.removesuffix("WnsNs") + "Corner"
                metrics.pop(corner, None)
                if isinstance(row.get("corner"), str):
                    metrics[corner] = row["corner"][:96]
        elif metric == "effective_std_cell_utilization" and unit == "ratio":
            step = row.get("scope")
            if isinstance(step, str) and step in UTILIZATION_FIELDS and available(steps, step):
                metrics[UTILIZATION_FIELDS[step]] = value
        elif unit == "uW":
            for stage in ("power_analysis", "synthesis"):
                component = metric.removeprefix(stage + "_").removeprefix("power_")
                if metric.startswith(stage + "_") and component in {"dynamic_uw", "leakage_uw"}:
                    components.setdefault((stage, row.get("corner") or ""), {})[component] = value
    if available(steps, "power_analysis"):
        power = (snapshot.get("qorSnapshotExtension") or {}).get("power") or {}
        total = metrics.pop("computedUw", metrics.pop("totalUw", number(power.get("totalUw"))))
        if total is None:
            for stage in ("power_analysis", "synthesis"):
                if stage == "synthesis" and (
                    "power_analysis" in steps or not available(steps, stage)
                ):
                    continue
                totals = [
                    sum(v.values())
                    for (s, _), v in components.items()
                    if s == stage and len(v) == 2
                ]
                if totals:
                    total = max(totals)
                    metrics["powerSource"] = stage
                    break
        if total is not None and total >= 0:
            metrics["powerMw"] = total / 1000
    _physical_checks(snapshot, steps, metrics)
    _ir(snapshot, steps, metrics, root)
    return metrics


def required_checks(prefix: list[str]) -> list[str]:
    required = []
    if "sta" in prefix and ("drc" in prefix or "lvs" in prefix):
        required.append("coverage")
    for stage, check in (
        ("lvs", "lvsCount"),
        ("post_route_lec", "postRouteLec"),
        ("antenna_check", "antennaCount"),
    ):
        if stage in prefix:
            required.append(check)
    return required


def physical_checks(metrics: Arguments, required: list[str]) -> Arguments:
    checks: Arguments = {}
    for key in ("lvsCount", "postRouteLec", "antennaCount"):
        if key in required or key in metrics:
            measured = metrics.get(key)
            if key == "postRouteLec":
                checks[key] = (
                    None if measured in (None, "unknown") else measured in ("pass", "waived")
                )
            else:
                checks[key] = None if measured is None else measured == 0
    for key in ("setupNvp", "holdNvp", "setupTnsNs", "holdTnsNs"):
        if key in metrics:
            checks[key] = metrics[key] == 0
    for key in ("dieAreaUm2", "powerMw"):
        if key in required:
            checks[key] = True if key in metrics else None
    coverage = ("staCorners", "expectedCorners", "missingCorners")
    if "coverage" in required or any(k in metrics for k in (*coverage, "unparseableCorners")):
        checks["coverage"] = None
        if all(k in metrics for k in coverage):
            checks["coverage"] = (
                metrics["staCorners"] == metrics["expectedCorners"] > 0
                and metrics["missingCorners"] == 0
                and metrics.get("unparseableCorners", 0) == 0
            )
    if metrics.get("blockedQualityGates"):
        checks["qualityGates"] = False
    return checks
