"""Deterministic, evidence-directed local proposals over reviewed physical knobs."""

from ecos_agent.adapters.ecc_backend.knobs import (
    GRID,
    UTIL,
    catalog_rows,
    current,
    normalized,
    within_constraints,
)
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.sessions.standalone.managed import select
from ecos_agent.sessions.standalone.strategy import focus, preferences, utilization_policy


def flow_range(steps: dict, args: Arguments) -> list[str]:
    start, end = args.get("from", "synthesis"), args.get("to", "sta")
    names = list(steps)
    if start not in names or end not in names or names.index(start) > names.index(end):
        raise ToolError("Requested tuning range is absent or reversed in the baseline flow")
    return names[names.index(start) : names.index(end) + 1]


def categories(diagnosis: object) -> list[str]:
    if not isinstance(diagnosis, dict):
        return []
    return [
        r["bottleneckCategory"]
        for r in diagnosis.get("staAttribution", [])
        if isinstance(r, dict) and isinstance(r.get("bottleneckCategory"), str)
    ][:5]


def blocker(diagnosis: object) -> Arguments:
    """Distinguish environment and safety stops from repairable quality gates."""
    if not isinstance(diagnosis, dict):
        return {}
    circuit = diagnosis.get("circuitBreaker")
    if isinstance(circuit, dict) and circuit.get("halted"):
        return {"stopReason": "circuit_breaker", "circuitBreaker": circuit}
    preflight = diagnosis.get("preflight")
    if isinstance(preflight, dict) and preflight.get("status") in ("failed", "blocked"):
        return {
            "stopReason": "preflight_blocked",
            "lastFailure": {
                "code": "preflight_blocked",
                "failedStep": preflight.get("earliest_blocked_step"),
                "hint": "Resolve the ECC preflight failure before tuning physical parameters.",
            },
        }
    return {}


def active_stages(selected: list[str], steps: Arguments) -> list[str]:
    return [
        name for name in selected if str(steps.get(name)).lower() not in ("skipped", "disabled")
    ]


def _options(
    rows: dict[str, Arguments],
    steps: list[str],
    reason: str,
    metrics: Arguments,
    targets: Arguments,
) -> list[dict]:
    values = preferences(rows, metrics, targets, reason)
    choices = []
    for index in range(max(map(len, values.values()), default=0)):
        for key, candidates in values.items():
            if key not in rows or GRID[key][0] not in steps or index >= len(candidates):
                continue
            value = candidates[index]
            if normalized(value) != current(rows[key]) and within_constraints(
                rows[key], value, key=key
            ):
                choices.append({key: value})
    return choices


def plan_space(catalog: object, steps: dict, args: Arguments, diagnosis: object) -> list[dict]:
    metrics = diagnosis.get("metrics", {}) if isinstance(diagnosis, dict) else {}
    targets = args.get("targets", {})
    reason = focus(metrics, args.get("objective", "balanced"), targets, categories(diagnosis))
    selected = active_stages(flow_range(steps, args), steps)
    choices = _options(catalog_rows(catalog), selected, reason, metrics, targets)
    if not choices:
        raise ToolError(
            "No supported physical changes for the measured problem in the selected range"
        )
    return choices


def proposals(session: Arguments) -> list[dict]:
    seen = [c["params"] for r in session["rounds"] for c in r["candidates"]]
    base = catalog_rows(session.get("_catalog"))
    best = session["effectiveParams"]
    if "_catalog" in session:
        # Every new candidate forks the unchanged baseline. Reevaluate the next
        # delta from the best measured candidate, retaining its other deltas.
        rows = {k: {**v, "value": best[k]} if k in best else v for k, v in base.items()}
        metrics, targets = session["bestMetrics"], session["targets"]
        reason = focus(metrics, session["objective"], targets, session.get("_categories", []))
        changes = _options(rows, session["_range"], reason, metrics, targets)
        policy = utilization_policy(rows, metrics, targets, reason)
        if "next" in policy and not any(UTIL in c for c in changes):
            policy = {
                "current": policy["current"],
                "action": "preserve",
                "reason": "range_or_catalog",
            }
        session["decision"] = {
            "focus": reason,
            "referenceWorkspaceId": session.get("bestCandidateWorkspaceId")
            or session.get("workspaceId"),
            "coreUtilization": policy,
        }
    else:
        # A v1 receipt may predate the frozen catalog.
        changes = [r for r in session["_choices"] if all(k in GRID and k != UTIL for k in r)]
    result = []
    for change in changes:
        params = {**best, **change}
        for key in change:
            if key in base and normalized(params[key]) == current(base[key]):
                params.pop(key)
        if params and params != best and params not in seen and params not in result:
            result.append(params)
    selected = select(session, result, session["budget"]["candidatesPerRound"]) if result else []
    if "_catalog" in session:
        decision = session["decision"]
        policy = decision["coreUtilization"]
        prior = {key: current(item) for key, item in base.items()}
        prior.update(best)
        changed = {
            k
            for params in selected
            for k in set(best) | set(params)
            if params.get(k) != best.get(k)
        }
        decision["currentValues"] = {key: prior.get(key) for key in sorted(changed)}
        if "next" in policy and UTIL not in changed:
            options = any(p.get(UTIL) == policy["next"] for p in result)
            decision["coreUtilization"] = {
                "current": policy["current"],
                "action": "preserve",
                "reason": "not_selected" if options else "already_tried",
            }
    return selected
