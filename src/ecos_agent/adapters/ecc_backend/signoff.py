"""Refresh the LEC gate independently of other physical signoff gates."""

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.project import LocalProject


def verify_lec(
    runner: EccSubprocessRunner,
    project: LocalProject,
    workspace: str,
    metrics: Arguments,
    required: list[str],
) -> None:
    if "postRouteLec" not in required and "postRouteLec" not in metrics:
        return
    if not runner.command:
        return  # Offline snapshot inspection.
    selector = project.cli_args(workspace)
    try:
        report = runner.run(
            "signoff",
            "check",
            "--profile",
            "physical_signoff",
            *selector,
            "--json",
            accepted=(0, 6, 7),
            timeout=min(runner.timeout, 60),
        )
    except (ToolError, OSError) as error:
        if str(error).endswith(": unknown command"):
            return  # Legacy ECC without signoff check.
        report = None
    if isinstance(report, dict):
        report = report.get("records", report.get("gates", [report]))
    gates = (
        [row for row in report if isinstance(row, dict) and row.get("gate") == "lec_proven"]
        if isinstance(report, list)
        else []
    )
    gate = gates[0] if len(gates) == 1 else {}
    reason = gate.get("reason")
    verdict = "unknown"
    if (
        gate.get("stale")
        or gate.get("status") == "fail"
        or reason in ("lec_stale", "lec_not_proven")
    ):
        verdict = "fail"
    elif gate.get("required") is False and reason == "lec_not_required":
        verdict = "waived"
    elif gate.get("status") == "pass" and not gate.get("provisional"):
        verdict = "pass"
    metrics["postRouteLec"] = verdict
    metrics["lecReason"] = str(reason or "lec_evidence_unavailable")[:128]
    # The gate replaces only this proof, never unrelated checklist failures.
    if "blockedQualityGates" in metrics:
        remaining = [
            key for key in metrics["blockedQualityGates"] if key != "artifact.post_route_lec.result"
        ]
        if remaining:
            metrics["blockedQualityGates"] = remaining
        else:
            metrics.pop("blockedQualityGates")
