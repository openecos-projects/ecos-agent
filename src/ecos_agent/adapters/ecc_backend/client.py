"""Run the public ECC CLI and optional host executables."""

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.runtime.process import run_bounded
from ecos_agent.security.redaction import redact


class EccSubprocessRunner:
    def __init__(self, command: Sequence[str], root: Path, *, timeout: float = 300):
        self.command = tuple(command)
        # Retain the launcher's cwd for source-tree python -m invocations.
        self.root = root
        self.timeout = timeout

    def run(
        self,
        *args: str,
        command: Sequence[str] | None = None,
        plain: bool = False,
        accepted: tuple[int, ...] = (0,),
        timeout: float | None = None,
        structured_errors: bool = False,
    ) -> Any:
        argv = [*(self.command if command is None else command), *args]
        if command is None and not self.command:
            raise ToolError("ECC CLI unavailable. Install ECC or set --ecc-bin.")
        try:
            completed = run_bounded(
                argv,
                shell=False,
                cwd=self.root,
                timeout=self.timeout if timeout is None else timeout,
                role="frontend" if command else "backend",
                limit=16 * 1024 * 1024,
            )
        except subprocess.TimeoutExpired:
            raise ToolError("ECC command timed out") from None
        if completed.returncode not in accepted:
            if structured_errors:
                for stream in (completed.stderr, completed.stdout):
                    try:
                        payload = json.loads(stream)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(payload, dict) and isinstance(payload.get("ecos_error"), dict):
                        message = payload["ecos_error"].get("message")
                        if not isinstance(message, str):
                            message = "ECC command failed"
                        raise StructuredToolError(message, payload)
            detail = completed.stderr.strip() or completed.stdout.strip()
            raise ToolError(
                f"ECC command exited with status {completed.returncode}: {redact(detail[:2000])}"
            )
        if plain:
            return completed.stdout
        try:
            return json.loads(completed.stdout)
        except ValueError:
            raise ToolError("ECC command returned invalid JSON") from None
