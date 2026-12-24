"""Read the same measured, unit-checked evidence for local diagnosis and tuning."""

import sys
from pathlib import Path

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary
from ecos_agent.security.path_guard import PathGuard, read_object

SNAPSHOT = "home/engineering-snapshot.json"

# A step can finish successfully with a failing quality gate. Conversely, results
# from an invalidated step must never count towards a new candidate's goals.
COMPLETE = {"success", "succeeded", "warning"}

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
    live = {
        row["step"]: "stale" if row.get("stale") else row["status"]
        for row in status
        if isinstance(row, dict) and row.get("step") and "status" in row
    }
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


def worst_ir_drop(report: Path) -> float | None:
    # iEMIR sorts ir.rpt by decreasing voltage drop / ground bounce (volts).
    # Only read a bounded header and the first complete data row.
    with open_binary(report) as stream:
        for _ in range(32):
            line = stream.readline(4096)
            if not line or len(line) == 4096:
                return None
            fields = line.split()
            if not fields or line.lstrip().startswith((b"#", b"Design")):
                continue
            try:
                actual, ideal = map(float, fields[:2])
            except ValueError:
                return None
            return number(1000 * abs(actual - ideal))
    return None


def _ir(snapshot: Arguments, steps: Arguments, metrics: Arguments, root: Path | None) -> None:
    if not available(steps, "emir"):
        return
    if root and "emir" in steps and "irDropMv" not in metrics:
        for row in snapshot.get("flow", {}).get("steps", []):
            if not isinstance(row, dict) or row.get("name") != "emir" or not row.get("directory"):
                continue
            report = PathGuard(root).resolve_unlinked(Path(row["directory"]) / "report/ir.rpt")
            if report.is_file() and (drop := worst_ir_drop(report)) is not None:
                metrics["irDropMv"] = drop
                metrics["irSource"] = "ir.rpt"
            break
    if "emir" not in steps and "irDropMv" not in metrics:
        return
    params = (snapshot.get("workspaceSpec") or {}).get("parameters") or {}
    if "synthetic" in str(params.get("emir.technology_file_path", "")).lower() or any(
        isinstance(row, dict)
        and row.get("id") == "quality.emir.technology"
        and row.get("state") == "warning"
        and "placeholder" in str(row.get("summary", "")).lower()
        for row in (snapshot.get("checklist") or {}).get("items", [])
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
            if unit != expected or not available(steps, owner):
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
            if step in ("placement", "timing_optimization") and available(steps, step):
                key = "placementUtilization" if step == "placement" else "timingOptUtilization"
                metrics[key] = value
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
            expected = "pass" if key == "postRouteLec" else 0
            checks[key] = None if measured is None else measured == expected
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
