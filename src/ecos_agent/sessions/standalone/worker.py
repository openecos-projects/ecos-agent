"""Drive a local session independently of its MCP client and polling policy."""

import os
import subprocess
import time
from pathlib import Path

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.adapters.ecc_backend.run_failure import failure_detail
from ecos_agent.core.models import Arguments, PolicyTier
from ecos_agent.runtime.discovery import resolve_ecc_bin
from ecos_agent.runtime.process import stop_child
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.environment import child_environment
from ecos_agent.sessions.facade import ACTIVE, LocalTune, elapsed, interrupted, refresh
from ecos_agent.sessions.standalone.capture import RunOutput
from ecos_agent.sessions.standalone.comparison import verify_candidate
from ecos_agent.sessions.standalone.evidence import evidence, progress
from ecos_agent.sessions.standalone.project_quality import review_completed
from ecos_agent.sessions.standalone.ranking import DONE, rank_finished
from ecos_agent.sessions.standalone.runtime_identity import verify_runtime
from ecos_agent.sessions.standalone.store import Store


def expired(state: Arguments) -> bool:
    return elapsed(state) >= state["budget"].get("maxWallSec", float("inf"))


def finish_round(engine: LocalTune, project: LocalProject, state: Arguments, store: Store) -> None:
    if not verify_runtime(engine.writer.runner, state, "before_cleanup"):
        return
    rank_finished(state, engine.writer.runner, project)
    best = state["bestCandidateWorkspaceId"]
    budget = state["budget"]
    state["_stagnant"] = state["_stagnant"] + 1 if best == state["_previousBest"] else 0
    state["_previousBest"] = best
    for r in state["rounds"]:
        for c in r["candidates"]:
            name = c["workspaceId"]
            if (
                name == best
                or c.get("removed")
                or c.get("revision") is None
                or c["status"] == "failed"
            ):
                continue
            # Only remove our own completed fork at its observed completion revision.
            if project.entry(name).get("source_workspace_id") == state["workspaceId"]:
                engine.writer.validate_candidate(project, name)
                try:
                    engine.writer.delete_candidate(project, name, c["revision"])
                except (OSError, ValueError):
                    continue
                c["removed"] = True
    if all(c["status"] == "failed" for c in state["rounds"][-1]["candidates"]):
        state.update(status="failed", stopReason="all_candidates_failed")
        return
    if best and state["bestGoalSatisfied"]:
        reason = "goal_satisfied"
    elif state["roundsCount"] >= budget["maxRounds"]:
        reason = "max_rounds"
    elif budget["stagnationLimit"] and state["_stagnant"] >= budget["stagnationLimit"]:
        reason = "stagnation"
    else:
        engine.create_round(project, state, store)
        return
    state.update(status="completed", stopReason=reason)


def drive(engine: LocalTune, store: Store, session_id: str) -> None:
    child = None
    output = None
    try:
        while True:
            with store.locked():
                state = store.load(session_id)
                if not engine.writer.runner.command:
                    raise ValueError("ECC CLI unavailable")
                if state["status"] not in ACTIVE or state.get("_workerPid") != os.getpid():
                    return
                project = engine.read.project({})
                if state["plannerMode"] == "step_approval":
                    refresh(project, state, engine.writer.runner)
                    if state["status"] not in ACTIVE:
                        store.save(state)
                        return
                else:
                    rank_finished(state)
                    state["wallSec"] = elapsed(state)
                if expired(state):
                    if child is not None:
                        for candidate in state["rounds"][-1]["candidates"]:
                            if candidate["status"] == "running":
                                candidate.update(status="stopped", failure={"code": "wall_limit"})
                    state.update(status="completed", stopReason="wall_limit")
                    store.save(state)
                    return
                candidate = next(
                    (c for c in state["rounds"][-1]["candidates"] if c["status"] not in DONE), None
                )
                if candidate is None:
                    finish_round(engine, project, state, store)
                elif state["plannerMode"] != "step_approval":
                    name = candidate["workspaceId"]
                    if child is None:
                        # A pending fork may have changed while a prior trial ran.
                        if not verify_runtime(engine.writer.runner, state, "before_run", candidate):
                            store.save(state)
                            return
                        if not verify_candidate(project, state, candidate, before_run=True):
                            store.save(state)
                            return
                        if expired(state):
                            state.update(
                                status="completed", stopReason="wall_limit", wallSec=elapsed(state)
                            )
                            store.save(state)
                            return
                        command = engine.writer.candidate_run_args(
                            project,
                            {"candidateId": name, "from": state["fromStep"], "to": state["toStep"]},
                        )
                        child = subprocess.Popen(
                            [*engine.writer.runner.command, *command],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            start_new_session=True,
                            env=child_environment(),
                        )
                        output = RunOutput(child)
                        candidate["status"] = "running"
                    code = child.poll()
                    metrics, steps, revision = evidence(project, name, state["toStep"])
                    candidate["progress"] = progress(
                        steps, state["fromStep"], state["toStep"], project.workspace(name)
                    )
                    candidate["metrics"] = metrics
                    if code is not None:
                        succeeded = code == 0 and steps.get(state["toStep"]) in {
                            "Success",
                            "Warning",
                        }
                        candidate.update(
                            status="succeeded" if succeeded else "failed",
                            metrics=metrics,
                            revision=revision,
                        )
                        if not verify_runtime(engine.writer.runner, state, "after_run", candidate):
                            rank_finished(state)
                        elif succeeded:
                            review_completed(engine.writer.runner, project, state, candidate)
                            rank_finished(state, engine.writer.runner, project)
                        else:
                            detail = failure_detail(code, output.text() if output else "", steps)
                            candidate["failure"] = detail
                            state["lastFailure"] = {"workspaceId": name, **detail}
                            if detail["code"] == "workspace_reuse_failed":
                                state.update(status="failed", stopReason=detail["code"])
                                rank_finished(state)
                        child = None
                        output = None
                    elif (
                        state["budget"]["enableStagePruning"]
                        and steps.get("post_floorplan") == "Success"
                        and (area := metrics.get("dieAreaUm2")) is not None
                        and area > state["targets"].get("maxDieAreaUm2", float("inf"))
                    ):
                        stop_child(child)
                        child = None
                        candidate.update(status="pruned", metrics=metrics, revision=revision)
                elif not verify_runtime(
                    engine.writer.runner, state, "before_run", candidate, probe=False
                ):
                    store.save(state)
                    return
                store.save(state)
            time.sleep(1)
    finally:
        if child is not None:
            stop_child(child)


def run_worker(root: Path, session_id: str, binary: str | None) -> int:
    store = Store(root)
    runner = EccSubprocessRunner(resolve_ecc_bin(binary), Path.cwd())
    engine = LocalTune(LocalMutate(LocalRead(root, runner, {}), PolicyTier.CANDIDATE))
    try:
        drive(engine, store, session_id)
    except Exception as error:
        with store.locked():
            state = store.load(session_id)
            if state["status"] in ACTIVE and state.get("_workerPid") == os.getpid():
                interrupted(state, "worker_failed", error)
                store.save(state)
        return 1
    return 0
