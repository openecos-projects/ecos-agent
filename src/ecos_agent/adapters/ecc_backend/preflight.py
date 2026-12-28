"""Retain actionable ECC preflight evidence, including compact legacy checks."""

from ecos_agent.adapters.ecc_backend.brief import fields, records
from ecos_agent.core.models import Arguments

_DETAILS = "role path kind found_at"


def _rcx_details(result: Arguments) -> None:
    # Some ECC v2 projections keep only facts.detail and the original remediation.
    # Accept just the two known message forms, giving explicit fields precedence.
    text = str(result.get("remediation", ""))
    path = result.get("path")
    if not isinstance(path, str) or not path:
        return
    if text.startswith("Restore missing RCX ") and text.endswith(f": {path}."):
        result.setdefault(
            "role", text.removeprefix("Restore missing RCX ").removesuffix(f": {path}.")
        )
        result.setdefault("kind", "missing")
        result.setdefault("found_at", [])
    elif text.startswith("RCX ") and text.endswith(" under the PDK root."):
        role, marker, found = (
            text.removeprefix("RCX ")
            .removesuffix(" under the PDK root.")
            .partition(f" wrong_path: expected {path}, found ")
        )
        if marker and found:
            result.setdefault("role", role)
            result.setdefault("kind", "wrong_path")
            result.setdefault("found_at", found.split(", "))


def diagnostic(row: Arguments) -> Arguments:
    result = fields(
        row,
        "code severity cause_step step recovery_start_step blocked_steps affected_steps "
        "scope category summary remediation hint detail " + _DETAILS,
        limit=1024,
    )
    result.setdefault("code", row.get("component") or row.get("id") or "preflight_blocked")
    facts = row.get("facts")
    if isinstance(facts, dict):
        result.update(fields(facts, "detail " + _DETAILS, limit=1024))
    if isinstance(result.get("detail"), dict):
        result.update(fields(result.pop("detail"), _DETAILS, limit=1024))
    actions = records(row.get("actions"))
    if not result.get("remediation"):
        text = (
            result.get("hint")
            or next((a["label_fallback"] for a in actions if a.get("label_fallback")), None)
            or result.get("summary")
        )
        if text:
            result["remediation"] = str(text)[:1024]
    if result["code"] in ("pdk-rcx", "config-emir"):
        if isinstance(result.get("detail"), str):
            result.setdefault("path", result["detail"])
        result["guidance"] = (
            "Check the RCX process map and ITF in the base PDK. The GDS layer map serves "
            "a different purpose. Restore the base PDK if these files are missing or misplaced."
            if result["code"] == "pdk-rcx"
            else "Check emir.technology_file_path and the configured EMIR .tech file."
        )
    if result["code"] == "pdk-rcx":
        _rcx_details(result)
    return result


def blocking_records(preflight: Arguments) -> list[Arguments]:
    rows = []
    seen = set()
    for key in ("diagnostics", "checks", "issues"):
        for row in records(preflight.get(key)):
            severity = row.get("severity", row.get("status"))
            if row.get("required") is False and not row.get("blocking"):
                continue
            if severity not in ("blocker", "blocked", "error", "fail", "failed") and not row.get(
                "blocking"
            ):
                continue
            item = diagnostic(row)
            step = item.get("cause_step") or item.get("step")
            identity = (item["code"], step)
            if key == "checks" and identity in seen:
                continue
            rows.append(item)
            if key == "diagnostics":
                seen.add(identity)
    earliest = preflight.get("earliest_blocked_step")
    if preflight.get("status") in ("failed", "blocked") and (
        not rows
        or earliest
        and not any(earliest == (row.get("cause_step") or row.get("step")) for row in rows)
    ):
        rows.append({"code": "preflight_blocked", "cause_step": earliest})
    return rows


def preflight_summary(preflight: Arguments) -> Arguments:
    summary = fields(preflight, "status earliest_blocked_step")
    if blockers := blocking_records(preflight):
        summary.update(blockers=blockers[:5], blockerCount=len(blockers))
    return summary
