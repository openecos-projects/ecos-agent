"""Field priorities for oversized local ECC CLI results."""

from ecos_agent.adapters.ecc_backend.brief import Brief, fields, records
from ecos_agent.adapters.ecc_backend.knobs import GRID, MODE
from ecos_agent.adapters.ecc_backend.preflight import diagnostic, preflight_summary
from ecos_agent.core.models import Arguments

_DIAGNOSTIC = "code category severity cause_step recovery_start_step occurrence_id summary"
_KNOBS = {key.split(":")[-1] for key in (*GRID, MODE)}


def creation(out: Brief, value: object, _args: Arguments) -> None:
    """Keep created IDs so hosts can resume without retrying a mutation."""
    if not isinstance(value, dict):
        return
    if "candidateId" in value:
        out.update(fields(value, "candidateId label"))
        out.add(
            "workspace",
            (fields(r, "workspace_id workspace_revision") for r in records(value.get("workspace"))),
        )
        rows = records(value.get("parameters"))
        out.put("hint", "Query ecc_param_diff for the applied settings in this candidate.")
        out.add("parameters", (fields(r, "param workspace_revision status") for r in rows))
        return
    out.update(fields(value, "sourceWorkspaceId from to"))
    created = records(value.get("created"))
    minimal = []
    for row in created:
        item = fields(row, "candidateId")
        run = row.get("run")
        if isinstance(run, dict):
            item["run"] = fields(run, "status")
            failure = fields(run.get("failure"), "code failedStep exitCode")
            if failure:
                item["run"]["failure"] = failure
        minimal.append(item)
    if not out.put("created", minimal):
        out.put("candidateIds", [r["candidateId"] for r in minimal if "candidateId" in r])
    out.put("hint", "Check created workspaces with ecc_workspace_status before another run.")


def run_result(out: Brief, value: object, _args: Arguments) -> None:
    if isinstance(value, dict):
        out.update(fields(value, "workspaceId"))
        out.put(
            "hint", "Read ecc_workspace_status to verify completed steps and check quality gates."
        )
        out.update(fields(value, "output", limit=768))


def _query_preview(query: Arguments, count: int) -> Arguments:
    preview = {}
    for key, item in query.items():
        if isinstance(item, list):
            preview[key] = item[:count]
            if len(item) > count:
                preview[key + "_truncated"] = True
        elif isinstance(item, dict):
            preview[key] = _query_preview(item, count)
        else:
            preview[key] = item
    return preview


def geometry(out: Brief, value: object, args: Arguments) -> None:
    if not isinstance(value, dict):
        return
    out.update(
        fields(
            value,
            "available reason manifest schema_version design bbox shape_count owner_count name_count "
            "site_count master_count via_count grid_count connectivity_count net_count bus_count "
            "group_count layer_count view_tile_count omittedLargeFieldsTruncated "
            "omittedLargeFields owner_type_counts",
        )
    )
    for key in (
        "name_query net_query instance_query pin_query bus_query group_query owner_query "
        "owner_type_query shape_query layer_query point_query"
    ).split():
        query = value.get(key)
        if isinstance(query, dict):
            for count in (32, 8, 1, 0):
                if out.put(key, _query_preview(query, count)):
                    break
        elif query is not None:
            out.put(key, query)
    out.add(
        "layers",
        (
            fields(row, "layer_id name type display_role direction shape_count")
            for row in records(value.get("layers"))
        ),
    )
    out.update(fields(value, "delta snapshot_write memory"))


def _triage(out: Brief, data: object) -> None:
    if not isinstance(data, dict):
        return
    core = "verdict failureDomain closureGap"
    triage = fields(
        data, core + " qualityPotentialScore qualityPotentialStatus criticalPathAnatomy"
    )
    warning = data.get("preRouteEarlyWarning")
    if isinstance(warning, dict):
        triage["preRouteEarlyWarning"] = {
            **fields(warning, "triggered severity rerunFromStep"),
            "advisoryOnly": True,
        }
    if triage and not out.put("qorTriage", triage):
        if compact := fields(triage, core + " preRouteEarlyWarning"):
            out.put("qorTriage", compact)


def _coverage(out: Brief, data: object) -> None:
    if not isinstance(data, dict) or out.put("staCoverage", data):
        return
    counts = "total_violating_endpoints reported_violating_endpoints"
    totals = fields(
        data, counts + " details_truncated endpoints_truncated coverageTotal missing_corners"
    )
    compact = {}
    for key, value in totals.items():
        if out.put("staCoverage", {**compact, key: value}):
            compact[key] = value
    corners = []
    for row in records(data.get("coverage")):
        corners.append(fields(row, "corner analysis_type coverage_status " + counts))
        if not out.put("staCoverage", {**compact, "coverage": corners.copy()}):
            break


def diagnosis(out: Brief, value: object, args: Arguments) -> None:
    if not isinstance(value, dict):
        return
    out.update(
        fields(
            value,
            "status circuitBreaker recovery_start_step no_clock noClock noClockBudgetNs noClockBudgetSource",
        )
    )
    if isinstance(value.get("preflight"), dict):
        preflight = preflight_summary(value["preflight"])
        if not out.put("preflight", preflight) and "blockers" in preflight:
            preflight["blockers"] = preflight["blockers"][:1]
            out.put("preflight", preflight)
    cause = fields(value.get("root_cause"), _DIAGNOSTIC)
    if cause:
        out.put("root_cause", cause)
    failures = records(value.get("stepFailures"))
    if failures:
        out.add("stepFailures", [fields(failures[0], "step code kind reason")])
    out.metrics("metrics", value.get("metrics"))
    out.update(fields(value, "metricsSource workspaceRevision"))
    _triage(out, value.get("qorTriage"))
    out.update(fields(value, "checklist flow qor"))
    out.put(
        "hint",
        "Use ecc_read_report with stepId for blocked steps, or ecc_read_log for execution failures.",
    )
    for key in ("diagnostics", "findings", "staAttribution", "criticalPaths", "drcHotspots"):
        rows = records(value.get(key))
        if rows:
            out.put(key + "Total", value.get(key + "Total", len(rows)))
    out.add("diagnosticRouting", records(value.get("diagnosticRouting"))[:3])
    out.add(
        "staAttribution",
        (
            fields(
                r,
                "pathId bottleneckCategory logicLevels cellDelayNs netDelayNs netDelayRatio maxFanout",
            )
            for r in records(value.get("staAttribution"))[: args.get("maxCriticalPaths", 2)]
        ),
    )
    _coverage(out, value.get("staCoverage"))
    if args.get("includeMpc"):
        out.put("mpc", value.get("mpc"))
    for key in ("diagnostics", "findings"):
        out.add(
            key,
            (
                diagnostic(r)
                if r.get("code") in ("pdk-rcx", "config-emir")
                else fields(r, _DIAGNOSTIC + " step message title", limit=152)
                for r in records(value.get(key))[: args.get("maxFindings", 5)]
            ),
        )
    out.add(
        "drcHotspots",
        (
            fields(r, "rule layer count bbox stepId severity")
            for r in records(value.get("drcHotspots"))[: args.get("maxDrcHotspots", 3)]
        ),
    )
    out.add("stepFailures", (fields(r, "step code kind reason") for r in failures[1:]))
    out.add(
        "notices", (fields(r, "step code message summary") for r in records(value.get("notices")))
    )


def _blocked(row: Arguments) -> bool:
    return bool(
        row.get("checklist_blocked")
        or row.get("stale")
        or row.get("status") in ("failed", "invalid", "incomplete")
    )


def status(out: Brief, value: object, _args: Arguments) -> None:
    rows = records(value)
    if isinstance(value, dict):
        rows = [value, *records(value.get("steps"))]
    if not rows:
        return
    out.update(fields(rows[0], "workspace_id status view report"))
    steps = [row for row in rows if row.get("step")]
    out.put("stepCount", len(steps))
    out.put("blockedSteps", [row["step"] for row in steps if _blocked(row)])
    out.put("hint", "Use ecc_read_report with stepId or ecc_diagnose for quality blockers.")
    # Keep the flow order when the full table fits. At tiny budgets show blockers first.
    slim = [
        fields(r, "step status stale checklist_status failure_kind failure_code") for r in steps
    ]
    if not out.put("steps", slim):
        out.add(
            "steps",
            (
                fields(r, "step status stale checklist_status")
                for r in sorted(steps, key=_blocked, reverse=True)
            ),
        )
    out.add(
        "failures",
        (
            fields(r, "step checklist_failed_items reason reason_log failure_reason")
            for r in steps
            if _blocked(r)
        ),
    )


def parameters(out: Brief, value: object, args: Arguments) -> None:
    rows = [r for r in records(value) if isinstance(r.get("param"), str)]
    if not rows:
        return
    out.put("total", len(rows))
    out.put("step", args.get("step"))
    out.put(
        "hint",
        "Partial catalog. Query by step. A catalog entry alone does not prove native support.",
    )

    def priority(row: Arguments) -> int:
        if row["param"].split(":")[-1] == "route.RT.-enable_timing" and "support" in row:
            return -1
        if row["param"].split(":")[-1] in _KNOBS:
            return 0
        return 1 if row.get("status") not in ("base", "default") else 2

    for row in sorted(rows, key=priority):
        item = fields(
            row,
            "param status source step_scoped applies type unit range supported active locked firstAffected",
        )
        support = fields(
            row.get("support"), "schemaVersion catalogued native recommendable consumption improved"
        )
        if support:
            item["support"] = support
        for k in ("current_value", "value", "default", "choices"):
            if k in row and len(str(row[k])) <= 160:
                item[k] = row[k]
        if item.get("current_value") == item.get("value"):
            item.pop("current_value", None)
        if not out.put("parameters", [*out.data.get("parameters", []), item]):
            break


def report(out: Brief, value: object, args: Arguments) -> None:
    rows = records(value)
    if not rows:
        return
    if rows[0].get("view") == "overview" or any(
        "checklist_status" in r and "section" not in r for r in rows
    ):
        status(out, value, args)
        return
    out.put("rowCount", len(rows))
    if rows[0].get("signoff") == "inspect":
        risks = [r for r in rows if r.get("risk")]
        out.update(fields(rows[0], "signoff status package_scope"))
        out.put("riskCount", len(risks))
        out.add(
            "risks",
            (fields(r, "risk title reason location detail_count", limit=160) for r in risks),
        )
        out.add(
            "groups",
            (fields(r, "group status available expected") for r in rows if r.get("group")),
        )
        return
    out.update(fields(rows[0], "step status report view signoff runtime"))
    blocked = [r for r in rows if r.get("section") == "checklist" and r.get("blocked")]
    out.put("blockedItems", [r.get("id") for r in blocked])
    metrics = [r for r in rows if r.get("kind") == "metric" and r.get("metric")]

    def priority(row: Arguments) -> int:
        name = row["metric"]
        if name in (
            "sta_setup_wns",
            "sta_hold_wns",
            "sta_frequency_mhz",
            "sta_reg2reg_frequency_mhz",
            "drc_count",
            "lvs_count",
            "power_analysis_computed_total_uw",
        ):
            return 0
        if row.get("gate") or name.startswith("sta_"):
            return 1
        return 2

    out.put("metricCount", len(metrics))
    out.put(
        "hint",
        "Use ecc_diagnose for worst corners and gate totals. Inspect the referenced step report for detail.",
    )
    out.add(
        "metrics",
        (fields(r, "metric value unit source corner gate") for r in sorted(metrics, key=priority)),
    )
    out.add("checklist", (fields(r, "id state policy summary") for r in blocked))
    out.add("factsPreview", (fields(r, "key value") for r in rows if r.get("kind") == "fact"))
