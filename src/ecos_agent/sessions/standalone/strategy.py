"""Select one physical hypothesis at a time from measured ICS55 evidence."""

from ecos_agent.adapters.ecc_backend.knobs import (
    AUTOMATIC_FLOOR,
    DENSITY,
    FANOUT,
    GRID,
    INITIAL_UTILIZATION,
    LANE,
    MARGIN,
    MODE,
    PADDING,
    ROUTABILITY,
    SKEW,
    STRATEGY,
    UTIL,
    UTILIZATION_STEP,
    current,
)
from ecos_agent.adapters.ecc_backend.quality import number, physical_checks
from ecos_agent.core.models import Arguments
from ecos_agent.sessions.standalone.contract import IR_TARGETS


def focus(metrics: Arguments, objective: str, targets: Arguments, categories: list[str]) -> str:
    gates = physical_checks(metrics, [])
    if gates.get("postRouteLec") is False:
        return "equivalence_failed"
    if "coverage" in gates and gates["coverage"] is not True:
        return "incomplete_coverage"
    # Corroborate early overflow with post-route, DRC and LVS observations.
    # Neither a saturated early warning nor an isolated DRC proves a need for more area.
    if "layerOverflow" in metrics:
        if metrics["layerOverflow"] > 0 and metrics.get("drcCount", 0) > 1:
            return "routing_congestion"
    elif (
        metrics.get("egrOverflow", 0) > 0
        and metrics.get("routeViolations", 0) > 1
        and metrics.get("drcCount", 0) > 1
        and metrics.get("lvsCount", 0) > 1
        and metrics.get("routingShorts", 0) > 1
    ):
        return "routing_congestion"
    if any(metrics.get(k, 0) > 0 for k in ("drcCount", "lvsCount", "antennaCount")):
        return "physical_violations"
    hold = (
        metrics.get("holdWnsNs", 0) < targets.get("minHoldWnsNs", 0)
        or metrics.get("holdNvp", 0) > 0
    )
    setup = (
        metrics.get("setupWnsNs", 0) < targets.get("minSetupWnsNs", 0)
        or metrics.get("setupNvp", 0) > 0
        or metrics.get("frequencyMhz", 0) < targets.get("targetFrequencyMhz", 0)
    )
    if hold:
        return "setup_and_hold" if setup else "hold"
    if setup or objective == "timing":
        if "clock_skew" in categories:
            return "clock_skew"
        if "interconnect_dominated" in categories:
            return "interconnect"
        return "setup"
    if metrics.get("dieAreaUm2", 0) > targets.get("maxDieAreaUm2", float("inf")):
        return "area"
    if metrics.get("powerMw", 0) > targets.get("maxPowerMw", float("inf")):
        return "power"
    if any(
        key in targets and field in metrics and metrics[field] > targets[key]
        for key, field in IR_TARGETS.items()
    ):
        return "ir_drop"
    return objective


_ORDER = {
    "equivalence_failed": [],
    "incomplete_coverage": [],
    "ir_drop": [],
    "routing_congestion": [UTIL, ROUTABILITY, PADDING, DENSITY, STRATEGY],
    "physical_violations": [ROUTABILITY, PADDING, DENSITY],
    "setup_and_hold": [STRATEGY, MARGIN, SKEW, LANE, FANOUT, DENSITY],
    "hold": [MARGIN, SKEW, FANOUT, LANE, DENSITY],
    "clock_skew": [SKEW, FANOUT, LANE, STRATEGY, DENSITY],
    "interconnect": [LANE, DENSITY, FANOUT, STRATEGY, SKEW],
    "setup": [STRATEGY, LANE, SKEW, FANOUT, DENSITY, MARGIN],
    "area": [STRATEGY, PADDING, FANOUT],
    "power": [FANOUT, STRATEGY, SKEW],
    "balanced": list(GRID),
}


def utilization_policy(
    rows: dict[str, Arguments], metrics: Arguments, targets: Arguments, reason: str
) -> Arguments:
    util = number(current(rows.get(UTIL, {})))
    mode = current(rows.get(MODE, {}))
    result: Arguments = {"current": util, "action": "preserve"}
    if mode != "die_util":
        return {**result, "reason": "fixed_or_unknown_floorplan"}
    if (
        util is None
        and rows.get(UTIL, {}).get("unconfigured")
        and "dieAreaUm2" not in metrics
        and "maxDieAreaUm2" not in targets
    ):
        return {
            **result,
            "action": "initialize",
            "next": INITIAL_UTILIZATION,
            "reason": "fresh_floorplan",
        }
    if util is None or not 0 < util <= 1:
        return {**result, "reason": "unknown_utilization"}
    if reason != "routing_congestion":
        return {**result, "reason": "insufficient_congestion_evidence"}
    if util <= AUTOMATIC_FLOOR:
        return {**result, "reason": "automatic_floor"}
    proposed = max(AUTOMATIC_FLOOR, round(util - UTILIZATION_STEP, 8))
    if "maxDieAreaUm2" in targets:
        die, core = metrics.get("dieAreaUm2"), metrics.get("coreAreaUm2")
        # Use current measured geometry, not the placement-density target or
        # a second inflation factor. The worker checks the actual floorplan.
        if not die or not core or die + core * (util / proposed - 1) > targets["maxDieAreaUm2"]:
            return {**result, "reason": "area_budget"}
    return {**result, "action": "try_lower", "next": proposed, "reason": reason}


def preferences(
    rows: dict[str, Arguments], metrics: Arguments, targets: Arguments, reason: str
) -> dict[str, tuple]:
    if reason == "area" and current(rows.get(MODE, {})) == "die_size":
        return {}
    result = {key: GRID[key][1] for key in _ORDER[reason]}
    if UTIL in result:
        policy = utilization_policy(rows, metrics, targets, reason)
        result[UTIL] = (policy["next"],) if "next" in policy else ()
    if reason == "balanced":
        return result
    if STRATEGY in result:
        result[STRATEGY] = (
            ("AREA 2", "AREA 6")
            if reason in ("area", "power", "routing_congestion")
            else ("DELAY 6", "DELAY 4")
        )
    if MARGIN in result:
        margin = number(current(rows.get(MARGIN, {})))
        if margin is not None and reason in ("hold", "setup_and_hold"):
            result[MARGIN] = tuple(sorted(v for v in result[MARGIN] if v > margin))
        elif margin is not None and reason == "setup":
            spare = metrics.get("holdWnsNs", 0) - targets.get("minHoldWnsNs", 0)
            result[MARGIN] = tuple(
                sorted((v for v in result[MARGIN] if 0 < margin - v < spare), reverse=True)
            )
        else:
            result[MARGIN] = ()
    if DENSITY in result:
        lower = max(
            metrics.get("placementUtilization", 0), number(current(rows.get(UTIL, {}))) or 0
        )
        result[DENSITY] = tuple(v for v in result[DENSITY] if v >= lower)
    if ROUTABILITY in result:
        result[ROUTABILITY] = (1,)
    if PADDING in result:
        padding = number(current(rows.get(PADDING, {})))
        if padding is not None:
            result[PADDING] = tuple(
                v for v in result[PADDING] if (v < padding if reason == "area" else v > padding)
            )
    return result
