"""Check the scope of a measured candidate before comparing it to its source."""

import hashlib
import json
from pathlib import Path

from ecos_agent.adapters.ecc_backend.knobs import GRID, normalized
from ecos_agent.adapters.ecc_backend.quality import read_snapshot
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.path_guard import PathGuard

_THREAD_KEYS = (
    "placeopt.num_threads",
    "placeopt.sta_threads",
    "placeopt.rt_threads",
    "placement:placeopt.num_threads",
    "cts:placeopt.num_threads",
    "routing:placeopt.num_threads",
    "cts.num_threads",
    "routing.num_threads",
    "place.num_threads",
    "placement:place.num_threads",
    "legalization.num_threads",
    "legalization:legalization.num_threads",
    "floorplan.ifp.thread_number",
    "route.RT.-thread_number",
    "rcx.thread_num",
    "sta.max_parallel_corners",
)


def input_digest(
    root: Path, snapshot: Arguments, *, pending: frozenset[Path] = frozenset()
) -> str | None:
    """Compare saved design intent, PDK binding and copied RTL / constraint files.

    Per-workspace paths are rebased by ECC. Do not compare their absolute names
    or include input text and path names in a public receipt.
    """
    spec = snapshot.get("workspaceSpec") or {}
    origin = PathGuard(root).resolve_unlinked("origin")
    if not spec and not origin.is_dir():
        return None
    identity = {key: spec.get(key) for key in ("design", "pdk", "inputMode", "inputs", "flow")}
    identity["pdkBinding"] = (snapshot.get("workspaceBindings") or {}).get("pdk")
    identity["constraints"] = {
        key: value
        for key, value in (spec.get("parameters") or {}).items()
        if key.startswith("design.")
        or key in ("flow.no_clock", "qor.profile", "floorplan.die_builder.mode")
    }
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode())
    if origin.is_dir():
        guard = PathGuard(origin)
        for path in sorted(origin.rglob("*")):
            checked = guard.resolve_unlinked(path)
            if checked.is_dir():
                continue
            relative = checked.relative_to(origin)
            if relative in pending:
                digest.update(str(relative).encode() + b"\x00" + b"pending_sdc")
                continue
            file_hash = hashlib.sha256()
            with open_binary(checked) as stream:
                while chunk := stream.read(1024 * 1024):
                    file_hash.update(chunk)
            digest.update(str(relative).encode() + b"\x00" + file_hash.digest())
    return digest.hexdigest()


def _pending_sdc(source: Path, fork: Path) -> frozenset[Path]:
    """ECC fills the generated IO constraints after it loads the design.

    Defer comparison only for a recognized generated pair with the timing
    source present. The original timing input stays in the comparison.
    """
    header = b"# ECC-generated SDC file"
    placeholder = b'error "ECC must load the design before selecting timing IO constraints"'
    original = PathGuard(source).resolve_unlinked("origin")
    copied = PathGuard(fork).resolve_unlinked("origin")
    if not any(copied.glob("*.timing.toml")):
        return frozenset()
    pending = set()
    for directory in ("pre_CTS", "post_CTS"):
        folder = PathGuard(copied).resolve_unlinked(directory)
        for path in folder.glob("*.tcl"):
            relative = path.relative_to(copied)
            other = PathGuard(original).resolve_unlinked(relative)
            if not other.is_file():
                continue
            with open_binary(PathGuard(copied).resolve_unlinked(relative)) as stream:
                lines = stream.read(8192).splitlines()
            if not lines or lines[0] != header or placeholder not in lines:
                continue
            with open_binary(other) as stream:
                if stream.readline(128).rstrip() == header:
                    pending.add(relative)
    return frozenset(pending)


def _saved_value(value: object, root: Path) -> object:
    # ECC rebases per-workspace files such as config/ics55_synthetic.tech.
    # Only compare names here, and never follow a path from a parameter.
    if isinstance(value, dict):
        return {k: _saved_value(v, root) for k, v in value.items()}
    if isinstance(value, list):
        return [_saved_value(v, root) for v in value]
    if isinstance(value, str) and value.startswith(str(root) + "/"):
        return ("workspace", value.removeprefix(str(root) + "/"))
    return value


def _thread_changes(params: Arguments, actual: Arguments) -> Arguments:
    # Never copy arbitrary workspace parameter names, values or paths to a receipt.
    changes = {}
    for key in _THREAD_KEYS:
        before, after = normalized(params.get(key)), normalized(actual.get(key))
        if before != after and isinstance(before, (int, float)) and isinstance(after, (int, float)):
            changes[key] = {"expected": before, "observed": after}
    return changes


def mismatch(
    project: LocalProject,
    state: Arguments,
    candidate: Arguments,
    *,
    details: Arguments | None = None,
    before_run: bool = False,
) -> str | None:
    source = state["workspaceId"]
    target = candidate["workspaceId"]
    if project.entry(target).get("source_workspace_id") != source:
        return "lineage_changed"
    source_root, target_root = project.workspace(source), project.workspace(target)
    baseline = read_snapshot(source_root, source)
    if (
        state.get("_baselineRevision") is not None
        and baseline.get("workspaceRevision") != state["_baselineRevision"]
    ):
        return "baseline_changed"
    trial = read_snapshot(target_root, target)
    if (
        candidate.get("revision") is not None
        and trial.get("workspaceRevision") != candidate["revision"]
    ):
        return "candidate_changed"
    if digest := state.get("_inputDigest"):
        if input_digest(source_root, baseline) != digest:
            return "baseline_changed"
        observed = input_digest(target_root, trial)
        if observed != digest:
            pending = _pending_sdc(source_root, target_root) if before_run else frozenset()
            if not pending or input_digest(source_root, baseline, pending=pending) != input_digest(
                target_root, trial, pending=pending
            ):
                return "input_mismatch"
        if before_run:
            # Even a generated placeholder must stay byte-identical between
            # the initial configuration check and a queued automatic run.
            if candidate.get("_appliedInputDigest", observed) != observed:
                return "input_mismatch"
            if details is not None:
                details["_appliedInputDigest"] = observed
    # Equal copied files do not prove that both runs selected the same SDC
    # or file list. A fork can rebase its own paths, but cannot point back
    # into its parent or silently select a different file from origin.
    source_inputs = (baseline.get("workspaceBindings") or {}).get("inputs")
    trial_inputs = (trial.get("workspaceBindings") or {}).get("inputs")
    if _saved_value(source_inputs, source_root) != _saved_value(trial_inputs, target_root):
        return "input_mismatch"
    params = (baseline.get("workspaceSpec") or {}).get("parameters") or {}
    actual = (trial.get("workspaceSpec") or {}).get("parameters") or {}
    if params or actual:
        if details is not None and (changes := _thread_changes(params, actual)):
            details["threadChanges"] = changes
            details["hint"] = (
                "Check ECC_THREADS, CPU affinity and explicit step thread counts "
                "against the baseline before starting a new session."
            )
        for key in params.keys() | actual.keys() | candidate["params"].keys():
            if key == "flow.skip_display_plots":
                continue  # candidate_create disables plots independently of the QoR plan.
            if key not in actual or (key not in params and key not in candidate["params"]):
                return "parameter_mismatch"
            expected = candidate["params"].get(key, params.get(key))
            if key in GRID:
                if normalized(actual[key]) != normalized(expected):
                    return "parameter_mismatch"
            elif _saved_value(actual[key], target_root) != _saved_value(expected, source_root):
                return "parameter_mismatch"
    return None


def verify_candidate(
    project: LocalProject, state: Arguments, candidate: Arguments, *, before_run: bool = False
) -> bool:
    expected = (
        {**candidate, "revision": candidate.get("appliedRevision")} if before_run else candidate
    )
    details: Arguments = {}
    reason = mismatch(project, state, expected, details=details, before_run=before_run)
    applied = details.pop("_appliedInputDigest", None)
    if reason:
        failure = {
            "code": reason,
            "phase": "before_run" if before_run else "after_run",
            "reason": "Workspace identity, inputs or applied parameters differ from the planned trial.",
            **details,
        }
        candidate.update(status="stopped" if before_run else "failed", failure=failure)
        state.update(
            status="failed",
            stopReason=reason,
            lastFailure={"workspaceId": candidate["workspaceId"], **failure},
        )
        return False
    if before_run and applied:
        candidate["_appliedInputDigest"] = applied
    if not before_run:
        candidate["comparisonScope"] = (
            "saved_inputs" if state.get("_inputDigest") else "metrics_only"
        )
    return True
