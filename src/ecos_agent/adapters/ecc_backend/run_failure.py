"""Expose a bounded ECC run failure without forwarding raw CLI output."""

import re
import shlex

from ecos_agent.core.models import Arguments
from ecos_agent.security.redaction import redact

_PUBLIC = {
    "failed_step": "failedStep",
    "failure_kind": "failureKind",
    "reason_log": "reasonLog",
    "reason": "reason",
}


def failure_detail(code: int, output: str, steps: Arguments) -> Arguments:
    detail: Arguments = {"exitCode": code}
    for line in output.splitlines():
        if "failed_step=" not in line and "failure_kind=" not in line:
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            continue
        for token in tokens:
            key, _, value = token.partition("=")
            if key not in _PUBLIC or not value:
                continue
            if key == "reason_log" and (value.startswith("/") or ".." in value.split("/")):
                continue
            text = str(redact(value))
            detail[_PUBLIC[key]] = re.sub(r"(?<!\w)/[^\s]+", "<path>", text)[:320]
        break
    if "failedStep" not in detail:
        failed = next(
            (k for k, v in steps.items() if v in ("Failed", "Invalid", "Incomplete")), None
        )
        if failed:
            detail["failedStep"] = failed
    if "Invalid committed design path" in output:
        detail.update(
            code="workspace_reuse_failed",
            reason="Invalid committed design path",
            hint="Inspect the forked generation and its source. A fresh run from synthesis needs a range and budget that allow it.",
        )
    elif code == 0:
        detail.update(
            code="target_not_reached", reason="ECC did not commit the requested target step"
        )
    else:
        detail.update(
            code="run_failed",
            hint="Inspect ecc_read_log for the failed step in the candidate workspace.",
        )
    return detail
