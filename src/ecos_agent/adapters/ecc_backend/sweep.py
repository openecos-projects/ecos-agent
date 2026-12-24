"""Create local candidate sweeps and compare their committed QoR evidence."""

import math
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from ecos_agent.adapters.ecc_backend.quality import (
    measurements,
    physical_checks,
    read_snapshot,
    required_checks,
    step_states,
)
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.core.models import Arguments, PolicyTier
from ecos_agent.security.output_budget import json_text
from ecos_agent.security.path_guard import PathGuard
from ecos_agent.security.policy import is_candidate_workspace

DEFAULT_SWEEP_OBJECTIVES = ("wns", "tns", "area", "drc")

if TYPE_CHECKING:
    from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
    from ecos_agent.runtime.project import LocalProject

_OBJECTIVES = {
    "wns": ("wnsNs", 1),
    "tns": ("tnsNs", 1),
    "area": ("coreAreaUm2", -1),
    "drc": ("drcCount", -1),
    "wirelength": ("wirelengthUm", -1),
}
_SNAPSHOT_METRICS = {
    "sta_setup_wns": ("wnsNs", "ns"),
    "sta_setup_tns": ("tnsNs", "ns"),
    "core_area": ("coreAreaUm2", "um^2"),
    "core_utilization": ("utilization", "ratio"),
    "drc_count": ("drcCount", "count"),
    "lvs_count": ("lvsClean", "count"),
    "route_wirelength": ("wirelengthUm", "um"),
}
_SUCCESS = {"succeeded", "warning"}


def sweep_targets(args: Arguments, policy: PolicyTier) -> list[str]:
    """Validate the sweep plan before either adapter can create a workspace."""
    PathGuard.workspace_id(args["workspaceId"])
    prefix = PathGuard.workspace_id(args["prefix"])
    variants = args["variants"]
    if not 2 <= len(variants) <= 6:
        raise ToolError("A sweep requires two to six variants")
    suffixes = (variant.get("suffix") or f"v{index}" for index, variant in enumerate(variants, 1))
    targets = [PathGuard.workspace_id(f"{prefix}_{suffix}") for suffix in suffixes]
    if policy == PolicyTier.CANDIDATE and not all(
        is_candidate_workspace(name) for name in (prefix, *targets)
    ):
        raise ToolError("Use a cand_ or ecc_cand_ prefix for a sweep")
    if len(set(targets)) != len(targets):
        raise ToolError("Duplicate target workspace ID in sweep")
    for variant in variants:
        for assignment in variant["sets"]:
            key, separator, value = assignment.partition("=")
            if not (key.strip() and separator and value.strip()):
                raise ToolError("Sweep sets must use non-empty key=value assignments")
    return targets


def comparison_ids(args: Arguments) -> list[str]:
    PathGuard.workspace_id(args["workspaceId"])
    candidates = args["candidateIds"]
    if not 1 <= len(candidates) <= 12:
        raise ToolError("A sweep comparison requires one to twelve candidates")
    return list(dict.fromkeys(PathGuard.workspace_id(candidate) for candidate in candidates))


def _number(value: object) -> int | float | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return value if isinstance(value, float) and math.isfinite(value) else None


def _comparison_entry(workspace_id: str, entry: Arguments) -> Arguments:
    values = entry.get("metrics", {})
    metrics = {key: _number(values.get(key)) for key, _unit in _SNAPSHOT_METRICS.values()}
    clean = values.get("lvsClean")
    return {
        "workspaceId": workspace_id,
        "status": entry.get("status", "unknown"),
        **({"quality": entry["quality"]} if "quality" in entry else {}),
        "failedStep": entry.get("failedStep"),
        "metrics": {**metrics, "lvsClean": clean if isinstance(clean, bool) else None},
    }


def _eligible(entry: Arguments) -> bool:
    return entry["status"] in _SUCCESS and entry.get("quality", {}).get("gatesPassed", True)


def _improves(candidate: Arguments, baseline: Arguments, objectives: Sequence[str]) -> bool:
    if "quality" not in baseline:
        return True
    if "quality" not in candidate:
        return False
    if not _eligible(baseline):
        return True
    # A Pareto frontier among candidates can still be worse than the source.
    better = False
    for objective in objectives:
        key, direction = _OBJECTIVES[objective]
        before, after = baseline["metrics"][key], candidate["metrics"][key]
        if before is not None:
            if after is None:
                return False
            better |= direction * (after - before) > 0
    return better


def _dominates(first: Arguments, second: Arguments, objectives: Sequence[str]) -> bool:
    if not _eligible(first) and _eligible(second):
        return False
    better = False
    for objective in objectives:
        key, direction = _OBJECTIVES[objective]
        a, b = first["metrics"][key], second["metrics"][key]
        if a is None or b is None:
            continue
        if direction * a < direction * b:
            return False
        better |= direction * a > direction * b
    return better


def _delta(before: float | None, after: float | None) -> int | float | None:
    if before is None or after is None:
        return None
    return _number(after - before)


def _ranking_key(candidate: Arguments) -> tuple[bool | int | float | str, ...]:
    metrics = candidate["metrics"]
    clean = metrics["drcCount"] == 0 and metrics["lvsClean"] is not False
    return (
        not candidate["paretoOptimal"],
        not _eligible(candidate),
        not clean,
        *(
            -direction * value if (value := metrics[key]) is not None else math.inf
            for key, direction in (_OBJECTIVES[name] for name in ("wns", "tns", "area"))
        ),
        candidate["workspaceId"],
    )


def compute_pareto_comparison(
    baseline_id: str,
    baseline_entry: Arguments,
    candidate_entries: Iterable[Arguments],
    objectives: Sequence[str] | None = None,
) -> Arguments:
    """Rank candidates by dominance and break recommendation ties deterministically."""
    selected = list(objectives or DEFAULT_SWEEP_OBJECTIVES)
    baseline = _comparison_entry(baseline_id, baseline_entry)
    candidates = []
    for entry in candidate_entries:
        candidate = _comparison_entry(entry["workspaceId"], entry)
        candidate.update(
            label=entry.get("label"),
            deltas={
                key: _delta(baseline["metrics"][key], candidate["metrics"][key])
                for key, _direction in (_OBJECTIVES[name] for name in DEFAULT_SWEEP_OBJECTIVES)
            },
            paramDiffs=entry.get("paramDiffs", []),
        )
        candidates.append(candidate)

    for candidate in candidates:
        dominators = sorted(
            other["workspaceId"] for other in candidates if _dominates(other, candidate, selected)
        )
        candidate.update(paretoOptimal=not dominators, dominatedBy=dominators)
    candidates.sort(key=_ranking_key)
    for rank, candidate in enumerate(candidates, start=1):
        candidate["rank"] = rank

    recommended = next(
        (
            candidate["workspaceId"]
            for candidate in candidates
            if candidate["paretoOptimal"]
            and _eligible(candidate)
            and _improves(candidate, baseline, selected)
        ),
        None,
    )
    return {
        "baselineWorkspaceId": baseline_id,
        "objectives": selected,
        "baseline": baseline,
        "candidates": candidates,
        "paretoFrontier": [row["workspaceId"] for row in candidates if row["paretoOptimal"]],
        "recommendedCandidateId": recommended,
        "rationale": (
            f"{recommended} leads the eligible Pareto frontier by DRC/LVS, WNS, TNS, and area."
            if recommended is not None
            else "No eligible Pareto candidate has sufficient evidence of improvement."
        ),
        "adoptRequiresConfirmation": True,
    }


def _flow_status(steps: list[Arguments]) -> tuple[str, str | None]:
    warning_step = None
    incomplete = not steps
    for step in steps:
        name, state = step["name"], step["state"]
        if step.get("stale"):
            return "incomplete", name
        if state == "Warning" or (state == "Incomplete" and name in {"antenna_check", "emir"}):
            warning_step = warning_step or name
        elif state in {"Invalid", "Incomplete"}:
            return "failed", name
        elif state not in {"Success", "Skipped"}:
            incomplete = True
    if incomplete:
        return "incomplete", warning_step
    return ("warning", warning_step) if warning_step else ("succeeded", None)


def _snapshot_entry(project: "LocalProject", workspace_id: str) -> Arguments:
    snapshot = read_snapshot(project.workspace(workspace_id), workspace_id)
    status, failed_step = _flow_status(snapshot.get("flow", {}).get("steps", []))
    steps = step_states(snapshot)
    observed = measurements(snapshot, steps)
    metrics = {
        "wnsNs": observed.get("setupWnsNs"),
        "tnsNs": observed.get("setupTnsNs"),
        "coreAreaUm2": observed.get("coreAreaUm2"),
        "drcCount": observed.get("drcCount"),
    }
    if "lvsCount" in observed:
        metrics["lvsClean"] = observed["lvsCount"] == 0
    for record in snapshot.get("metrics", snapshot.get("qorAssessment", {}).get("metrics", [])):
        if record.get("stale") or record["id"] not in ("core_utilization", "route_wirelength"):
            continue
        key, unit = _SNAPSHOT_METRICS[record["id"]]
        if record.get("unit") == unit:
            metrics[key] = _number(record.get("value"))
    quality = {}
    if "sta" in steps and ("lvs" in steps or "drc" in steps):
        quality = {
            k: observed.get(k)
            for k in (
                "holdWnsNs",
                "lvsCount",
                "staCorners",
                "expectedCorners",
                "missingCorners",
                "postRouteLec",
            )
        }
        checks = physical_checks(observed, required_checks(list(steps)))
        quality["gatesPassed"] = (
            observed.get("setupWnsNs", -1) >= 0
            and observed.get("holdWnsNs", -1) >= 0
            and ("drc" not in steps or observed.get("drcCount") == 0)
            and all(ok is True for ok in checks.values())
        )
    return {
        "workspaceId": workspace_id,
        "label": project.entry(workspace_id).get("label"),
        "status": status,
        "failedStep": failed_step,
        **({"quality": quality} if quality else {}),
        "metrics": metrics,
    }


def _param_diffs(baseline: Arguments, candidate: Arguments) -> list[Arguments]:
    changes = []
    for key in sorted(baseline.keys() | candidate.keys()):
        before, after = baseline.get(key, {}), candidate.get(key, {})
        first = before.get("value", after.get("baseline"))
        second = after.get("value", before.get("baseline"))
        if first != second:
            changes.append(
                {"param": key, "baseline": _literal(first), "candidate": _literal(second)}
            )
    return changes


def _literal(value: object) -> str | None:
    return value if value is None or isinstance(value, str) else json_text(value)


class LocalSweep:
    def __init__(self, writer: "LocalMutate"):
        self.writer = writer
        self.read = writer.read

    def sweep_create(self, args: Arguments) -> Arguments:
        targets = sweep_targets(args, self.writer.policy)
        project = self.read.project(args)
        project.workspace(args["workspaceId"])
        for target in targets:
            self.writer.ensure_candidate_available(project, target)
        common = {key: args[key] for key in ("projectId", "from", "to") if key in args}
        created = []
        try:
            for target, variant in zip(targets, args["variants"], strict=True):
                candidate = self.writer.candidate_create(
                    {
                        **common,
                        **variant,
                        "workspaceId": args["workspaceId"],
                        "candidateId": target,
                        "skipDisplayPlots": args.get("skipDisplayPlots", True),
                    },
                    pin_revision=True,
                )
                created.append(candidate)
        except (OSError, ValueError) as exc:
            failures = []
            for candidate in reversed(created):
                target = candidate["candidateId"]
                revision = candidate["parameters"][0]["workspace_revision"]
                try:
                    self.writer.delete_candidate(project, target, revision)
                except (OSError, ValueError) as cleanup:
                    failures.append(f"{target}: {cleanup}")
            detail = f" Rollback failed for {', '.join(failures)}" if failures else ""
            raise ToolError(f"Sweep creation failed: {exc}.{detail}") from exc

        if args.get("runImmediately"):
            for candidate in created:
                try:
                    result = self.writer.candidate_run(
                        {**common, "candidateId": candidate["candidateId"]}
                    )
                    candidate["run"] = {"status": "succeeded", **result}
                except StructuredToolError as exc:
                    candidate["run"] = {"status": "failed", "failure": exc.payload}
                except (OSError, ValueError) as exc:
                    candidate["run"] = {"status": "failed", "error": str(exc)}
        return {
            "sourceWorkspaceId": args["workspaceId"],
            "from": args.get("from"),
            "to": args.get("to"),
            "created": created,
        }

    def sweep_compare(self, args: Arguments) -> Arguments:
        candidates = comparison_ids(args)
        project = self.read.project(args)
        baseline_id = args["workspaceId"]
        baseline = _snapshot_entry(project, baseline_id)
        entries = [_snapshot_entry(project, candidate) for candidate in candidates]
        baseline_params = self._parameters(args, baseline_id)
        for entry in entries:
            entry["paramDiffs"] = _param_diffs(
                baseline_params, self._parameters(args, entry["workspaceId"])
            )
        return compute_pareto_comparison(baseline_id, baseline, entries, args.get("objectives"))

    def _parameters(self, args: Arguments, workspace_id: str) -> Arguments:
        return {
            row["param"]: row
            for row in self.read.param_diff({**args, "workspaceId": workspace_id})
            if "param" in row
        }
