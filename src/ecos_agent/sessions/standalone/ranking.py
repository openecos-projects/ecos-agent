"""Keep the baseline until a comparable measurement strictly improves it."""

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.signoff import verify_lec
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.project import LocalProject
from ecos_agent.sessions.standalone.evidence import goal_check, physical_violations, rank

DONE = {"succeeded", "failed", "pruned"}
_TIMING = ("setupWnsNs", "holdWnsNs", "setupTnsNs", "holdTnsNs", "setupNvp", "holdNvp")


def _reject(check: Arguments, baseline: Arguments) -> str | None:
    gates = check.get("physicalChecks", {})
    if any(v is None for v in (*check["checks"].values(), *gates.values())):
        return "incomplete_evidence"
    if any(gates.get(key) is False for key in ("coverage", "postRouteLec")):
        return "invalid_signoff_evidence"
    for section in ("checks", "physicalChecks"):
        for key, passed in baseline.get(section, {}).items():
            # An absent list of blocked checks means no reported blockers.
            if key == "qualityGates":
                continue
            if passed is True and check.get(section, {}).get(key) is not True:
                return "regressed_gate"
    return None


def _timing_regressions(reference: Arguments, measured: Arguments) -> list[str]:
    # Spending positive margin is fine as long as passing gates stay closed.
    regressions = []
    for key in _TIMING:
        if key not in reference or key not in measured:
            continue
        before, after = reference[key], measured[key]
        worse = after > before if key.endswith("Nvp") else after < min(0, before)
        if worse:
            regressions.append(key)
    return regressions


def _values(metrics: Arguments) -> Arguments:
    keys = (*_TIMING, "drcCount", "lvsCount", "antennaCount")
    return {key: metrics[key] for key in keys if key in metrics}


def _tradeoff(
    state: Arguments, candidate: Arguments, incumbent: Arguments | None
) -> Arguments | None:
    baseline, metrics = state["baselineMetrics"], candidate["metrics"]
    reference = incumbent["metrics"] if incumbent else baseline
    ref_id = incumbent["workspaceId"] if incumbent else state.get("workspaceId")
    regressions = _timing_regressions(reference, metrics)
    comparison = "timing_tradeoff"
    if not regressions or physical_violations(metrics) < physical_violations(reference):
        # A routing fix can be a useful starting point for another trial even
        # when its negative slack is worse. Always compare back to the original
        # baseline before claiming recovery across multiple physical trials.
        reference, ref_id = baseline, state.get("workspaceId")
        regressions = _timing_regressions(baseline, metrics)
        if not regressions:
            return None
        if physical_violations(metrics) < physical_violations(baseline):
            comparison = "physical_progress_only"
    return {
        "workspaceId": candidate["workspaceId"],
        "referenceWorkspaceId": ref_id,
        "params": candidate["params"],
        "comparison": comparison,
        "regressed": regressions,
        "reference": _values(reference),
        "candidate": _values(metrics),
    }


def rank_finished(
    state: Arguments, runner: EccSubprocessRunner | None = None, project: LocalProject | None = None
) -> None:
    candidates = [c for r in state["rounds"] for c in r["candidates"]]
    state["candidatesEvaluated"] = sum(c["status"] in DONE for c in candidates)
    targets, objective = state["targets"], state["objective"]
    required = state.get("_required", [])
    baseline = state["baselineMetrics"]
    baseline_check = goal_check(baseline, targets, required)
    measured = not any(
        value is None
        for group in ("checks", "physicalChecks")
        for value in baseline_check.get(group, {}).values()
    )
    baseline_rank = winning_rank = rank(baseline, targets, objective, required)
    winning_check = baseline_check
    winner = None
    for candidate in candidates:
        if candidate["status"] != "succeeded" or candidate.get("removed"):
            continue
        candidate.pop("_tradeoff", None)
        metrics = candidate["metrics"]
        if runner is not None and project is not None:
            verify_lec(runner, project, candidate["workspaceId"], metrics, required)
        check = goal_check(metrics, targets, required)
        candidate["goalSatisfied"] = check["satisfied"]
        project_check = candidate.get("projectComparison", {})
        if check["satisfied"] and (
            project_check.get("gate") == "blocked" or project_check.get("eligibility") == "excluded"
        ):
            candidate.update(goalSatisfied=False, comparison="project_excluded")
            continue
        if reason := _reject(check, baseline_check):
            candidate["comparison"] = reason
            continue
        score = rank(metrics, targets, objective, required)
        incumbent = winner if score < winning_rank else None
        reference = incumbent["metrics"] if incumbent else baseline
        if incumbent and (reason := _reject(check, winning_check)):
            candidate["comparison"] = reason
            continue
        if set(metrics.get("blockedQualityGates", [])) - set(
            reference.get("blockedQualityGates", [])
        ):
            candidate["comparison"] = "regressed_gate"
            continue
        if any(key in reference and key not in metrics for key in _TIMING):
            candidate["comparison"] = "incomplete_evidence"
            continue
        expected = reference.get("expectedCorners")
        if expected is not None and metrics.get("expectedCorners") != expected:
            candidate["comparison"] = "incompatible_coverage"
            continue
        if score >= baseline_rank:
            candidate["comparison"] = "no_improvement"
            continue
        if tradeoff := _tradeoff(state, candidate, incumbent):
            candidate["_tradeoff"] = tradeoff
            candidate["comparison"] = tradeoff["comparison"]
            if candidate["comparison"] == "timing_tradeoff":
                continue
        else:
            candidate["comparison"] = "improved" if measured else "first_measurement"
        if score < winning_rank:
            winner, winning_rank, winning_check = candidate, score, check
    state.pop("lastTimingTradeoff", None)
    for candidate in reversed(candidates):
        if candidate["status"] == "succeeded" and "_tradeoff" in candidate:
            state["lastTimingTradeoff"] = candidate["_tradeoff"]
            break
    comparison = winner["comparison"] if winner else "baseline"
    state.pop("bestProjectComparison", None)
    if winner and winner.get("projectComparison"):
        state["bestProjectComparison"] = winner["projectComparison"]
    state.update(
        bestCandidateWorkspaceId=winner["workspaceId"] if winner else None,
        bestComparison=comparison,
        bestMetrics=winner["metrics"] if winner else baseline,
        effectiveParams=winner["params"] if winner else {},
        goalCheck=winning_check,
        goalCheckSource="best_candidate" if winner else "baseline",
        bestGoalSatisfied=winner is not None and winning_check["satisfied"],
        improvedOverBaseline=comparison == "improved",
    )
