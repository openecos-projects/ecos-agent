"""Run the public ECC CLI and optional host executables."""

import json
import subprocess
from collections.abc import Sequence
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any

from ecos_agent.adapters.ecc_backend.measurement_errors import (
    MEASUREMENT_LIMIT,
    decode_measurement,
    measurement_error,
    unknown_command,
)
from ecos_agent.adapters.ecc_backend.run_failure import failure_detail
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.runtime.process import run_bounded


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
        measurement: bool = False,
    ) -> Any:
        argv = [*(self.command if command is None else command), *args]
        if command is None and not self.command:
            if measurement:
                raise measurement_error("tool.not_available")
            raise ToolError("ECC CLI unavailable. Install ECC or set --ecc-bin.")
        try:
            completed = run_bounded(
                argv,
                shell=False,
                cwd=self.root,
                timeout=self.timeout if timeout is None else timeout,
                role="frontend" if command else "backend",
                limit=MEASUREMENT_LIMIT if measurement else 16 * 1024 * 1024,
            )
        except (subprocess.TimeoutExpired, TimeoutError):
            if measurement:
                raise measurement_error("resource.wall_timeout") from None
            raise ToolError("ECC command timed out") from None
        except (InterruptedError, CancelledError):
            if measurement:
                raise measurement_error("operation.cancelled") from None
            raise
        except OSError:
            if measurement:
                raise measurement_error("tool.not_available") from None
            raise
        if measurement:
            return decode_measurement(args, completed)
        if completed.returncode not in accepted:
            if args[:1] == ("run",) and plain:
                failure = failure_detail(
                    completed.returncode,
                    completed.stdout[:16384] + "\n" + completed.stderr[:16384],
                    {},
                )
                raise StructuredToolError(
                    "ECC candidate run failed", {"status": "failed", **failure}
                )
            detail = completed.stderr or completed.stdout
            reason = ": unknown command" if unknown_command(detail) else ""
            raise ToolError(f"ECC command exited with status {completed.returncode}{reason}")
        if plain:
            return completed.stdout
        try:
            return json.loads(completed.stdout)
        except ValueError:
            raise ToolError("ECC command returned invalid JSON") from None
