"""Preserve actionable session identity and comparisons at the MCP boundary."""

from ecos_agent.adapters.ecc_backend.brief import Brief, fields, records
from ecos_agent.core.models import Arguments


def tune_summary(out: Brief, value: object, _args: Arguments) -> None:
    if not isinstance(value, dict):
        return
    if "sessions" in value:
        out.update(fields(value, "total adoptRequiresConfirmation"))
        out.add("sessions", records(value["sessions"]))
        return
    out.update(fields(value, "sessionId status stopReason adoptRequiresConfirmation workspaceId"))
    out.update(
        fields(
            value,
            "bestCandidateWorkspaceId bestComparison bestGoalSatisfied "
            "baselineGoalSatisfied improvedOverBaseline",
        )
    )
    if "bestCandidateWorkspaceId" in value and value["bestCandidateWorkspaceId"] is None:
        # No measured winner is distinct from an omitted field.
        out.put("bestCandidateWorkspaceId", None)
    out.update(fields(value, "candidatesEvaluated roundsCount wallSec circuitBreaker lastFailure"))
    out.add("preflightWarnings", records(value.get("preflightWarnings"))[:3])
    out.update(fields(value, "fromStep toStep plannerMode objective currentRound runtimeCheck"))
    out.update(fields(value, "lastTimingTradeoff bestProjectComparison"))
    rounds = records(value.get("rounds"))
    if rounds:
        current = rounds[-1]
        candidates = [
            fields(
                c,
                "workspaceId status params removed goalSatisfied comparison comparisonScope progress "
                "parameterPreview projectComparison",
            )
            for c in records(current.get("candidates"))
        ]
        if not out.put("rounds", [{"round": current.get("round"), "candidates": candidates}]):
            slim = [fields(c, "workspaceId status params") for c in candidates]
            if not out.put("rounds", [{"round": current.get("round"), "candidates": slim}]):
                out.put(
                    "candidateIds", [c["workspaceId"] for c in candidates if "workspaceId" in c]
                )
    out.update(fields(value, "decision effectiveParams targets goalCheckSource goalCheck budget"))
    out.metrics("bestMetrics", value.get("bestMetrics"))
    out.metrics("baselineMetrics", value.get("baselineMetrics"))
    out.update(
        fields(value, "provider providerVersion contractVersion schemaVersion idempotencyKey label")
    )
    out.put(
        "hint",
        "Showing the latest round. Use ecc_diagnose on retained workspaces for full gate evidence.",
    )
