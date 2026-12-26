"""Compare physical QoR in canonical units using committed workspace evidence."""

from pathlib import Path

from ecos_agent.adapters.ecc_backend.quality import (
    COMPLETE,
    measurements,
    physical_checks,
    read_snapshot,
    step_states,
)
from ecos_agent.adapters.ecc_backend.sta import corner_progress
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.path_guard import PathGuard
from ecos_agent.sessions.standalone.contract import TARGETS


def progress(steps: Arguments, first: str, last: str, workspace: Path | None = None) -> Arguments:
    names = list(steps)
    if first not in names or last not in names:
        return {}
    scope = names[names.index(first) : names.index(last) + 1]
    done = [name for name in scope if str(steps[name]).lower() in COMPLETE | {"skipped"}]
    corners = {}
    if (
        workspace
        and "sta" in scope
        and str(steps["sta"]).lower() in ("ongoing", "running", "unstart")
    ):
        corners = corner_progress(workspace)
    return {
        **corners,
        "completedSteps": len(done),
        "totalSteps": len(scope),
        "lastCompletedStep": done[-1] if done else None,
        "firstPendingStep": next((name for name in scope if name not in done), None),
    }


def evidence(
    project: LocalProject,
    workspace: str,
    through: str | None = None,
) -> tuple[Arguments, Arguments, int | None]:
    root = PathGuard(project.path).resolve_unlinked(project.workspace(workspace))
    snapshot = read_snapshot(root, workspace)
    return snapshot_evidence(root, snapshot, through=through)


def snapshot_evidence(
    root: Path, snapshot: Arguments, status: object = None, *, through: str | None = None
) -> tuple[Arguments, Arguments, int | None]:
    steps = step_states(snapshot, status)
    # Do not compare baseline power, IR, timing or signoff data to a candidate
    # whose requested evaluation ends before those steps.
    scope = steps.copy()
    if through is not None and through in steps:
        for stage in list(steps)[list(steps).index(through) + 1 :]:
            scope[stage] = "outside_range"
    return measurements(snapshot, scope, root=root), steps, snapshot.get("workspaceRevision")


def goal_check(
    metrics: Arguments, targets: Arguments, required: list[str] | None = None
) -> Arguments:
    checks = {}
    for key, target in targets.items():
        actual = metrics.get(TARGETS[key])
        checks[key] = (
            None
            if actual is None
            else (actual <= target if key.startswith("max") else actual >= target)
        )
    gates = physical_checks(metrics, required or [])
    result: Arguments = {
        "satisfied": all(v is True for v in (*checks.values(), *gates.values())),
        "checks": checks,
    }
    if gates:
        result["physicalChecks"] = gates
    # A session target may pass while an engineering review is still needed.
    advisories = {
        key: metrics[key]
        for key in ("transitionViolations", "capacitanceViolations", "fanoutViolations")
        if metrics.get(key, 0) > 0
    }
    if metrics.get("irModel") in ("synthetic", "exploratory"):
        advisories["irModel"] = metrics["irModel"]
    if advisories:
        result["advisories"] = advisories
    return result


def physical_violations(metrics: Arguments) -> int:
    return sum(metrics.get(k, 0) for k in ("lvsCount", "drcCount", "antennaCount"))


def rank(
    metrics: Arguments, targets: Arguments, objective: str, required: list[str] | None = None
) -> tuple:
    check = goal_check(metrics, targets, required)
    checks = check["checks"]
    gates = check.get("physicalChecks", {})
    # Prefer measured goal attainment, then relative shortfall, then objective.
    loss = sum(
        abs(metrics[TARGETS[k]] - targets[k]) / max(1, abs(targets[k]))
        for k, passed in checks.items()
        if passed is False
    )
    ordering = {
        "balanced": ("drcCount", "setupWnsNs", "holdWnsNs", "dieAreaUm2", "powerMw"),
        "timing": ("setupWnsNs", "holdWnsNs", "frequencyMhz"),
        "area": ("dieAreaUm2",),
        "power": ("powerMw",),
    }
    return (
        not check["satisfied"],
        sum(v is None for v in (*checks.values(), *gates.values())),
        physical_violations(metrics),
        sum(v is False for v in checks.values()),
        loss,
        sum(metrics.get(k, 0) for k in ("setupNvp", "holdNvp")),
        -sum(metrics.get(k, 0) for k in ("setupTnsNs", "holdTnsNs")),
        *(
            metrics[k] * (-1 if k in {"frequencyMhz", "setupWnsNs", "holdWnsNs"} else 1)
            if k in metrics
            else float("inf")
            for k in ordering[objective]
        ),
    )
