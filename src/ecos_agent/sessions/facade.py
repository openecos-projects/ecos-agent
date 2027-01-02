"""Manage durable, parameter-only local tuning sessions."""

import os
import time
import uuid

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.knobs import STRATEGY, assignments, catalog_for_session
from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
from ecos_agent.adapters.ecc_backend.quality import COMPLETE, read_snapshot, step_states
from ecos_agent.adapters.ecc_backend.signoff import verify_lec
from ecos_agent.contracts.catalog import BUDGET
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.launch import launch_worker
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.redaction import redact
from ecos_agent.sessions.standalone.comparison import input_digest, verify_candidate
from ecos_agent.sessions.standalone.evidence import (
    evidence,
    goal_check,
    progress,
    snapshot_evidence,
)
from ecos_agent.sessions.standalone.goals import downstream_steps, resolve_goals
from ecos_agent.sessions.standalone.managed import managed_planner
from ecos_agent.sessions.standalone.planner import active_stages, blocker, categories, proposals
from ecos_agent.sessions.standalone.project_quality import preview, review_completed
from ecos_agent.sessions.standalone.ranking import DONE, rank_finished
from ecos_agent.sessions.standalone.runtime_identity import identify, verify_runtime
from ecos_agent.sessions.standalone.store import Store

from .provider import STANDALONE, ownership

ACTIVE = {"running", "awaiting_approval"}
_RETIRED_STEPS = {"preplace", "diff_opt", "diff_sizing", "legalization", "timing_optimization"}


def receipt(state: Arguments) -> Arguments:
    result = {k: v for k, v in state.items() if not k.startswith("_")}
    result["rounds"] = [
        {
            "round": r["round"],
            **({"decision": r["decision"]} if "decision" in r else {}),
            "candidates": [
                {
                    k: c[k]
                    for k in (
                        "workspaceId",
                        "status",
                        "params",
                        "metrics",
                        "removed",
                        "failure",
                        "comparison",
                        "comparisonScope",
                        "parameterPreview",
                        "projectComparison",
                        "goalSatisfied",
                        "progress",
                    )
                    if k in c
                }
                for c in r["candidates"]
            ],
        }
        for r in state["rounds"]
    ]
    return result


def elapsed(state: Arguments) -> int:
    return max(0, int(time.time() - state["_started"]))


def interrupted(state: Arguments, code: str, error: Exception) -> None:
    """Expose a safe operation and the recorded session, never a raw exception."""
    detail = {"code": code}
    if isinstance(error, ToolError) and str(error).startswith(
        ("ECC command ", "ECC CLI unavailable", "Managed planner ", "Configure ECC_TUNE_")
    ):
        detail["reason"] = str(redact(str(error)))[:200]
    elif isinstance(error, ToolError) and "rolled back" in str(error):
        detail["reason"] = "Candidate configuration failed and its fork was rolled back."
    else:
        detail["reason"] = "Inspect the registered candidates and session before another start."
    latest = state["rounds"][-1]["candidates"] if state["rounds"] else []
    for candidate in latest:
        if candidate["status"] in {"running", "planned"}:
            detail["workspaceId"] = candidate["workspaceId"]
            candidate.update(status="stopped", failure=detail)
            break
    state.update(status="failed", stopReason=code, lastFailure=detail, wallSec=elapsed(state))


def refresh(project: LocalProject, state: Arguments, runner: EccSubprocessRunner) -> None:
    if state["status"] not in ACTIVE:
        return
    state["wallSec"] = elapsed(state)
    completed = False
    for c in state["rounds"][-1]["candidates"]:
        if c["status"] in DONE:
            continue
        if state["plannerMode"] != "step_approval" and c["status"] != "running":
            continue
        metrics, steps, revision = evidence(project, c["workspaceId"], state["toStep"])
        c["metrics"] = metrics
        c["progress"] = progress(
            steps, state["fromStep"], state["toStep"], project.workspace(c["workspaceId"])
        )
        if state["plannerMode"] == "step_approval":
            if c.get("appliedRevision") is not None and revision == c["appliedRevision"]:
                continue
            if steps.get(state["toStep"]) in {"Success", "Warning"}:
                completed = True
                c.update(status="succeeded", revision=revision)
                if not verify_runtime(runner, state, "after_run", c):
                    break
                if not review_completed(runner, project, state, c):
                    break
            elif any(s in {"Invalid", "Incomplete", "Failed"} for s in steps.values()):
                c.update(status="failed", revision=revision)
    rank_finished(state, runner if completed else None, project)


class LocalTune:
    provider = STANDALONE

    def __init__(self, writer: LocalMutate):
        self.writer = writer
        self.read = writer.read

    def call(self, args: Arguments) -> object:
        project = self.read.project(args)
        store = Store(project.path)
        action = args["action"]
        if action == "list":
            return store.list_sessions(args.get("workspaceId"))
        if action == "start":
            return self.start(project, store, args)
        with store.locked():
            state = store.load(args["sessionId"])
            if action == "cancel":
                if state["status"] in ACTIVE:
                    state["wallSec"] = elapsed(state)
                    rank_finished(state)
                    state.update(status="cancelled", stopReason="user_cancelled")
                    for candidate in state["rounds"][-1]["candidates"]:
                        if candidate["status"] == "running":
                            candidate.update(status="stopped", failure={"code": "user_cancelled"})
            else:
                if state["status"] in ACTIVE:
                    try:
                        os.kill(state["_workerPid"], 0)
                    except (ProcessLookupError, PermissionError, KeyError):
                        state.update(status="failed", stopReason="worker_interrupted")
                refresh(self.read.project(args), state, self.writer.runner)
            store.save(state)
            return receipt(state)

    def start(self, project: LocalProject, store: Store, args: Arguments) -> Arguments:
        started = time.time()
        workspace = args["workspaceId"]
        source = project.workspace(workspace)
        if not source.is_dir() or store.directory.is_relative_to(source):
            raise ToolError("Expected a workspace directory separate from tuning session storage")
        mode = args.get("plannerMode", "auto")
        if mode == "managed_llm" and not managed_planner():
            raise ToolError("Configure ECC_TUNE_PLANNER_BIN or use managed_llm in ECC Cloud")
        runtime = identify(self.writer.runner)
        snapshot = read_snapshot(source, workspace)
        status = self.read.workspace_status(args)
        flow = step_states(snapshot, status)
        if any(name.removeprefix("lec@") in _RETIRED_STEPS for name in flow):
            raise ToolError(
                "Historical steps are read-only. Start tuning from a 17-step PlaceOpt workspace."
            )
        targets, selected, required = resolve_goals(project.manifest, flow, args)
        objective = args.get("objective", "balanced")
        first, last = selected[0], selected[-1]
        metrics, steps, revision = snapshot_evidence(source, snapshot, status, through=last)
        verify_lec(self.writer.runner, project, workspace, metrics, required)
        check = goal_check(metrics, targets, required)
        satisfied = check["satisfied"] and str(steps[last]).lower() in COMPLETE
        diagnosis = self.read.diagnose(args)
        warnings: list[Arguments] = []
        blocked = blocker(diagnosis, downstream_steps(snapshot, steps, selected), warnings)
        satisfied = satisfied and not blocked
        skip = satisfied and objective == "balanced"
        frozen = []
        if not skip and not blocked:
            catalog = self.read.param_list({**args, "all": True})
            if not isinstance(catalog, list):
                raise ToolError("Invalid ECC parameter catalog")
            if "placement" in selected:
                # ECC's unscoped --all response omits most step-scoped knobs.
                scoped = self.read.param_list({**args, "all": True, "step": "placement"})
                if isinstance(scoped, list):
                    catalog = [*catalog, *scoped]
            params = (snapshot.get("workspaceSpec") or {}).get("parameters") or {}
            frozen = catalog_for_session(
                catalog,
                params,
                fresh_floorplan=str(steps.get("pre_floorplan")).lower() == "unstart",
            )
            # Generation-backed forks need a validated prefix. Respect the
            # requested range and don't skip synthesis for synthesis changes.
            generations = any(
                step.get("active_generation_id")
                for step in snapshot.get("flow", {}).get("steps", [])
            )
            if (
                "from" not in args
                and first == "synthesis"
                and len(selected) > 1
                and str(steps[first]).lower() in COMPLETE
                and not generations
                and not any(row["param"] == STRATEGY for row in frozen)
            ):
                first = selected[1]
                selected = selected[1:]
        budget = {
            k: args.get(k, schema.get("default"))
            for k, schema in BUDGET.items()
            if k in args or "default" in schema
        }
        state: Arguments = dict(
            **ownership(),
            sessionId=uuid.uuid4().hex[:12],
            workspaceId=workspace,
            label=args.get("label"),
            status="awaiting_approval" if mode == "step_approval" else "running",
            plannerMode=mode,
            objective=objective,
            targets=targets,
            budget=budget,
            fromStep=first,
            toStep=last,
            currentRound=0,
            roundsCount=0,
            baselineMetrics=metrics,
            bestMetrics=metrics,
            effectiveParams={},
            goalCheck=check,
            goalCheckSource="baseline",
            bestCandidateWorkspaceId=None,
            bestComparison="baseline",
            baselineGoalSatisfied=satisfied,
            bestGoalSatisfied=False,
            improvedOverBaseline=False,
            rounds=[],
            candidatesEvaluated=0,
            wallSec=0,
            stopReason=None,
            adoptRequiresConfirmation=True,
            runtimeCheck={key: value is not None for key, value in runtime.items()},
            _eccRuntime=runtime,
            _range=active_stages(selected, steps),
            _catalog=frozen,
            _categories=categories(diagnosis),
            _required=required,
            _baselineRevision=revision,
            _inputDigest=None if skip or blocked else input_digest(source, snapshot),
            _started=started,
            _stagnant=0,
            _previousBest=None,
        )
        if warnings:
            state["preflightWarnings"] = warnings
        with store.locked(create=True):
            if store.path(state["sessionId"]).exists():
                raise ToolError("Session ID already exists")
            if skip or blocked:
                if skip:
                    state.update(status="completed", stopReason="baseline_satisfied")
                else:
                    state.update(status="failed", **blocked)
                state["wallSec"] = elapsed(state)
                store.save(state)
                return receipt(state)
            try:
                self.create_round(project, state, store)
                state["wallSec"] = elapsed(state)
                store.save(state)
                if state["status"] in ACTIVE:
                    state["_workerPid"] = self.launch(project, state["sessionId"])
                    store.save(state)
            except (OSError, ValueError) as error:
                interrupted(state, "start_failed", error)
                store.save(state)
                message = f"Tuning start failed. Inspect session {state['sessionId']}"
                raise StructuredToolError(
                    message,
                    {
                        "error": message,
                        "status": "failed",
                        "sessionId": state["sessionId"],
                        "stopReason": state["stopReason"],
                        "lastFailure": state["lastFailure"],
                    },
                ) from None
            return receipt(state)

    def create_round(self, project: LocalProject, state: Arguments, store: Store) -> None:
        changes = proposals(state)
        if not changes:
            state.update(
                status="completed",
                stopReason="space_exhausted" if state["rounds"] else "no_supported_changes",
            )
            return
        number = state["roundsCount"] + 1
        candidates = [
            {
                "workspaceId": f"cand_l2_{state['sessionId']}_r{number}_{i}",
                "status": "planned",
                "params": params,
                "metrics": {},
            }
            for i, params in enumerate(changes, 1)
        ]
        registered: list[Arguments] = []
        state["rounds"].append(
            {"round": number, "candidates": registered, "decision": state.get("decision", {})}
        )
        state.update(currentRound=number, roundsCount=number)
        for candidate in candidates:
            if not verify_runtime(self.writer.runner, state, "before_fork"):
                break
            if elapsed(state) < state["budget"].get("maxWallSec", float("inf")) and not preview(
                self.writer.runner, project, state, candidate
            ):
                break
            if elapsed(state) >= state["budget"].get("maxWallSec", float("inf")):
                state.update(status="completed", stopReason="wall_limit")
                break
            if state.get("_baselineRevision") is not None:
                root = project.workspace(state["workspaceId"])
                if (
                    read_snapshot(root, state["workspaceId"]).get("workspaceRevision")
                    != state["_baselineRevision"]
                ):
                    state.update(status="failed", stopReason="baseline_changed")
                    break
            # Persist the ID before each CLI fork. Do not advertise uncreated
            # siblings when a previous fork failed its configuration checks.
            registered.append(candidate)
            store.save(state)
            created = self.writer.candidate_create(
                {
                    "projectId": str(project.path),
                    "workspaceId": state["workspaceId"],
                    "candidateId": candidate["workspaceId"],
                    "from": state["fromStep"],
                    "sets": assignments(candidate["params"]),
                },
                pin_revision=True,
            )
            applied = created.get("parameters")
            if isinstance(applied, list) and applied and isinstance(applied[0], dict):
                candidate["appliedRevision"] = applied[0].get("workspace_revision")
            candidate["status"] = "pending"
            if not verify_runtime(self.writer.runner, state, "before_run", candidate):
                break
            # Forking can recompute defaults from the host's CPU affinity.
            # Reject unintended changes before spending the EDA run budget.
            refreshed = self.read.project({"projectId": str(project.path)})
            if not verify_candidate(refreshed, state, candidate, before_run=True):
                break
            store.save(state)

    def launch(self, project: LocalProject, session_id: str) -> int:
        command = self.writer.runner.command
        return launch_worker(project.path, session_id, command[0] if command else None)
