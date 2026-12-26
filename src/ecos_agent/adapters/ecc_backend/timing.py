"""Local post-synthesis, zero-wireload STA from one ECC synthesis run."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.measurement import (
    fits,
    nonnegative,
    run_measurement,
    synthesis_options,
)
from ecos_agent.adapters.ecc_backend.measurement_errors import (
    AREA_FAILURES,
    AREA_METRICS,
    AREA_SCHEMA,
    TIMING_SCHEMA,
    invalid_document,
    invalid_input,
    measurement_error,
    warnings_for_output,
)
from ecos_agent.core.atomic import write_bytes_atomic
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import read_bytes
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.error_envelope import safe_text
from ecos_agent.security.output_budget import OutputBudgeter
from ecos_agent.security.path_guard import PathGuard

_STATUSES = (
    "complete",
    "unmapped_memory",
    "unresolved_blackbox",
    "no_constrained_paths",
)
_GROUPS = ("reg2reg", "in2reg", "reg2out", "in2out")
_CORNER = {
    "corner": "post_synthesis",
    "wireloadModel": "zero_wireload",
    "verifiedSignoffFmaxMhz": None,
}
_ALIASES = {
    "top": "topModule",
    "clock": "clockPort",
    "frequency_mhz": "frequencyMhz",
    "no_clock": "noClock",
    "top_paths": "topPaths",
}


def timing_estimate(
    project: LocalProject, runner: EccSubprocessRunner, args: Arguments, budget: OutputBudgeter
) -> Arguments:
    args = args.copy()
    for key, alias in _ALIASES.items():
        if key in args:
            if alias in args:
                raise invalid_input(f"Supply only one of {key} and {alias}")
            args[alias] = args.pop(key)
    profile = args.get("profile", "fast-timing-v1")
    limit = args.get("topPaths", 5)
    options = synthesis_options(args)
    with TemporaryDirectory(prefix="ecos-agent-timing-") as output:
        if "sdc" in args:
            source = Path(args["sdc"])
            if source.is_absolute():
                raise invalid_input("sdc must be project-relative")
            # Snapshot the guarded file so ECC cannot reopen a swapped project symlink.
            snapshot = Path(output) / "constraints.sdc"
            try:
                constraints = read_bytes(PathGuard(project.path).resolve_unlinked(source))
            except (ToolError, OSError):
                raise invalid_input("Invalid or unreadable project-relative sdc") from None
            write_bytes_atomic(snapshot, constraints)
            options.extend(("--sdc", str(snapshot)))
        data = run_measurement(
            runner,
            "timing-estimate",
            *project.cli_args(),
            "--profile",
            profile,
            *options,
            "--top-paths",
            str(limit),
            "--output-dir",
            output,
            timeout=90,
        )
    return _measurement(data, profile, limit, budget)


def _require(condition: bool, field: str) -> None:
    if not condition:
        raise invalid_document(f"Invalid {TIMING_SCHEMA} {field}")


def _numbers(data: Arguments, *keys: str) -> Arguments:
    result = {}
    for key in keys:
        if key in data:
            value = data[key]
            _require(
                type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max,
                key,
            )
            result[key] = value
    return result


def _counts(data: Arguments, *keys: str) -> Arguments:
    result = _numbers(data, *keys)
    for key, value in result.items():
        _require(type(value) is int and value >= 0, key)
    return result


def _strings(data: Arguments, *keys: str) -> Arguments:
    result = {}
    for key in keys:
        if key in data:
            _require(isinstance(data[key], str), key)
            result[key] = safe_text(data[key], 256)
    return result


def _rows(data: Arguments, key: str) -> list[Arguments]:
    rows = data.get(key, [])
    _require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), key)
    return rows


def _sta(sta: Arguments) -> Arguments:
    _require(all(k in sta and sta[k] == v for k, v in _CORNER.items()), "corner or signoff")
    fmax = sta.get("postSynthFmaxMhz")
    _require(fmax is None or nonnegative(fmax), "postSynthFmaxMhz")
    _require("setupWnsNs" in sta, "setupWnsNs")
    drv = sta.get("drvViolations", {})
    _require(isinstance(drv, dict), "drvViolations")
    groups = []
    for row in _rows(sta, "pathGroups")[:4]:
        _require(row.get("group") in _GROUPS, "pathGroups")
        groups.append(
            {
                "group": row["group"],
                **_numbers(row, "worstSlackNs", "worstArrivalNs", "worstRequiredNs"),
                **_counts(row, "violatingCount", "pathCount"),
            }
        )
    return {
        **_CORNER,
        **_numbers(
            sta,
            "targetFrequencyMhz",
            "clockPeriodNs",
            "setupWnsNs",
            "setupTnsNs",
            "holdWnsNs",
            "holdTnsNs",
        ),
        **_counts(sta, "setupNvp", "holdNvp"),
        "postSynthFmaxMhz": fmax,
        "drvViolations": _counts(drv, "maxTransition", "maxCapacitance", "maxFanout"),
        "pathGroups": groups,
    }


def _path(row: Arguments) -> Arguments:
    _require(row.get("pathGroup") in _GROUPS and "slackNs" in row, "criticalPaths")
    result = {
        **_counts(row, "rank", "logicLevels"),
        **_strings(row, "pathGroup", "startpoint", "endpoint", "bottleneckHint"),
        **_numbers(row, "slackNs", "arrivalNs", "requiredNs", "cellDelayNs", "netDelayNs"),
    }
    if "topCells" in row:
        result["topCells"] = [
            {**_strings(cell, "instance", "master"), **_numbers(cell, "delayNs")}
            for cell in _rows(row, "topCells")[:3]
        ]
    return result


def _area(area: Arguments) -> Arguments:
    _require(area.get("schemaVersion") == AREA_SCHEMA, "areaMeasurement")
    _require(
        area.get("status")
        in ("complete", "unmapped_memory", "unresolved_blackbox", "partial", *AREA_FAILURES),
        "area status",
    )
    summary = {"status": area["status"], **_numbers(area, *AREA_METRICS)}
    for key in AREA_METRICS:
        if key in summary:
            _require(nonnegative(summary[key]), key)
    if "mappedStdCellCount" in summary:
        _require(type(summary["mappedStdCellCount"]) is int, "mappedStdCellCount")
    counts = {}
    for key in ("inferredMemories", "unresolvedInstances", "macroInventory"):
        rows = _rows(area, key)
        counts[key] = len(rows)
        if rows and key != "macroInventory":
            summary[key] = [
                {
                    **_strings(row, "module", "name", "type", "master", "category"),
                    **_counts(
                        row, "bits", "width", "size", "depth", "count", "readPorts", "writePorts"
                    ),
                }
                for row in rows[:2]
            ]
    summary["inventoryCounts"] = counts
    return summary


def _measurement(data: Arguments, profile: str, limit: int, budget: OutputBudgeter) -> Arguments:
    status = data.get("status")
    _require(
        data.get("schemaVersion") == TIMING_SCHEMA
        and data.get("profileId") == profile
        and status in _STATUSES
        and "postSynthSta" in data
        and "criticalPaths" in data,
        "measurement",
    )
    if "sdcSource" in data:
        _require(
            data["sdcSource"] in ("auto_inferred", "generated_from_args", "user_sdc"), "sdcSource"
        )
    sta = data["postSynthSta"]
    paths = _rows(data, "criticalPaths")
    if status == "complete":
        _require(isinstance(sta, dict), "postSynthSta")
    else:
        _require(sta is None and not paths, "incomplete timing")
    area = data.get("areaMeasurement")
    _require(isinstance(area, dict) or (area is None and status != "complete"), "areaMeasurement")
    result: Arguments = {
        "schemaVersion": TIMING_SCHEMA,
        "profileId": profile,
        "status": status,
        "postSynthSta": _sta(sta) if sta is not None else None,
        "criticalPaths": [_path(row) for row in paths[:limit]],
        "areaSummary": _area(area) if area is not None else None,
        **_strings(data, "topModule", "synthesisStrategy", "inputDigest", "sdcSource"),
    }
    if status == "unresolved_blackbox":
        result["code"] = "UNRESOLVED_MACRO_GEOMETRY"
    if "sdcSummary" in data:
        sdc = data["sdcSummary"]
        _require(isinstance(sdc, dict), "sdcSummary")
        summary = _numbers(sdc, "clockPeriodNs", "targetFrequencyMhz")
        for key in ("clockPort", "sdcDigest"):
            if key in sdc:
                _require(sdc[key] is None or isinstance(sdc[key], str), key)
                summary[key] = safe_text(sdc[key], 256) if sdc[key] is not None else None
        if "isVirtualClock" in sdc:
            _require(type(sdc["isVirtualClock"]) is bool, "isVirtualClock")
            summary["isVirtualClock"] = sdc["isVirtualClock"]
        result["sdcSummary"] = summary
    warnings = data.get("warnings", [])
    _require(isinstance(warnings, list) and all(isinstance(w, str) for w in warnings), "warnings")
    result["warnings"] = warnings_for_output(warnings)
    if (
        len(paths) > limit
        or len(warnings) > len(result["warnings"])
        or any(len(row.get("topCells", [])) > 3 for row in paths[:limit])
        or (sta is not None and len(sta.get("pathGroups", [])) > 4)
        or (
            area
            and any(len(area.get(k, [])) > 2 for k in ("inferredMemories", "unresolvedInstances"))
        )
    ):
        result["truncated"] = True
    return result if fits(result, budget) else _compact(result, budget)


def _compact(result: Arguments, budget: OutputBudgeter) -> Arguments:
    # Preserve timing semantics even at the minimum configured frame size.
    sta = result["postSynthSta"]
    compact: Arguments = {
        "status": result["status"],
        "postSynthSta": dict(_CORNER) if sta else None,
        "criticalPaths": [],
        "truncated": True,
    }
    if "code" in result:
        compact["code"] = result["code"]
    if not fits(compact, budget):
        raise measurement_error("mcp.wire_budget_exceeded")
    if sta:
        keys = ("setupWnsNs", "postSynthFmaxMhz", "clockPeriodNs", "targetFrequencyMhz")
        reduced = {**_CORNER, **{k: sta[k] for k in keys if k in sta}}
        for candidate in (sta, reduced, {**_CORNER, "setupWnsNs": sta["setupWnsNs"]}):
            if fits({**compact, "postSynthSta": candidate}, budget):
                compact["postSynthSta"] = candidate
                break
    for key in ("schemaVersion", "profileId", "sdcSource", "areaSummary"):
        if key in result and fits({**compact, key: result[key]}, budget):
            compact[key] = result[key]
    if "areaSummary" not in compact and (area := result["areaSummary"]):
        summary = {k: area[k] for k in ("status", *AREA_METRICS, "inventoryCounts") if k in area}
        if fits({**compact, "areaSummary": summary}, budget):
            compact["areaSummary"] = summary
    # Reserve one summary per path before expanding any long endpoint names.
    paths = compact["criticalPaths"]
    for path in result["criticalPaths"]:
        row = {k: path[k] for k in ("rank", "pathGroup", "slackNs", "logicLevels") if k in path}
        if not fits({**compact, "criticalPaths": [*paths, row]}, budget):
            break
        paths.append(row)
    for i, row in enumerate(paths):
        paths[i] = {k: v for k, v in result["criticalPaths"][i].items() if k != "topCells"}
        if not fits(compact, budget):
            paths[i] = row
    for key in ("warnings", "sdcSummary", "topModule", "synthesisStrategy", "inputDigest"):
        if key in result and fits({**compact, key: result[key]}, budget):
            compact[key] = result[key]
    return compact
