"""Read bounded timing evidence owned by the committed STA step."""

import heapq
import json
import math
from contextlib import suppress
from itertools import islice
from pathlib import Path

from ecos_agent.adapters.ecc_backend.brief import records
from ecos_agent.adapters.ecc_backend.quality import COMPLETE, number
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary, read_bytes
from ecos_agent.security.path_guard import PathGuard, read_object

_COUNTS = ("total_violating_endpoints", "reported_violating_endpoints")
_FLAGS = ("details_truncated", "endpoints_truncated")


def _summary(row: Arguments) -> Arguments:
    result: Arguments = {}
    for key in (*_COUNTS, "detailed_violating_paths", "detailed_violating_endpoints"):
        if key in row:
            n = number(row[key])
            result[key] = int(n) if n is not None and n.is_integer() and n >= 0 else None
    for key in _FLAGS:
        if isinstance(row.get(key), bool):
            result[key] = row[key]
    for key in ("corner", "analysis_type", "coverage_status", "truncation_reason"):
        if isinstance(row.get(key), str):
            result[key] = row[key][:160]
    return result


def _coverage(data: Arguments) -> Arguments:
    result = _summary(data)
    rows = records(data.get("coverage"))
    if rows:
        result.update(coverage=[_summary(row) for row in rows[:8]], coverageTotal=len(rows))
        for key in _FLAGS:
            if any(row.get(key) is True for row in rows):
                result[key] = True
    missing = data.get("missing_corners")
    if isinstance(missing, list):
        result["missing_corners"] = [item[:96] for item in missing[:8] if isinstance(item, str)]
    return result


def _directory(guard: PathGuard, snapshot: Arguments, steps: Arguments) -> Path | None:
    if "sta" in steps and str(steps["sta"]).lower() not in COMPLETE:
        return None
    if "sta" in (snapshot.get("stalePredecessor") or {}).get("invalidatedStepIds", []):
        return None
    ledger = guard.resolve_unlinked("home/flow.json")
    flows = [snapshot.get("flow", {})]
    if ledger.is_file():
        flows.append(read_object(ledger))
    directories = set()
    for flow in flows:
        rows = [r for r in records(flow.get("steps")) if r.get("name") == "sta"]
        if not rows:
            continue
        row = rows[0]
        if len(rows) != 1 or row.get("stale") or str(row.get("state")).lower() not in COMPLETE:
            return None
        if (directory := row.get("directory")) is not None:
            if not isinstance(directory, str) or not directory or Path(directory).name != directory:
                return None
            directories.add(directory)
    if len(directories) != 1:
        return None
    return guard.resolve_unlinked(directories.pop())


def _paths(data: object) -> list[Arguments]:
    if isinstance(data, dict):
        data = data.get("issues", data.get("paths", data.get("criticalPaths")))
    return records(data)


def _slack(path: Arguments) -> float:
    slack = number(path.get("slack_ns", path.get("slackNs")))
    return slack if slack is not None else math.inf


def _legacy_files(directory: Path, feature: Path):
    if feature.is_dir():
        for parent in islice(feature.iterdir(), 64):
            if parent.is_symlink() or not parent.is_dir():
                continue
            yield parent / "timing_paths.json"
            for rc in islice(parent.iterdir(), 64):
                if not rc.is_symlink() and rc.is_dir():
                    yield rc / "timing_paths.json"
    for name in (
        "analysis/timing_paths.json",
        "analysis/timing_summary.json",
        "timing_paths.json",
        "timing_summary.json",
    ):
        yield directory / name


def _published_files(feature: Path, manifest: Path):
    data = read_object(manifest)
    corners = data.get("corners")
    if data.get("schema_version", 1) != 1 or not isinstance(corners, list):
        return
    for label in corners:
        if not isinstance(label, str):
            continue
        parts = label.split("/")
        if len(parts) in (1, 2) and all(
            p and p not in (".", "..") and "\\" not in p for p in parts
        ):
            yield feature / label / "timing_paths.json"


def timing_evidence(
    workspace: Path, snapshot: Arguments, steps: Arguments
) -> tuple[list[Arguments], Arguments]:
    guard = PathGuard(workspace)
    directory = _directory(guard, snapshot, steps)
    if directory is None:
        return [], {}
    issues = guard.resolve_unlinked(directory / "analysis/sta_timing_issues.json")
    if issues.is_file():
        with suppress(ValueError, OSError):
            data = json.loads(read_bytes(issues))
            if isinstance(data, dict) and isinstance(data.get("issues"), list):
                return heapq.nsmallest(5, _paths(data), key=_slack), _coverage(data)
    feature = guard.resolve_unlinked(directory / "feature")
    manifest = guard.resolve_unlinked(feature / "sta_published_corners.json")
    files = (
        _published_files(feature, manifest)
        if manifest.exists()
        else _legacy_files(directory, feature)
    )
    best: list[Arguments] = []
    remaining = 32 * 1024 * 1024
    for path in islice(files, 128):
        with suppress(ValueError, OSError):
            file = guard.resolve_unlinked(path)
            if not file.is_file():
                continue
            limit = min(remaining, 16 * 1024 * 1024)
            if file.stat().st_size > limit:
                continue
            payload = read_bytes(file, limit)
            remaining -= len(payload)
            best = heapq.nsmallest(5, [*best, *_paths(json.loads(payload))], key=_slack)
    return best, {}


def corner_progress(workspace: Path) -> Arguments:
    """Read the latest run's bounded event tail. Samples only change on progress."""
    guard = PathGuard(workspace)
    with suppress(OSError, ValueError):
        log = guard.resolve_unlinked("log")
        latest = max(
            (p for p in log.glob("*.events.jsonl") if not p.is_symlink() and p.is_file()),
            key=lambda p: p.stat().st_mtime_ns,
            default=None,
        )
        if latest is None:
            return {}
        limit = 128 * 1024
        with open_binary(guard.resolve_unlinked(latest)) as stream:
            stream.seek(max(0, stream.seek(0, 2) - limit))
            lines = stream.read(limit).splitlines()
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("event", event.get("type"))
            if kind in ("run.finished", "run.started"):
                break
            if event.get("step") != "sta":
                continue
            if kind in ("step.started", "step.finished"):
                break
            data = event.get("data")
            if kind == "step.progress" and isinstance(data, dict):
                done, total = data.get("completed_corners"), data.get("total_corners")
                if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
                    return {"completedCorners": done, "totalCorners": total}
    return {}
