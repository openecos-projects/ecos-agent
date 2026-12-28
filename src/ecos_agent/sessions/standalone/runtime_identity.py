"""Detect a change of the ECC launcher or its reported build between trials."""

import hashlib
import json
from pathlib import Path

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments


def _fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _launcher(runner: EccSubprocessRunner) -> str | None:
    if not runner.command:
        return None
    try:
        info = Path(runner.command[0]).stat()
    except OSError:
        return None
    # Follow a symlink to its actual executable. Avoid reading large binaries.
    return _fingerprint((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))


def _version(runner: EccSubprocessRunner) -> str | None:
    try:
        report = runner.run("version", "--json", timeout=min(15, runner.timeout))
    except (ToolError, OSError):
        # Older CLIs may have no version report. A known version disappearing
        # after the initial measurement is handled as a change below.
        return None
    if not isinstance(report, dict):
        return None
    keys = ("version", "commit", "cli_protocol_version", "workspace_schema_version", "pdk_schema")
    fields = {k: report[k] for k in keys if isinstance(report.get(k), (str, int))}
    if not fields.get("version") and not fields.get("commit"):
        return None
    return _fingerprint(fields)


def identify(runner: EccSubprocessRunner) -> Arguments:
    return {"launcher": _launcher(runner), "reportedVersion": _version(runner)}


def verify_runtime(
    runner: EccSubprocessRunner,
    state: Arguments,
    phase: str,
    candidate: Arguments | None = None,
    *,
    probe: bool = True,
) -> bool:
    expected = state.get("_eccRuntime")
    if not expected:
        return True  # Receipts from earlier v1 workers do not have this information.
    launcher_changed = _launcher(runner) != expected["launcher"]
    version_changed = None
    if probe and not launcher_changed and expected["reportedVersion"] is not None:
        version_changed = _version(runner) != expected["reportedVersion"]
        launcher_changed = _launcher(runner) != expected["launcher"]
    if not launcher_changed and not version_changed:
        return True
    failure = {
        "code": "ecc_runtime_changed",
        "phase": phase,
        "launcherChanged": launcher_changed,
        "reportedVersionChanged": version_changed,
        "hint": "Check the ECC executable and version. Use a stable build for a new session.",
    }
    if candidate is not None:
        failure["workspaceId"] = candidate["workspaceId"]
        candidate.update(status="failed" if phase == "after_run" else "stopped", failure=failure)
    state.update(status="failed", stopReason="ecc_runtime_changed", lastFailure=failure)
    return False
