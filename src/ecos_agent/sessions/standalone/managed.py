"""Let a configured one-shot managed planner select from safe proposals by index."""

import json
import os
import subprocess

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.discovery import executable
from ecos_agent.runtime.process import run_bounded
from ecos_agent.security.output_budget import json_text


def managed_planner() -> str | None:
    command = os.environ.get("ECC_TUNE_PLANNER_BIN")
    return executable(command) if command else None


def select(state: Arguments, options: list[dict], limit: int) -> list[dict]:
    command = managed_planner()
    if state["plannerMode"] == "managed_llm" and not command:
        raise ToolError("Configure ECC_TUNE_PLANNER_BIN or use managed_llm in ECC Cloud")
    if state["plannerMode"] not in {"managed_llm", "auto"} or not command or not state["rounds"]:
        return options[:limit]
    request = {
        key: state[key]
        for key in ("objective", "targets", "baselineMetrics", "bestMetrics", "effectiveParams")
    }
    request.update(options=options, count=min(limit, len(options)))
    try:
        result = run_bounded([command], input_text=json_text(request), timeout=15, role="planner")
        result.check_returncode()
        indices = json.loads(result.stdout)
        if (
            isinstance(indices, list)
            and len(indices) == request["count"]
            and all(type(i) is int and 0 <= i < len(options) for i in indices)
            and len(set(indices)) == len(indices)
        ):
            return [options[i] for i in indices]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if state["plannerMode"] == "auto":
        return options[:limit]
    raise ToolError("Managed planner did not select valid proposal indices")
