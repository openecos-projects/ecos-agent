"""Atomically replace session receipts under a stable, project-local directory lock."""

import math
import os
import re
from contextlib import contextmanager
from pathlib import Path

from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import directory_fd
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.path_guard import PathGuard, read_object, write_atomic
from ecos_agent.sessions.provider import STANDALONE, require_owner


class Store:
    def __init__(self, project: Path):
        self.guard = PathGuard(project)
        self.directory = self.guard.resolve_unlinked(".ecc_agent_tuning")

    def path(self, session_id: str) -> Path:
        if not re.fullmatch("[0-9a-f]{12}", session_id):
            raise ToolError("Invalid tuning session ID")
        return self.guard.resolve_unlinked(self.directory / (session_id + ".json"))

    @contextmanager
    def locked(self, *, create: bool = False):
        with directory_fd(
            self.guard.resolve_unlinked(self.directory), lock=True, create=create
        ) as fd:
            if create:
                os.fchmod(fd, 0o700)
            yield

    def load(self, session_id: str) -> Arguments:
        state = read_object(self.path(session_id))
        require_owner(state, STANDALONE)
        if state.get("sessionId") != session_id:
            raise ToolError("Tuning receipt belongs to another session")
        for number, row in enumerate(state["rounds"], 1):
            for index, candidate in enumerate(row["candidates"], 1):
                if candidate["workspaceId"] != f"cand_l2_{session_id}_r{number}_{index}":
                    raise ToolError("Unexpected workspace in tuning receipt")
        return state

    def save(self, state: Arguments) -> None:
        path = self.path(state["sessionId"])
        if path.exists():
            stored = self.load(state["sessionId"])
            if any(
                stored[key] != state.get(key)
                for key in ("provider", "providerVersion", "contractVersion", "idempotencyKey")
            ):
                raise ToolError("Cannot change session owner or identity")
        require_owner(state, STANDALONE)
        write_atomic(self.guard, self.path(state["sessionId"]), json_text(state), mode=0o600)

    def list_sessions(self, workspace: str | None) -> Arguments:
        summaries = []
        for path in sorted(self.directory.glob("*.json")):
            # Preserve fail-closed symlink enforcement on session receipt paths.
            self.guard.resolve_unlinked(path)
            try:
                state = self.load(path.stem)
                started = state.get("_started")
                if (
                    not isinstance(started, (int, float))
                    or isinstance(started, bool)
                    or not math.isfinite(started)
                ):
                    continue
                if workspace is None or state["workspaceId"] == workspace:
                    item = {
                        key: state[key]
                        for key in ("sessionId", "workspaceId", "label", "status", "stopReason")
                    }
                    summaries.append((float(started), item))
            except (OSError, ToolError, KeyError, TypeError, ValueError):
                continue
        result: Arguments = {
            "sessions": [],
            "total": len(summaries),
            "adoptRequiresConfirmation": True,
        }
        for _, item in sorted(summaries, key=lambda row: row[0], reverse=True):
            result["sessions"].append(item)
            if not OutputBudgeter().fits_wire_budget(json_text(result)):
                result["sessions"].pop()
                break
        return result
