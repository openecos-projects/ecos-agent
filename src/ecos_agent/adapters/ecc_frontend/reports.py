"""Adapt the optional ECC-FE CLI to the local MCP tool contract."""

from contextlib import suppress
from pathlib import Path

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.security.path_guard import PathGuard, read_object

_FINDING_LIMIT = 20


def _object(value: object) -> Arguments:
    return value if isinstance(value, dict) else {}


def _records(value: object) -> list[Arguments]:
    if isinstance(value, dict):
        value = value.get("records", [value])
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _report_record(result: object, kind: str) -> Arguments:
    records = _records(result)
    for row in records:
        if row.get("kind") == kind:
            return row
    error = next((row for row in records if row.get("kind") == "error"), {})
    raise ToolError(f"ECC-FE did not return {kind}: {error.get('error', 'missing record')}")


def _simulation_metrics(report: Arguments) -> Arguments:
    sim = _object(_object(report.get("qor")).get("sim"))
    metrics = _object(sim.get("metrics"))
    return {
        row["id"]: row.get("value")
        for row in _records(metrics.get("metrics"))
        if isinstance(row.get("id"), str)
    }


def _coverage(report: Arguments, guard: PathGuard, metrics: Arguments) -> Arguments:
    sim = _object(_object(report.get("qor")).get("sim"))
    score = _object(_object(sim.get("summary")).get("score"))
    coverage_score = metrics.get("coverage_score")
    for component in _records(score.get("components")):
        if component.get("id") == "code_coverage" and component.get("evaluated") is True:
            earned, possible = component.get("earned"), component.get("possible")
            if (
                isinstance(earned, (float, int))
                and isinstance(possible, (float, int))
                and possible > 0
            ):
                coverage_score = round(100 * earned / possible, 3)
            break

    passed = metrics.get("passed_case_count")
    failed = metrics.get("failed_case_count")
    cases = None
    if type(passed) is int and type(failed) is int:
        cases = {"passed": passed, "failed": failed, "total": passed + failed}
    return {
        "coverageScore": coverage_score,
        "lineCoverage": metrics.get("line_coverage"),
        "branchCoverage": metrics.get("branch_coverage"),
        "simCases": cases,
        "reviewFindings": _review_findings(report, guard),
    }


def _review_findings(report: Arguments, guard: PathGuard) -> list[Arguments]:
    detail = _object(report.get("detail_paths")).get("review")
    review = _object(_object(report.get("qor")).get("review"))
    hotspots = _records(_object(review.get("hotspots")).get("hotspots"))
    findings = []
    if isinstance(detail, str):
        # QoR hotspots omit source line numbers. Read the sibling review report for locations.
        with suppress(OSError, ValueError):
            path = guard.resolve_unlinked(Path(detail).with_name("rtl_review.json"))
            issues = _records(read_object(path).get("issues"))
            findings = [row for row in issues if row.get("waived") is not True]
    return [
        {
            "file": str(
                row.get("file") or _object(row.get("source")).get("path") or row.get("source") or ""
            )[:512],
            "line": row.get("line"),
            "severity": str(row.get("severity", ""))[:32],
            "message": str(row.get("detail") or row.get("description") or row.get("title") or "")[
                :512
            ],
        }
        for row in (findings or hotspots)[:_FINDING_LIMIT]
    ]


def freshness(report: Arguments) -> Arguments:
    return {
        key: report[key]
        for key in (
            "freshness",
            "freshness_reason",
            "stale",
            "stale_steps",
            "stale_reasons",
            "previous_success_at",
            "preserved_downstream",
            "preserved_steps",
            "resume_cmd",
            "review_scope",
        )
        if key in report
    }


def failure_summary(result: object, step: str) -> Arguments:
    for row in _records(result):
        if row.get("kind") == "failure" and row.get("step") == step:
            return {
                key: row[key][:512] if isinstance(row[key], str) else row[key]
                for key in (
                    "step",
                    "section",
                    "state",
                    "failed",
                    "reason",
                    "advice",
                    "causes",
                    "detail",
                    "doctor_cmd",
                    "rerun_cmd",
                )
                if key in row and isinstance(row[key], (str, bool, int))
            }
    return {}
