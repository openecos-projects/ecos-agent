"""Compact cloud runtime discovery for tool output."""

from __future__ import annotations

from ecos_agent.security.output_budget import OutputBudgeter, json_text

_CAPABILITIES_OPTIONAL_KEYS = (
    "pdks",
    "runner",
    "quota",
    "usage",
    "ecc",
    "templates",
    "preflight",
)


def _pick_dict(source: dict[str, object], *keys: str) -> dict[str, object]:
    return {key: source[key] for key in keys if key in source}


def _compact_design(design: object) -> object:
    if not isinstance(design, dict) or not isinstance(io_pins := design.get("io_pins"), dict):
        return design
    pin_list = io_pins.get("list")
    if not isinstance(pin_list, list) or len(pin_list) <= 10:
        return design
    sample_size = 8
    return {
        **design,
        "io_pins": {
            "number": io_pins.get("number", len(pin_list)),
            "sample": [
                name
                for pin in pin_list[:sample_size]
                if isinstance(pin, dict) and (name := pin.get("name"))
            ],
            "omitted": len(pin_list) - sample_size,
        },
    }


def compact_runtime(runtime: object) -> object:
    if not isinstance(runtime, dict) or not isinstance(mpcs := runtime.get("mpcs"), list):
        return runtime
    compact_mpcs = []
    for mpc in mpcs:
        if (
            isinstance(mpc, dict)
            and isinstance(spec := mpc.get("spec"), dict)
            and isinstance(designs := spec.get("designs"), list)
        ):
            mpc = {**mpc, "spec": {**spec, "designs": [_compact_design(d) for d in designs]}}
        compact_mpcs.append(mpc)
    return {**runtime, "mpcs": compact_mpcs}


def compact_capabilities(
    user: object, raw_runtime: object, *, budgeter: OutputBudgeter | None = None
) -> dict[str, object]:
    """Keep cloud capabilities discovery fields intact within the ADR-D3 wire budget."""
    runtime = compact_runtime(raw_runtime)
    result: dict[str, object] = {"user": user, "runtime": runtime}
    active_budgeter = budgeter or OutputBudgeter()

    def fits(candidate: dict[str, object]) -> bool:
        try:
            text = json_text(candidate)
        except (TypeError, ValueError):
            return False
        return active_budgeter.fits_wire_budget(text)

    if not isinstance(runtime, dict) or fits(result):
        return result

    summary: dict[str, object] = {}
    compact: dict[str, object] = {"user": user, "runtime": summary}
    pdks = runtime.get("pdks")
    if isinstance(pdks, list):
        primary = next(
            (item for item in pdks if isinstance(item, dict) and item.get("id") == "ics55"),
            pdks[0] if pdks and isinstance(pdks[0], dict) else None,
        )
        if isinstance(primary, dict):
            identity = _pick_dict(primary, "id", "pdkFamily", "track", "available")
            if fits({"user": user, "runtime": {"pdks": [identity]}}):
                summary["pdks"] = [identity]

    mpcs = runtime.get("mpcs")
    minimal_mpcs = (
        [
            _pick_dict(item, "id", "version", "contractVersion", "available")
            for item in mpcs
            if isinstance(item, dict)
        ]
        if isinstance(mpcs, list)
        else mpcs
    )
    if mpcs is not None and fits({"user": user, "runtime": {**summary, "mpcs": mpcs}}):
        summary["mpcs"] = mpcs
    elif minimal_mpcs is not None and fits(
        {"user": user, "runtime": {**summary, "mpcs": minimal_mpcs}}
    ):
        summary["mpcs"] = minimal_mpcs

    for key in _CAPABILITIES_OPTIONAL_KEYS:
        if key not in runtime:
            continue
        candidate = {"user": user, "runtime": {**summary, key: runtime[key]}}
        if fits(candidate):
            summary[key] = runtime[key]
    return compact


def _mark_truncated_section(payload: dict[str, object], section: str) -> None:
    bounds = payload.get("bounds")
    next_bounds: dict[str, object] = dict(bounds) if isinstance(bounds, dict) else {}
    existing = next_bounds.get("truncatedSections")
    sections = (
        {item for item in existing if isinstance(item, str)}
        if isinstance(existing, list)
        else set()
    )
    sections.add(section)
    next_bounds["truncatedSections"] = sorted(sections)
    payload["bounds"] = next_bounds


def compact_diagnostics(payload: object, *, budgeter: OutputBudgeter | None = None) -> object:
    """Compact verbose workspace diagnostics so healthy responses fit the ADR-D3 budget."""
    if not isinstance(payload, dict):
        return payload
    active_budgeter = budgeter or OutputBudgeter()

    def fits(candidate: dict[str, object]) -> bool:
        try:
            return active_budgeter.fits_wire_budget(json_text(candidate))
        except (TypeError, ValueError):
            return False

    if fits(payload):
        return payload

    out: dict[str, object] = dict(payload)
    flow = out.get("flow")
    if isinstance(flow, dict) and isinstance(steps := flow.get("steps"), list):
        active_steps = [
            step
            for step in steps
            if not (
                isinstance(step, dict)
                and str(step.get("state", "")).lower() in {"not-started", "unstart"}
            )
        ]
        if len(active_steps) < len(steps):
            out["flow"] = {**flow, "steps": active_steps}
            _mark_truncated_section(out, "flow.steps")
            if fits(out):
                return out

    readiness = out.get("readiness")
    if isinstance(readiness, dict) and isinstance(checks := readiness.get("checks"), list):
        failing_checks = [
            chk for chk in checks if not (isinstance(chk, dict) and chk.get("status") == "pass")
        ]
        out["readiness"] = {**readiness, "checks": failing_checks[:4]}
        _mark_truncated_section(out, "readiness.checks")
        if fits(out):
            return out

    qor = out.get("qor")
    if isinstance(qor, dict):
        slim_qor = {k: v for k, v in qor.items() if k not in {"stageDeltas", "spatialSummary"}}
        if isinstance(sta := slim_qor.get("sta"), dict) and sta.get("criticalPaths"):
            slim_qor["sta"] = {**sta, "criticalPaths": []}
        if isinstance(drc := slim_qor.get("drc"), dict) and drc.get("hotspots"):
            slim_qor["drc"] = {**drc, "hotspots": []}
        out["qor"] = slim_qor
        _mark_truncated_section(out, "qor")
        if fits(out):
            return out

    for section in ("suggestedActions", "checklist", "qor", "readiness"):
        if section in out:
            out.pop(section, None)
            _mark_truncated_section(out, section)
            if fits(out):
                return out
    return out
