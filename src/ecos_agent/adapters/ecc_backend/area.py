"""Local ECC Stage A measurements and physical library geometry."""

import re
from tempfile import TemporaryDirectory

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.measurement import (
    AREA_METRICS,
    fits,
    nonnegative,
    run_measurement,
    synthesis_options,
)
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.output_budget import OutputBudgeter

_PROFILE = "fast-estimate-v1"
_SCHEMA = "ecc-area-measurement-v1"
_INVENTORIES = ("unresolvedInstances", "inferredMemories", "warnings", "macroInventory")
_DETAILS = (
    "topModule",
    "nand2ReferenceMaster",
    "breakdown",
    "vtAreaBreakdown",
    "clocks",
    "ports",
    "inputDigest",
    "provenance",
    "synthesisStrategy",
    "libertyLefReconciliationPct",
    "structureFeatures",
    "resourceUsage",
)
_GEOMETRY = (
    "siteWidthUm",
    "siteHeightUm",
    "tapDistanceUm",
    "tapCellWidthUm",
    "sideEndcapWidthUm",
    "boundaryCapHeightUm",
    "macroPlacementHaloUm",
    "macroRoutingHaloUm",
    "macroDieMarginUm",
    "ioDieMarginUm",
    "cornerWidthUm",
    "signalPadWidthUm",
    "nand2ReferenceAreaUm2",
)
_PDK_TEXT = ("nand2ReferenceMaster", "pdkDigest", "libraryDigest")


def _measurement(data: Arguments, budget: OutputBudgeter) -> Arguments:
    status = data.get("status")
    timing = data.get("timing")
    if (
        data.get("schemaVersion") != _SCHEMA
        or data.get("profileId") != _PROFILE
        or status not in ("complete", "partial", "unmapped_memory", "unresolved_blackbox")
        or not all(nonnegative(data.get(key)) for key in AREA_METRICS)
        or type(data["mappedStdCellCount"]) is not int
        or not data["nand2ReferenceAreaUm2"]
        or not isinstance(timing, dict)
        or timing.get("method") != "abc_mapping_proxy"
        or timing.get("staAvailable") is not False
        or "verifiedFmaxMhz" not in timing
        or any(timing.get(k) is not None for k in ("verifiedFmaxMhz", "setupWnsNs", "holdWnsNs"))
        or (timing.get("abcDelayPs") is not None and not nonnegative(timing["abcDelayPs"]))
    ):
        raise ToolError(f"Invalid {_SCHEMA} measurement or timing proxy")
    for key in _INVENTORIES:
        rows = data.get(key)
        kind = str if key == "warnings" else dict
        if not isinstance(rows, list) or not all(isinstance(row, kind) for row in rows):
            raise ToolError(f"Invalid {_SCHEMA} {key}")

    core = {key: data[key] for key in ("schemaVersion", "profileId", "status", *AREA_METRICS)}
    core["timing"] = {
        key: timing.get(key)
        for key in (
            "method",
            "staAvailable",
            "abcDelayPs",
            "setupWnsNs",
            "holdWnsNs",
            "verifiedFmaxMhz",
        )
    }
    if status == "unresolved_blackbox":
        core["code"] = "UNRESOLVED_MACRO_GEOMETRY"
    result = {**core, **{key: data[key] for key in (*_INVENTORIES, *_DETAILS) if key in data}}
    if fits(result, budget):
        return result
    return _compact_measurement(core, data, budget)


def _compact_measurement(core: Arguments, data: Arguments, budget: OutputBudgeter) -> Arguments:
    # Keep the status and timing guarantees even when inventories dwarf the wire limit.
    compact = {**core, "truncated": True}
    if not fits(compact, budget):
        compact = {
            "status": core["status"],
            "timing": {k: core["timing"][k] for k in ("staAvailable", "verifiedFmaxMhz")},
            "truncated": True,
        }
    counts = {key: len(data[key]) for key in _INVENTORIES}
    if fits({**compact, "inventoryCounts": counts}, budget):
        compact["inventoryCounts"] = counts
    for key in _INVENTORIES:
        if fits({**compact, key: data[key][:1]}, budget):
            compact[key] = data[key][:1]
    for key in _DETAILS:
        if key in data and fits({**compact, key: data[key]}, budget):
            compact[key] = data[key]
    for key in _INVENTORIES:
        if key not in compact:
            continue
        # Find a fitting prefix without serializing once per inventory entry.
        rows = data[key]
        low, high = len(compact[key]), min(len(rows), budget.max_bytes)
        while low < high:
            mid = (low + high + 1) // 2
            if fits({**compact, key: rows[:mid]}, budget):
                low = mid
            else:
                high = mid - 1
        compact[key] = rows[:low]
    return compact


def area_estimate(
    project: LocalProject, runner: EccSubprocessRunner, args: Arguments, budget: OutputBudgeter
) -> Arguments:
    options = synthesis_options(args)
    with TemporaryDirectory(prefix="ecos-agent-area-") as output:
        data = run_measurement(
            runner,
            "area-estimate",
            *project.cli_args(),
            "--profile",
            _PROFILE,
            *options,
            "--output-dir",
            output,
            timeout=90,
        )
    return _measurement(data, budget)


def pdk_inspect(runner: EccSubprocessRunner, args: Arguments, budget: OutputBudgeter) -> Arguments:
    options = []
    if "pdk" in args:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args["pdk"]):
            raise ToolError("Invalid PDK identifier")
        options = ["--pdk", args["pdk"]]
    data = run_measurement(runner, "pdk", "inspect", *options, timeout=30)
    layers = data.get("routingLayers")
    if (
        not all(nonnegative(data.get(key)) for key in _GEOMETRY)
        or not all(data[key] for key in ("siteWidthUm", "siteHeightUm", "nand2ReferenceAreaUm2"))
        or not all(isinstance(data.get(key), str) and data[key] for key in _PDK_TEXT)
        or not isinstance(layers, list)
        or not all(isinstance(layer, str) for layer in layers)
    ):
        raise ToolError("Invalid ECC PDK geometry")
    result = {key: data[key] for key in (*_GEOMETRY, *_PDK_TEXT, "routingLayers")}
    if not fits(result, budget):
        raise ToolError("PDK geometry exceeds the response budget")
    return result
