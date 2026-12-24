"""Extract bounded QoR V5 triage from the local workspace report."""

import json
from pathlib import Path

from ecos_agent.adapters.ecc_backend.knobs import EXCLUDED_RECOMMENDATIONS
from ecos_agent.adapters.ecc_backend.quality import number as _number
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import read_bytes
from ecos_agent.security.path_guard import PathGuard


def attach_qor_v5_summary(result: Arguments, *, workspace: Path) -> None:
    """Attach bounded QoR V5 triage, anatomy, early-warning, and prescription facts."""
    guard = PathGuard(workspace)
    try:
        report_path = guard.resolve_unlinked("home/qor_report.json")
        if not report_path.is_file() or report_path.stat().st_size > 4 * 1024 * 1024:
            return
        report = json.loads(read_bytes(report_path))
    except (OSError, ValueError):
        return
    if not isinstance(report, dict) or report.get("schema_version") != 3:
        return

    triage: Arguments = {}
    feas = report.get("feasibility")
    if isinstance(feas, dict):
        if isinstance(feas.get("verdict"), str) and feas["verdict"]:
            triage["verdict"] = feas["verdict"]
        if isinstance(feas.get("failure_domain"), str) and feas["failure_domain"] != "none":
            triage["failureDomain"] = feas["failure_domain"]
        if isinstance(feas.get("closure_gap"), str) and feas["closure_gap"]:
            triage["closureGap"] = feas["closure_gap"]

    potential = report.get("quality_potential_summary")
    if isinstance(potential, dict) and (score := _number(potential.get("score"))) is not None:
        triage["qualityPotentialScore"] = round(score, 2)
        if isinstance(potential.get("status"), str):
            triage["qualityPotentialStatus"] = potential["status"]

    early = report.get("pre_route_early_warning")
    if isinstance(early, dict) and (
        early.get("triggered") or early.get("severity") not in (None, "NONE")
    ):
        triage["preRouteEarlyWarning"] = {
            "advisoryOnly": True,
            "triggered": bool(early.get("triggered")),
            "severity": early.get("severity"),
            "reasons": list(early.get("reasons") or [])[:5],
            "recommendedAction": early.get("recommended_action"),
            "rerunFromStep": early.get("rerun_from_step"),
        }

    anatomy = report.get("critical_path_anatomy")
    if isinstance(anatomy, dict):
        triage["criticalPathAnatomy"] = {
            "worstCorner": anatomy.get("worst_corner"),
            "slackNs": _number(anatomy.get("slack_ns")),
            "logicLevels": anatomy.get("logic_levels"),
            "bufferCount": anatomy.get("buffer_count"),
            "cellDelayPct": _number(anatomy.get("cell_delay_pct")),
            "netDelayPct": _number(anatomy.get("net_delay_pct")),
            "isIoPath": bool(anatomy.get("is_io_path")),
            "bottleneckClass": anatomy.get("bottleneck_class"),
            "startPoint": str(anatomy.get("start_point") or "")[:100],
            "endPoint": str(anatomy.get("end_point") or "")[:100],
        }

    power = report.get("power")
    if (
        isinstance(power, dict)
        and (norm := _number(power.get("normalized_uw_per_mhz_kgate"))) is not None
    ):
        triage["powerAdvisory"] = {
            "normalizedUwPerMhzKgate": round(norm, 3),
            "advisoryBand": power.get("advisory_band"),
            "referenceKind": power.get("reference_kind"),
        }

    prescriptions = report.get("prescriptions")
    if isinstance(prescriptions, list) and prescriptions:
        # Do not turn an unverified native switch or score-only change into
        # an executable recommendation. Preserve other ECC advisories intact.
        prescriptions = [
            p
            for p in prescriptions
            if isinstance(p, dict)
            and not (
                isinstance(p.get("param_patch"), dict)
                and EXCLUDED_RECOMMENDATIONS.intersection(p["param_patch"])
            )
        ]
        triage["prescriptions"] = [
            {
                "priorityRank": p.get("priority_rank"),
                "priorityTier": p.get("priority_tier"),
                "rootCauseCode": p.get("root_cause_code"),
                "title": p.get("title"),
                "rerunFromStep": p.get("rerun_from_step"),
                "recommendedRecipe": p.get("recommended_recipe"),
                "paramPatch": p.get("param_patch")
                if isinstance(p.get("param_patch"), dict)
                else {},
                "expectedImpact": p.get("expected_impact"),
                "guardrails": list(p.get("guardrails") or [])[:3],
                "confidence": p.get("confidence"),
            }
            for p in prescriptions[:3]
        ]

    if triage:
        result.setdefault("qorTriage", triage)
