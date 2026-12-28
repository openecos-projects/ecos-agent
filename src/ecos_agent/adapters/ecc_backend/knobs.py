"""Bound the local search to physical changes with a known owning step."""

from collections.abc import Collection

from ecos_agent.adapters.ecc_backend.quality import number
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments

AUTOMATIC_FLOOR = 0.40
INITIAL_UTILIZATION = 0.45
UTILIZATION_STEP = 0.05
EXCLUDED_RECOMMENDATIONS = {"route.RT.-enable_timing", "qor.profile"}

UTIL = "floorplan.core_util"
MODE = "floorplan.die_builder.mode"
DENSITY = "placement:place.target_density"
PADDING = "placement:place.cell_padding_sites"
ROUTABILITY = "placement:place.routability_opt_flag"
LANE = "placement:place.timing_objective_lane"
STRATEGY = "synthesis.strategy"
MARGIN = "timing_opt.hold_margin"
SKEW = "cts.skew_bound"
FANOUT = "cts.max_fanout"
_MARGIN_OWNERS = ("routing", "cts", "placement", "timing_optimization")

# The utilization choice is calculated from measured feedback, never a fixed sweep.
# A scoring profile and the unverified iRT enable_timing flag are not physical trials.
GRID = {
    UTIL: ("pre_floorplan", ()),
    DENSITY: ("placement", (0.65, 0.6, 0.7, 0.55, 0.52, 0.75)),
    MARGIN: (_MARGIN_OWNERS[0], (0.05, 0.08, 0.1, 0.14, 0.16, 0.12)),
    SKEW: ("cts", (0.06, 0.05, 0.08, 0.04, 0.07, 0.1)),
    FANOUT: ("cts", (16, 12, 24, 32, 8, 20)),
    PADDING: ("placement", (1, 2, 0)),
    ROUTABILITY: ("placement", (1, 0)),
    LANE: ("placement", ("timing_slew_cap", "timing_only")),
    STRATEGY: ("synthesis", ("DELAY 4", "AREA 2", "DELAY 6", "AREA 6")),
}


def allowed_owners(key: str) -> tuple[str, ...]:
    if key == MARGIN:
        return _MARGIN_OWNERS
    return (GRID[key][0],)


def owning_step(
    key: str, steps: Collection[str] | None = None, row: Arguments | None = None
) -> str | None:
    """Resolve a reviewed owner within the selected flow, rejecting unknown metadata."""
    owners = allowed_owners(key)
    if row is not None and "firstAffected" in row:
        first = row["firstAffected"]
        if first not in owners:
            return None
        if steps is None or first in steps:
            return first
        if first != "timing_optimization":
            return None
    if steps is None:
        return owners[0]
    if key == MARGIN and "timing_optimization" in steps:
        return "timing_optimization"
    return next((step for step in owners if step in steps), None)


def normalized(value: object) -> object:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lower() in ("true", "false"):
            return int(stripped.lower() == "true")
        try:
            return number(float(stripped))
        except ValueError:
            return stripped
    return value


def current(row: Arguments) -> object:
    for name in ("current_value", "value", "default"):
        if row.get(name) is not None:
            return normalized(row[name])
    return None


def within_constraints(
    row: Arguments, value: object, *, key: str, steps: Collection[str] | None = None
) -> bool:
    if owning_step(key, steps, row) is None:
        return False
    if "support" in row:
        support = row["support"]
        if (
            not isinstance(support, dict)
            or support.get("schemaVersion") != 1
            or support.get("catalogued") is not True
            or support.get("recommendable") is not True
            or support.get("native") not in ("supported", "unknown")
        ):
            return False
    if row.get("supported") is False or row.get("active") is False or row.get("locked") is True:
        return False
    if row.get("status") in ("unsupported", "inactive", "disabled", "locked", "stale"):
        return False
    choices = row.get("choices")
    if isinstance(choices, list) and choices and normalized(value) not in map(normalized, choices):
        return False
    bounds = row.get("range")
    if isinstance(bounds, list) and len(bounds) >= 2 and isinstance(value, (int, float)):
        for limit, direction in zip(bounds[:2], (1, -1), strict=True):
            if limit is None:
                continue
            bound = number(normalized(limit))
            if bound is None or direction * (value - bound) < 0:
                return False
    return True


def catalog_rows(catalog: object) -> dict[str, Arguments]:
    """An explicit step override always takes precedence over the shared default."""
    rows: dict[str, Arguments] = {}
    if not isinstance(catalog, list):
        return rows
    for row in catalog:
        if not isinstance(row, dict) or not isinstance(param := row.get("param"), str):
            continue
        if param in GRID or param == MODE:
            rows[param] = row
        if row.get("step_scoped") is True:
            steps = row.get("applies_to") or row.get("applies") or row.get("steps")
            if isinstance(steps, str):
                steps = steps.split(",")
            if isinstance(steps, (list, tuple)):
                for step in steps:
                    if isinstance(step, str) and (key := f"{step.strip()}:{param}") in GRID:
                        rows.setdefault(key, row)
    return rows


def catalog_for_session(
    catalog: object, parameters: Arguments, *, fresh_floorplan: bool = False
) -> list[Arguments]:
    """Freeze only the reviewed fields needed to reassess the next round."""
    result = []
    for key, row in catalog_rows(catalog).items():
        item = {
            k: row[k]
            for k in (
                "range",
                "choices",
                "status",
                "supported",
                "active",
                "locked",
                "firstAffected",
            )
            if k in row
        }
        if "support" in row:
            support = row["support"]
            item["support"] = {
                k: support[k]
                for k in ("schemaVersion", "catalogued", "native", "recommendable")
                if isinstance(support, dict) and k in support
            }
        value = parameters.get(key, current(row))
        if key == UTIL and fresh_floorplan and value is None:
            item["unconfigured"] = True
        result.append({"param": key, "value": value, **item})
    return result


def assignments(params: Arguments) -> list[str]:
    if not params:
        raise ToolError("Invalid tuning parameters")
    for key, value in params.items():
        if isinstance(value, bool):
            raise ToolError("Invalid tuning parameters")
        if key == UTIL:
            ratio = number(value)
            if ratio is None or not AUTOMATIC_FLOOR <= ratio <= 1 - UTILIZATION_STEP:
                raise ToolError("Invalid tuning utilization")
        elif key not in GRID or value not in GRID[key][1]:
            raise ToolError("Invalid tuning parameters")
    return [f"{key}={value}" for key, value in params.items()]
