"""Validate reviewed proposals with ECC's optional read-only project reports."""

import re
import time

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.knobs import (
    assignments,
    catalog_rows,
    current,
    normalized,
    owning_step,
)
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.project import LocalProject
from ecos_agent.sessions.standalone.comparison import verify_candidate
from ecos_agent.sessions.standalone.runtime_identity import verify_runtime


def _report(
    runner: EccSubprocessRunner,
    project: LocalProject,
    state: Arguments,
    workspace: str,
    revision: int | None,
    options: list[str],
) -> Arguments:
    limit = min(runner.timeout, 60)
    if "maxWallSec" in state["budget"]:
        limit = max(1, min(limit, state["_started"] + state["budget"]["maxWallSec"] - time.time()))
    raw = runner.run(
        "report", "tuning", *project.cli_args(workspace), *options, "--json", timeout=limit
    )
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        quality = raw[0].get("quality")
        if (
            isinstance(quality, dict)
            and quality.get("schemaVersion") == 1
            and quality.get("workspaceId") == workspace
            and revision is not None
            and quality.get("workspaceRevision") == revision
        ):
            return quality
    return {}


def _preview_matches(
    report: Arguments,
    rows: dict[str, Arguments],
    params: Arguments,
    owners: dict[str, str],
    first: str,
) -> bool:
    parameters = report.get("parameters")
    data = parameters.get("preview") if isinstance(parameters, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("valid") is not True
        or data.get("errors") != []
        or data.get("firstAffected") != first
    ):
        return False
    changes = data.get("changes")
    if not isinstance(changes, list) or len(changes) != len(params):
        return False
    seen = set()
    for entry in changes:
        if not isinstance(entry, dict):
            return False
        key = entry.get("key")
        if not isinstance(key, str) or key not in params or key in seen:
            return False
        if (
            entry.get("changed") is not True
            or entry.get("firstAffected") != owners[key]
            or normalized(entry.get("after")) != normalized(params[key])
            or normalized(entry.get("before")) != current(rows[key])
        ):
            return False
        seen.add(key)
    return True


def _preview_failure(state: Arguments, params: Arguments, reason: str) -> bool:
    code = "parameter_preview_failed"
    failure = {
        "code": code,
        "phase": "before_fork",
        "params": params,
        "reason": reason,
        "hint": "Check ecc report tuning --set on the baseline for this change and rerun range.",
    }
    state.update(status="failed", stopReason=code, lastFailure=failure)
    return False


def preview(
    runner: EccSubprocessRunner,
    project: LocalProject,
    state: Arguments,
    candidate: Arguments,
) -> bool:
    """Preview actual deltas against the original fork source, including prior changes."""
    rows = catalog_rows(state.get("_catalog"))
    params = candidate["params"]
    if not rows:
        return True
    options = [f"--set={pair}" for pair in assignments(params)]
    steps = state["_range"]
    owners = {}
    for key in params:
        owner = owning_step(key, steps, rows.get(key))
        if owner is None:
            return _preview_failure(state, params, "invalid_owner")
        owners[key] = owner
    if not all("support" in rows.get(k, {}) for k in params):
        return True
    first = min(owners.values(), key=steps.index)
    try:
        report = _report(
            runner, project, state, state["workspaceId"], state["_baselineRevision"], options
        )
    except (ToolError, OSError) as exc:
        if isinstance(exc, ToolError) and str(exc).endswith(": unknown command"):
            candidate["parameterPreview"] = {"available": False}
            return verify_runtime(runner, state, "before_fork")
        report = {}
    if not verify_runtime(runner, state, "before_fork"):
        return False
    if _preview_matches(report, rows, params, owners, first):
        candidate["parameterPreview"] = {"valid": True, "firstAffected": first}
        return True
    return _preview_failure(state, params, "preview_mismatch" if report else "report_unavailable")


def _comparison(report: Arguments, source: str) -> Arguments:
    comparison, states = report.get("comparison"), report.get("states")
    if (
        not isinstance(comparison, dict)
        or comparison.get("baselineId") != source
        or not isinstance(states, dict)
    ):
        return {}
    data: Arguments = {
        key: value
        for key, value in (
            ("match", comparison.get("match")),
            ("gate", states.get("gate")),
            ("eligibility", states.get("eligibility")),
            ("delivery", states.get("delivery")),
        )
        if isinstance(value, str) and re.fullmatch("[a-z_]{1,40}", value)
    }
    reasons = comparison.get("reasons")
    if isinstance(reasons, list):
        data["reasons"] = [
            x for x in reasons if isinstance(x, str) and re.fullmatch("[a-z0-9_]{1,64}", x)
        ][:8]
    return data


def review_completed(
    runner: EccSubprocessRunner,
    project: LocalProject,
    state: Arguments,
    candidate: Arguments,
) -> bool:
    if not verify_candidate(project, state, candidate):
        return False
    if not (
        candidate.get("parameterPreview", {}).get("valid")
        and "staCorners" in state["baselineMetrics"]
        and "staCorners" in candidate["metrics"]
    ):
        return True
    name, source = candidate["workspaceId"], state["workspaceId"]
    try:
        report = _report(
            runner, project, state, name, candidate["revision"], [f"--compare={source}"]
        )
    except (ToolError, OSError):
        report = {}
    if not verify_runtime(runner, state, "after_run", candidate):
        return False
    result = _comparison(report, source)
    candidate["projectComparison"] = result
    if result.get("match") in ("verified", "observational"):
        # The CLI may have taken time. Recheck the saved revisions before ranking.
        return verify_candidate(project, state, candidate)
    code = "project_comparison_failed"
    failure = {
        "code": code,
        "phase": "after_run",
        "workspaceId": name,
        "reason": result.get("match", "report_unavailable"),
        "hint": "Review ecc report tuning --compare and check the baseline and trial inputs.",
    }
    candidate.update(status="failed", failure=failure)
    state.update(status="failed", stopReason=code, lastFailure=failure)
    return False
