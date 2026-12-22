"""Deterministic ICS55 9T exploration over reviewed, catalogued physical knobs."""

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.sessions.standalone.managed import select

_GRID = {
    "floorplan.core_util": ("pre_floorplan", (0.55, 0.5, 0.6, 0.45, 0.42, 0.65)),
    "placement:place.target_density": ("placement", (0.65, 0.6, 0.7, 0.55, 0.52, 0.75)),
    "timing_opt.hold_margin": ("timing_optimization", (0.05, 0.08, 0.1, 0.14, 0.16, 0.12)),
    "cts.skew_bound": ("cts", (0.06, 0.05, 0.08, 0.04, 0.07, 0.1)),
    "cts.max_fanout": ("cts", (16, 12, 24, 32, 8, 20)),
    "placement:place.cell_padding_sites": ("placement", (1, 2, 0)),
    "placement:place.routability_opt_flag": ("placement", (1, 0)),
    "placement:place.timing_objective_lane": ("placement", ("timing_slew_cap", "timing_only")),
    "synthesis.strategy": ("synthesis", ("DELAY 4", "AREA 2", "DELAY 6", "AREA 6")),
    "route.RT.-enable_timing": ("routing", ("1", "0")),
    "qor.profile": ("synthesis", ("balanced", "timing_critical", "area_optimized", "low_power")),
}


def _catalog_rows(catalog: object) -> dict[str, dict]:
    rows = {}
    if not isinstance(catalog, list):
        return rows
    for row in catalog:
        if not isinstance(row, dict) or not isinstance(param := row.get("param"), str):
            continue
        rows[param] = row
        if row.get("step_scoped") is True:
            steps = row.get("applies_to") or row.get("applies") or row.get("steps")
            if isinstance(steps, str):
                steps = steps.split(",")
            if isinstance(steps, (list, tuple)):
                for step in steps:
                    rows.setdefault(f"{step.strip()}:{param}", row)
    return rows


def _current_value(row: dict) -> object:
    current = row.get("value")
    if current is None:
        current = row.get("current_value")
    if isinstance(current, bool):
        if row.get("type") == "bool":
            return "true" if current else "false"
        return int(current)
    if isinstance(current, str):
        lower = current.strip().lower()
        if lower in {"true", "false"}:
            return lower
        try:
            return float(current)
        except ValueError:
            pass
    return current


def _within_constraints(row: dict, value: object) -> bool:
    choices_meta = row.get("choices")
    if isinstance(choices_meta, list) and choices_meta and value not in choices_meta:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        bounds = row.get("range")
        if isinstance(bounds, list) and len(bounds) >= 2:
            lower, upper = bounds[:2]
            if (lower is not None and value < lower) or (upper is not None and value > upper):
                return False
    return True


def plan_space(catalog: object, steps: dict, args: Arguments, diagnosis: object) -> list[dict]:
    start, end = args.get("from", "synthesis"), args.get("to", "sta")
    names = list(steps)
    if start not in names or end not in names or names.index(start) > names.index(end):
        raise ToolError("Requested tuning range is absent or reversed in the baseline flow")
    rows = _catalog_rows(catalog)
    keys = list(_GRID)
    categories = (
        {r.get("bottleneckCategory") for r in diagnosis.get("staAttribution", [])}
        if isinstance(diagnosis, dict)
        else set()
    )
    if args.get("objective") == "timing" or categories & {"clock_skew", "hold_violation"}:
        keys.reverse()
    elif "interconnect_dominated" in categories:
        keys.insert(0, keys.pop(1))
    choices = []
    max_len = max(len(values) for _, values in _GRID.values())
    for i in range(max_len):
        for key in keys:
            owner, values = _GRID[key]
            if i >= len(values):
                continue
            if key not in rows or owner not in names[names.index(start) : names.index(end) + 1]:
                continue
            value = values[i]
            if not _within_constraints(rows[key], value):
                continue
            if value != _current_value(rows[key]):
                choices.append({key: value})
    if not choices:
        raise ToolError("No supported ICS55 tuning parameters in the selected catalog and range")
    return choices


def proposals(session: Arguments) -> list[dict]:
    seen = [c["params"] for r in session["rounds"] for c in r["candidates"]]
    result = []
    for change in session["_choices"]:
        params = {**session["effectiveParams"], **change}
        if params not in seen and params not in result:
            result.append(params)
    return select(session, result, session["budget"]["candidatesPerRound"])


def assignments(params: Arguments) -> list[str]:
    if not params or any(
        key not in _GRID or value not in _GRID[key][1] for key, value in params.items()
    ):
        raise ToolError("Invalid tuning parameters")
    return [f"{key}={value}" for key, value in params.items()]
