"""Resolve measurable targets and physical checks for the requested flow prefix."""

from ecos_agent.adapters.ecc_backend.quality import number, required_checks
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.sessions.standalone.contract import IR_TARGETS, TARGETS
from ecos_agent.sessions.standalone.planner import flow_range


def resolve_goals(
    manifest: Arguments, steps: Arguments, args: Arguments
) -> tuple[Arguments, list[str], list[str]]:
    targets = {
        k: v
        for k, v in (manifest.get("specTargets") or {}).items()
        if k in TARGETS and number(v) is not None
    }
    targets.update(args.get("targets", {}))
    if any(number(value) is None for value in targets.values()):
        raise ToolError("Tuning targets must be finite numbers")
    objective = args.get("objective", "balanced")
    needed = []
    if "maxPowerMw" in targets or objective == "power":
        needed.append("power_analysis")
    if IR_TARGETS.keys() & targets.keys():
        needed.append("emir")
    names = list(steps)
    end = args.get("to", "sta")
    for stage in needed:
        if stage not in names or end not in names:
            raise ToolError(f"This tuning goal requires the {stage} step")
        if names.index(end) < names.index(stage):
            if "to" in args:
                raise ToolError(f"The explicit tuning range cannot measure {stage}")
            end = stage
    selected = flow_range(steps, {**args, "to": end})
    prefix = names[: names.index(end) + 1]
    required = required_checks(prefix)
    # Keep the default timing and DRC checks on physical flows, even for
    # requests that supply only an area, power, or frequency target.
    if "sta" in prefix and ("drc" in prefix or "lvs" in prefix or not targets):
        targets.setdefault("minSetupWnsNs", 0)
        targets.setdefault("minHoldWnsNs", 0)
    if "drc" in prefix:
        targets.setdefault("maxDrcCount", 0)
    if objective == "area":
        required.append("dieAreaUm2")
    if objective == "power":
        required.append("powerMw")
    if not targets and not required:
        raise ToolError("Supply a measurable target for this tuning range")
    for key in targets:
        owner = {
            "maxDieAreaUm2": "pre_floorplan",
            "maxPowerMw": "power_analysis",
            **dict.fromkeys(IR_TARGETS, "emir"),
            "maxDrcCount": "drc",
        }.get(key, "sta")
        if owner not in prefix:
            raise ToolError(f"Tuning target {key} requires the {owner} step")
    return targets, selected, required


def downstream_steps(snapshot: Arguments, steps: Arguments, selected: list[str]) -> set[str]:
    """Follow producer edges, falling back to the full prefix on legacy flows."""
    names = list(steps)
    flow = snapshot.get("flow", {})
    topology = flow.get("topology", {}).get("steps", {})
    required = set(selected)
    if not all(name in topology for name in selected):
        required.update(names[: names.index(selected[-1]) + 1])
    dependencies = {
        row["name"]: row.get("depends_on", row.get("dependencies", []))
        for row in snapshot.get("flow", {}).get("steps", [])
        if isinstance(row, dict) and isinstance(row.get("name"), str)
    }
    pending = list(required)
    while pending:
        name = pending.pop()
        node = topology.get(name, {})
        deps = dependencies.get(name, [])
        sources = [node.get("design_source"), *node.get("needs", {}).values()]
        if isinstance(deps, list):
            sources.extend(deps)
        for dep in sources:
            if isinstance(dep, str) and dep not in required:
                required.add(dep)
                pending.append(dep)
    return set(names) - required
