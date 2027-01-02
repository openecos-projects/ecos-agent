"""Summarize comparison provenance before individual numeric deltas."""

from ecos_agent.adapters.ecc_backend.brief import Brief, fields, records
from ecos_agent.adapters.ecc_backend.quality import UTILIZATION_FIELDS
from ecos_agent.core.models import Arguments

_SCOPES = {
    "die_area": ("pre_floorplan",),
    "effective_std_cell_utilization": ("pre_floorplan", *UTILIZATION_FIELDS),
}

_PRIORITY = (
    "sta_setup_wns",
    "sta_hold_wns",
    "sta_frequency_mhz",
    "sta_reg2reg_frequency_mhz",
    "drc_count",
    "lvs_count",
    "sta_setup_tns",
    "sta_hold_tns",
    "sta_setup_violation_count",
    "sta_hold_violation_count",
    "sta_corner_count",
    "sta_expected_corner_count",
    "sta_missing_corner_count",
    "antenna_violation_count",
    "power_analysis_computed_total_uw",
    "die_area",
    "effective_std_cell_utilization",
    "route_dr_total_violation_count",
    "lvs_routing_short_count",
)


def comparison(out: Brief, value: object, _args: Arguments) -> None:
    record = next(iter(records(value)), {}) if isinstance(value, list) else value
    if not isinstance(record, dict) or record.get("record") != "run_comparison":
        return
    out.update(fields(record, "record status"))
    for key in ("baseline", "current"):
        out.put(key, fields(record.get(key), "workspace_id workspace_revision"))
    compatibility = fields(record.get("compatibility"), "comparable reasons")
    if not out.put("compatibility", compatibility):
        out.put("compatibility", fields(compatibility, "comparable"))
    out.update(fields(record, "summary warnings"))
    for key in ("signoff", "checklist"):
        assessment = record.get(key)
        if isinstance(assessment, dict):
            out.put(
                key,
                {side: fields(assessment.get(side), "status") for side in ("baseline", "current")},
            )
    changes = records(record.get("parameter_changes"))
    out.put("parameterChangeCount", len(changes))
    out.add(
        "parameter_changes",
        (
            fields(
                change, "key baseline current change" if len(str(change)) <= 380 else "key change"
            )
            for change in sorted(
                changes, key=lambda item: item.get("key") != "workspace_param_overrides"
            )
        ),
    )
    out.put(
        "hint",
        "Preserve ECC compatibility warnings. Check matching steps and corners with ecc_diagnose before selecting a candidate.",
    )
    metrics = records(record.get("metrics"))
    out.put("metricCount", len(metrics))
    # Keep individual corners and units intact, including a null on either
    # side of an invalidated or absent measurement.
    for name in _PRIORITY:
        for metric in metrics:
            if metric.get("id") != name:
                continue
            if name in _SCOPES and metric.get("scope") not in _SCOPES[name]:
                continue
            item = fields(metric, "id scope corner baseline_unit current_unit trend")
            item.update({k: metric.get(k) for k in ("baseline", "current", "delta")})
            out.add("metrics", [item])


def sweep(out: Brief, value: object, _args: Arguments) -> None:
    if not isinstance(value, dict):
        return
    out.update(fields(value, "baselineWorkspaceId adoptRequiresConfirmation objectives"))
    out.put("recommendedCandidateId", value.get("recommendedCandidateId"))
    out.update(fields(value, "paretoFrontier rationale"))
    out.put("baseline", value.get("baseline"))
    rows = records(value.get("candidates"))
    out.put("candidateCount", len(rows))
    out.put("hint", "Compare a smaller set or call ecc_diagnose on individual workspaces.")
    out.add(
        "candidates",
        (
            fields(r, "workspaceId status rank paretoOptimal quality metrics failedStep")
            for r in rows
        ),
    )
