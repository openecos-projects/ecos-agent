"""Normalize structured step failure and notice evidence for MCP."""

import heapq
import json
import math
import re
import sys
import tomllib
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.contracts.playbook_routing import route_diagnostic
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary, read_bytes
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.path_guard import PathGuard

_LEVEL = {"info": 0, "warning": 1, "error": 2}
_CLOCK_FIX = re.compile(
    r"\b(?:fix|add|define|enable|repair|rebuild)\b.*"
    r"\b(?:missing clock|clock port|clock[-_ ]tree|cts)\b"
    r"|\b(?:run|rerun)\s+(?:cts|clock[-_ ]tree)\b"
    r"|\becc\s+run\b.*--(?:step|only|from|to)[= ]+(?:cts|clock[-_ ]tree)\b"
    r"|\bmissing (?:clock[-_ ]tree|cts)\b",
    re.IGNORECASE,
)


_HINTS = {
    "logic_dominated": "Review logic depth, pipelining, synthesis mapping and target frequency.",
    "interconnect_dominated": "Review place.target_density, floorplan.core_util and macro spacing.",
    "clock_skew": "Inspect launch and capture clock latency and CTS balance.",
    "hold_violation": "Inspect short data paths and clock skew before hold repair.",
    "unknown": "Inspect the full path report for delay components.",
}


def _number(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -sys.float_info.max <= value <= sys.float_info.max
    ):
        return float(value)
    return None


def _attribute(path: Arguments) -> Arguments:
    stages = path.get("stages") or path.get("dominant_stages") or path.get("dominantStages") or []
    delays: dict[str, float | None] = {"cell": 0.0, "net": 0.0}
    has_arcs = False
    levels = 0
    fanouts = []
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        kind = str(stage.get("kind", "")).removesuffix("_arc")
        delay = _number(stage.get("incremental_delay_ns", stage.get("incrementalDelayNs")))
        if kind == "cell":
            levels += 1
        if kind in delays:
            has_arcs = True
            total = delays[kind]
            delays[kind] = total + delay if total is not None and delay is not None else None
        if (fanout := _number(stage.get("fanout"))) is not None:
            fanouts.append(fanout)
    cell = _number(path.get("cellDelayNs", path.get("cell_delay_ns")))
    net = _number(path.get("netDelayNs", path.get("net_delay_ns")))
    if has_arcs:
        cell = _number(delays["cell"]) if cell is None else cell
        net = _number(delays["net"]) if net is None else net
    ratio = net / (cell + net) if cell is not None and net is not None and cell + net > 0 else None
    slack = _number(path.get("slack_ns", path.get("slackNs")))
    skew = _number(path.get("clock_network_delay_delta_ns", path.get("clockNetworkDelayDeltaNs")))
    check = path.get("analysis_type") or path.get("analysisType") or path.get("check_type")
    if check == "hold" and slack is not None and slack < 0:
        category = "hold_violation"
    elif (
        check == "setup" and slack is not None and slack < 0 and skew is not None and skew <= slack
    ):
        category = "clock_skew"
    elif ratio is None or ratio == 0.5:
        category = "unknown"
    else:
        category = "interconnect_dominated" if ratio > 0.5 else "logic_dominated"
    return {
        "pathId": str(
            path.get("issue_id")
            or path.get("issueId")
            or path.get("path_id")
            or path.get("pathId")
            or path.get("end_point")
            or ""
        )[:100],
        "logicLevels": _number(path.get("logicLevels")) if not stages else levels,
        "cellDelayNs": cell,
        "netDelayNs": net,
        "netDelayRatio": round(ratio, 3) if ratio is not None else None,
        "maxFanout": max(fanouts, default=_number(path.get("maxFanout"))),
        "bottleneckCategory": category,
        "hint": _HINTS[category],
    }


def attach_sta_attribution(
    result: Arguments, *, workspace: Path | None = None, limit: int = 5
) -> None:
    sta = (result.get("qor") or {}).get("sta") or {}
    paths = result.get("criticalPaths") or sta.get("criticalPaths")
    rows = extract_sta_attribution(workspace) if workspace is not None else []
    rows = rows or _summarize_paths(paths)
    if rows:
        result.setdefault("staAttribution", rows[:limit])
        if isinstance(paths, list) and not OutputBudgeter(16384).fits_wire_budget(
            json_text(result)
        ):
            for path in paths:
                if isinstance(path, dict):
                    for key in ("stages", "dominant_stages", "dominantStages"):
                        if isinstance(path.get(key), list):
                            path["stageCount"] = len(path.pop(key))


def _summarize_paths(paths: object) -> list[Arguments]:
    return (
        [_attribute(p) for p in paths[:5] if isinstance(p, dict)] if isinstance(paths, list) else []
    )


def _slack(path: Arguments) -> float:
    slack = _number(path.get("slack_ns", path.get("slackNs")))
    return slack if slack is not None else math.inf


def extract_sta_attribution(workspace_path: Path) -> list[Arguments]:
    guard = PathGuard(workspace_path)
    for pattern in (
        "*/analysis/sta_timing_issues.json",
        "*/sta_timing_issues.json",
        "*/feature/**/timing_paths.json",
        "*/analysis/timing_paths.json",
        "*/analysis/timing_summary.json",
        "*/timing_paths.json",
        "*/timing_summary.json",
    ):
        candidates = []
        for file in sorted(workspace_path.glob(pattern)):
            try:
                file = guard.resolve_unlinked(file)
                if not file.is_file() or file.stat().st_size > 16 * 1024 * 1024:
                    continue
                data = json.loads(read_bytes(file))
            except (ValueError, OSError):
                continue
            if isinstance(data, dict):
                data = data.get("issues", data.get("paths", data.get("criticalPaths", [])))
            if isinstance(data, list):
                candidates.extend(p for p in data if isinstance(p, dict))
                candidates = heapq.nsmallest(5, candidates, key=_slack)
        if candidates:
            return _summarize_paths(candidates)
    return []


def clock_settings(data: Arguments) -> tuple[bool | None, float | None]:
    flow, design = data.get("flow"), data.get("design")
    no_clock = flow.get("no_clock") if isinstance(flow, dict) else None
    if no_clock is None:
        no_clock = data.get("no_clock", data.get("noClock"))
    frequency = design.get("frequency_mhz") if isinstance(design, dict) else None
    if frequency is None:
        frequency = data.get("design.frequency_mhz", data.get("frequency_mhz"))
    return (
        no_clock if isinstance(no_clock, bool) else None,
        float(frequency)
        if isinstance(frequency, (int, float))
        and not isinstance(frequency, bool)
        and 1e-6 <= frequency <= 10000
        else None,
    )


def read_clock_config(path: Path) -> tuple[bool | None, float | None]:
    with suppress(OSError, ValueError), open_binary(path) as stream:
        return clock_settings(tomllib.load(stream))
    return None, None


def _add_clockless_fields(
    result: Arguments,
    status_settings: list[tuple[bool | None, float | None]],
    workspace: Path,
    project_config: Path,
) -> None:
    settings = [clock_settings(result), *status_settings]
    guard = PathGuard(workspace)
    for relative in ("home/params.toml", "params.toml"):
        with suppress(ValueError):
            settings.append(read_clock_config(guard.resolve_unlinked(relative)))
    settings.append(read_clock_config(project_config))
    no_clock = next((enabled for enabled, _ in settings if enabled is not None), None)
    if no_clock is None:
        return
    result.setdefault("no_clock", no_clock)
    if not no_clock:
        return

    frequency = next((freq for _, freq in settings if freq is not None), None)
    budget = result.get("no_clock_budget_ns")
    if frequency is not None:
        budget = 1000.0 / frequency
        source = "design.frequency_mhz"
    elif result.get("no_clock_budget_source") == "design.frequency_mhz" and (
        isinstance(budget, (int, float)) and not isinstance(budget, bool) and 0.1 <= budget <= 1e9
    ):
        source = "design.frequency_mhz"
    else:
        budget, source = 10.0, "default_100mhz"
    result.update(noClock=True, noClockBudgetNs=round(budget, 3), noClockBudgetSource=source)
    for key in ("next_actions", "nextActions"):
        if isinstance(actions := result.get(key), list):
            result[key] = [
                action
                for action in actions
                if not isinstance(action, str) or not _CLOCK_FIX.search(action)
            ]


def log_mode(args: Arguments) -> str | None:
    if args.get("events"):
        if args.get("errorsOnly"):
            raise ToolError("errorsOnly and events are mutually exclusive")
        return "events"
    if args.get("level"):
        raise ToolError("level requires events")
    if args.get("errorsOnly"):
        if not args.get("stepId"):
            raise ToolError("stepId is required when errorsOnly is enabled")
        return "errors"
    return None


def failure_record(row: Arguments) -> Arguments:
    failure = row.get("failure")
    raw = failure if isinstance(failure, dict) else {}
    if not raw and not row.get("failure_kind") and not row.get("failure_code"):
        return {}
    # Preserve all canonical DiagnosticRecord v2 fields without stripping authoritative metadata.
    out: Arguments = {
        "kind": raw.get("kind") or row.get("failure_kind"),
        "code": raw.get("code") or row.get("failure_code"),
        "reason": row.get("reason") or raw.get("reason") or raw.get("summary"),
        "reason_log": row.get("reason_log")
        or raw.get("reason_log")
        or raw.get("reasonLog")
        or raw.get("log"),
        "hint": raw.get("hint") or row.get("hint"),
        "evidence": raw.get("evidence", []),
    }
    for preserved_key in (
        "schema_version",
        "occurrence_id",
        "fingerprint",
        "category",
        "severity",
        "confidence",
        "origin",
        "producer",
        "outcome",
        "termination_refs",
        "facts",
        "actions",
        "repro_ref",
        "cause_step",
        "recovery_start_step",
        "blocked_steps",
        "affected_steps",
    ):
        if preserved_key in raw and raw[preserved_key] is not None:
            out[preserved_key] = raw[preserved_key]
    # P1-N19: Route every canonical diagnostic through the controlled Playbook / A0 crash circuit breaker.
    out["routing"] = route_diagnostic(out).as_dict()
    return out


def step_notices(row: Arguments) -> Iterable[Arguments]:
    for notice in row.get("notice_details") or row.get("noticeDetails") or row.get("notices") or []:
        yield notice if isinstance(notice, dict) else {"code": notice, "level": "warning"}


def enrich_diagnosis(
    result: Arguments,
    runner: EccSubprocessRunner,
    project_args: list[str],
    workspace: Path,
    project_config: Path,
) -> None:
    status_settings = []
    with suppress(OSError, ValueError):
        status = runner.run("status", *project_args, "--json")
        rows = status if isinstance(status, list) else []
        if isinstance(status, dict):
            rows = [status, *status["steps"]] if isinstance(status.get("steps"), list) else [status]
        failures = []
        notices = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            status_settings.append(clock_settings(row))
            step = row.get("step") or row.get("stepId") or row.get("name")
            if step and (failure := failure_record(row)):
                failures.append({"step": step, **failure})
            if step:
                notices.extend({"step": step, **notice} for notice in step_notices(row))
            for key, value in row.items():
                if key == "no_clock" or key.startswith("no_clock_"):
                    result.setdefault(key, value)
        result.setdefault("stepFailures", failures)
        result.setdefault("notices", notices)
        # P1-N19: Surface aggregated playbook routing & A0 crash circuit-breaker state on diagnosis payload.
        routings = [
            {"step": f.get("step"), "code": f.get("code"), **f["routing"]}
            for f in failures
            if isinstance(f.get("routing"), dict)
        ]
        if routings:
            result.setdefault("diagnosticRouting", routings)
            halted = next((r for r in routings if r.get("halt_reason")), None)
            if halted is not None:
                result.setdefault(
                    "circuitBreaker",
                    {
                        "halted": True,
                        "reason": halted["halt_reason"],
                        "max_auto_tier": halted.get("max_auto_tier", "A0"),
                        "automatic_allowed": False,
                    },
                )
    _add_clockless_fields(result, status_settings, workspace, project_config)
    with suppress(OSError, ValueError):
        events = runner.run(
            "log", *project_args, "--events", "--json", "--level", "warning", "--limit", "20"
        )
        if isinstance(events, list):
            records = [row for row in events if isinstance(row, dict) and "log_status" not in row]
            if records:
                result.setdefault("warningEvents", records)

    attach_sta_attribution(result, workspace=workspace)
    attach_qor_v5_summary(result, workspace=workspace)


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
    if isinstance(early, dict) and (early.get("triggered") or early.get("severity") not in (None, "NONE")):
        triage["preRouteEarlyWarning"] = {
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
    if isinstance(power, dict) and (norm := _number(power.get("normalized_uw_per_mhz_kgate"))) is not None:
        triage["powerAdvisory"] = {
            "normalizedUwPerMhzKgate": round(norm, 3),
            "advisoryBand": power.get("advisory_band"),
            "referenceKind": power.get("reference_kind"),
        }

    prescriptions = report.get("prescriptions")
    if isinstance(prescriptions, list) and prescriptions:
        triage["prescriptions"] = [
            {
                "priorityRank": p.get("priority_rank"),
                "priorityTier": p.get("priority_tier"),
                "rootCauseCode": p.get("root_cause_code"),
                "title": p.get("title"),
                "rerunFromStep": p.get("rerun_from_step"),
                "recommendedRecipe": p.get("recommended_recipe"),
                "paramPatch": p.get("param_patch") if isinstance(p.get("param_patch"), dict) else {},
                "expectedImpact": p.get("expected_impact"),
                "guardrails": list(p.get("guardrails") or [])[:3],
                "confidence": p.get("confidence"),
            }
            for p in prescriptions[:3]
            if isinstance(p, dict)
        ]

    if triage:
        result.setdefault("qorTriage", triage)


def step_events(rows: Iterable[Arguments], args: Arguments) -> list[Arguments]:
    events = []
    for row in rows:
        step = row.get("stepId") or row.get("step") or row.get("name")
        if not step or (args.get("stepId") and args["stepId"].casefold() != step.casefold()):
            continue
        failure = failure_record(row)
        if failure or str(row.get("state", row.get("status", ""))).lower() == "failed":
            event = {"type": "step.finished", "level": "error", "step": step, "status": "failed"}
            if failure:
                event["failure"] = failure
            if excerpt := row.get("errorExcerpt"):
                event["excerpt"] = excerpt
            events.append(event)
        for notice in step_notices(row):
            events.append(
                {
                    "type": "step.notice",
                    "level": notice.get("level", "warning"),
                    "step": step,
                    "notice": notice,
                }
            )
    minimum = _LEVEL[args.get("level", "info")]
    return [row for row in events if _LEVEL.get(row["level"], 0) >= minimum][:30]
