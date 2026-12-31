"""Expose a bounded ECC run failure without forwarding raw CLI output."""

import re
import shlex

from ecos_agent.core.models import Arguments
from ecos_agent.security.redaction import redact

_PUBLIC = {
    "failed_step": "failedStep",
    "failure_kind": "failureKind",
    "reason": "reason",
    "hint": "hint",
}
_HINTS = {
    "flow_range_requires_pair": "Specify 'from' and 'to', or use 'resume' with 'to'.",
    "selector_conflict": "Select 'only', a 'from'/'to' range, or 'resume' optionally with 'to'.",
    "force_requires_only": "Pass 'only' with 'force': true, or omit 'force'.",
    "unknown_step": "Check the step name against ecc_workspace_status.",
    "flow_stale": "Inspect ecc_workspace_status and resume from the first invalidated step.",
    "invalid_workspace": "Check the candidate workspace ID and directory.",
    "missing_flow": "Check the workspace flow configuration before running the candidate.",
}


_PATH = re.compile(
    r"""(?i)"(?:file://)?/[^"\n]*"|'(?:file://)?/[^'\n]*'|file:///[^\s'"]*|(?<!\w)/[^\s'"]+"""
)


def relative_source(value: str) -> bool:
    return (
        not value.startswith("/")
        and ".." not in value.split("/")
        and re.fullmatch(r"[A-Za-z0-9._/@+-]+", value) is not None
    )


def public_text(value: str) -> str:
    return _PATH.sub("<path>", redact(value))


def _failure_line(line: str) -> tuple[Arguments, bool]:
    try:
        tokens = shlex.split(line)
    except ValueError:
        return {}, False
    fields: Arguments = {}
    authoritative = False
    step = None
    for token in tokens:
        key, _, value = token.partition("=")
        if not value:
            continue
        if key in ("failed_step", "failure_kind"):
            authoritative = True
        if key == "error" and re.fullmatch(r"[a-z][a-z0-9_.-]{0,119}", value):
            if redact(value) == value:
                fields["code"] = value
        elif key == "step" and re.fullmatch(r"[\w.@-]{1,64}", value):
            step = redact(value)
        elif key == "reason_log":
            if relative_source(value):
                fields["reasonLog"] = redact(value)[:320]
        elif key in _PUBLIC:
            # shlex removes the outer quotes around a path containing spaces.
            if value.startswith("/") or value.lower().startswith("file:///"):
                fields[_PUBLIC[key]] = "<path>"
            else:
                fields[_PUBLIC[key]] = public_text(value)[:320]
    if step:
        fields.setdefault("failedStep", step)
    return fields, authoritative


def failure_detail(code: int, output: str, steps: Arguments) -> Arguments:
    selected: Arguments = {}
    has_authoritative = False
    for line in output.splitlines():
        if "=" not in line:
            continue
        record, authoritative = _failure_line(line)
        if authoritative:
            selected = record
            has_authoritative = True
            break
        if not selected and "error=" in line:
            selected = record
    detail: Arguments = {"exitCode": code, **selected}
    if "failedStep" not in detail:
        failed = next(
            (k for k, v in steps.items() if v in ("Failed", "Invalid", "Incomplete")), None
        )
        if failed:
            detail["failedStep"] = failed
    if "Invalid committed design path" in selected.get("reason", "") or (
        not has_authoritative and "Invalid committed design path" in output
    ):
        detail.update(
            code="workspace_reuse_failed",
            reason="Invalid committed design path",
            hint="Inspect the forked generation and its source. A fresh run from synthesis needs a range and budget that allow it.",
        )
    elif error_code := detail.get("code"):
        detail.setdefault(
            "hint",
            _HINTS.get(error_code, "Check the candidate run arguments and workspace status."),
        )
    elif code == 0:
        detail.update(
            code="target_not_reached", reason="ECC did not commit the requested target step"
        )
    else:
        detail["code"] = "run_failed"
        detail.setdefault(
            "hint", "Inspect ecc_read_log for the failed step in the candidate workspace."
        )
    return detail
