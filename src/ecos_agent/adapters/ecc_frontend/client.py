"""Adapt the optional ECC-FE CLI to the local MCP tool contract."""

import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.core.ports import ProcessRunner
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.path_guard import PathGuard

from .handoff import _handoff
from .reports import (
    _coverage,
    _records,
    _report_record,
    _simulation_metrics,
    failure_summary,
    freshness,
)

_STEP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*")
_UNKNOWN_COMMAND = re.compile(
    r"\b(?:no such command|unknown (?:sub)?command|invalid choice)\b", re.IGNORECASE
)


def call_fe(project: LocalProject, runner: ProcessRunner, binary: str, args: Arguments) -> object:
    action = args.get("action", "check")
    guard = PathGuard(project.path)
    selector = project.cli_args()
    if "workspaceDir" in args:
        relative = Path(args["workspaceDir"])
        if relative.is_absolute():
            raise ToolError("workspaceDir must be project-relative")
        workspace = guard.resolve_unlinked(relative)
        selector = ["--workspace", str(workspace)]
        guard = PathGuard(workspace)

    options = []
    for name in ("step", "from", "to", "only"):
        if name not in args:
            continue
        if action != "run" and (name != "step" or action not in ("status", "check")):
            raise ToolError(f"{name} is unavailable for ECC-FE action {action}")
        if not _STEP_NAME.fullmatch(args[name]):
            raise ToolError(f"Invalid ECC-FE {name} step name")
        if action in ("run", "check"):
            options.extend((f"--{name}", args[name]))

    is_qor = action in ("qor", "coverage")
    command = ("report", "qor") if is_qor else (action,)
    try:
        if action == "handoff":
            # The CLI produces files even in JSON mode. Keep those writes outside the project.
            with TemporaryDirectory(prefix="ecc-fe-handoff-") as directory:
                result = runner.run(
                    *command, *selector, "--output", directory, "--json", command=(binary,)
                )
                return _handoff(result, Path(directory))
        accepted = (0, 1) if is_qor or (action == "check" and options) else (0,)
        result = runner.run(
            *command, *selector, *options, "--json", command=(binary,), accepted=accepted
        )
    except ToolError as exc:
        if str(exc).startswith("ECC command exited") and _UNKNOWN_COMMAND.search(str(exc)):
            raise ToolError(f"Installed ecc-fe does not support {' '.join(command)}") from None
        raise

    if action == "status" and "step" in args:
        step = args["step"]
        rows = _records(result)
        steps = [row for row in rows if row.get("step") == step]
        metadata = next((freshness(r) for r in rows if r.get("kind") == "workspace"), {})
        # Isolated Review targets can have saved diagnostics without a flow step.
        if step.startswith("review.") or any(
            row.get("state") in ("failed", "invalid", "incomplete") for row in steps
        ):
            with suppress(ToolError, OSError):
                report = runner.run(
                    "report",
                    "failure",
                    *selector,
                    "--step",
                    step,
                    "--json",
                    command=(binary,),
                    accepted=(0, 1),
                )
                if failure := failure_summary(report, step):
                    metadata["failure"] = failure
        if not steps and "failure" not in metadata:
            raise ToolError(f"Unknown ECC-FE step: {step}")
        if isinstance(result, dict):
            return {**result, **metadata, "records": steps}
        return [*steps, metadata] if metadata else steps
    if is_qor:
        report = _report_record(result, "frontend_qor")
        metrics = _simulation_metrics(report)
        summary = {**_coverage(report, guard, metrics), **freshness(report)}
        if action == "coverage":
            return summary
        return {
            **summary,
            "status": report.get("status"),
            "steps": report.get("steps", {}),
            "summaries": report.get("summaries", {}),
            "toggleCoverage": metrics.get("toggle_coverage"),
        }
    return result


@dataclass(frozen=True)
class FrontendCliProvider:
    root: Path
    runner: ProcessRunner
    binary: str

    def check(self, args: Arguments) -> object:
        return call_fe(
            LocalProject(self.root, args.get("projectId")), self.runner, self.binary, args
        )
