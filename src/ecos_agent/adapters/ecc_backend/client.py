"""Run the public ECC CLI and optional host executables."""

import json
import math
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
from ecos_agent.adapters.ecc_backend.run_failure import failure_detail, public_text, relative_source
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.runtime.json_stream import run_bounded_json_object
from ecos_agent.runtime.process import run_bounded
from ecos_agent.security.redaction import redact

_BULK_KEYS = frozenset({"connectivity", "buses", "groups", "masters", "vias", "grids", "sites"})


def _error_code(row: dict) -> str | None:
    for value in (row.get("error"), row.get("code")):
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return str(value) if value.bit_length() <= 400 else None
        if isinstance(value, float) and math.isfinite(value):
            return str(int(value)) if value.is_integer() else str(value)
    return None


def _error_record(rows: list) -> dict | None:
    for row in rows:
        if isinstance(row, dict) and (row.get("kind") == "error" or _error_code(row)):
            return row
    for row in rows:
        if isinstance(row, dict) and any(
            isinstance(row.get(k), str) and row[k].strip()
            for k in ("reason", "message", "summary", "hint")
        ):
            return row
    for row in rows:
        if isinstance(row, dict) and row.get("log_status") and row["log_status"] != "ok":
            return row
    return None


def _structured_cli_error(returncode: int, stdout: str) -> StructuredToolError | None:
    if len(stdout) > 256 * 1024:
        return None
    try:
        record = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    if isinstance(record, list):
        record = _error_record(record)
    if not isinstance(record, dict):
        return None

    public: dict[str, str] = {}
    for key, limit, value in (
        ("code", 120, _error_code(record) or record.get("status")),
        ("reason", 320, record.get("reason") or record.get("message") or record.get("summary")),
        ("hint", 320, record.get("hint")),
        ("log_status", 64, record.get("log_status")),
        ("step", 64, record.get("step")),
        ("param", 128, record.get("param")),
        ("source", 240, record.get("source")),
    ):
        if not isinstance(value, str) or not value.strip():
            continue
        if key == "source":
            if relative_source(value) and len(value) <= limit and redact(value) == value:
                public[key] = value
        else:
            public[key] = public_text(value)[:limit]

    code, reason = public.get("code"), public.get("reason")
    status, step = public.get("log_status"), public.get("step")
    message = code or reason or status or public.get("hint")
    if not message:
        return None
    if code and reason:
        message = f"{code}: {reason}"
    elif code and step:
        message = f"{code}: step '{step}'"
    elif code and "param" in public:
        message = f"{code}: {public['param']}"
    elif status and step:
        message = f"log {status} for step '{step}'"
    return StructuredToolError(message, {"error": message, "exitCode": returncode, **public})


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
        timeout = self.timeout if timeout is None else timeout
        parsed = None
        raw_usable = True
        try:
            if (
                command
                and not plain
                and not measurement
                and Path(command[0]).name.startswith("chipgeom-probe")
            ):
                code, parsed, stdout, stderr, raw_usable = run_bounded_json_object(
                    argv, cwd=self.root, timeout=timeout, bulk_keys=_BULK_KEYS
                )
                completed = subprocess.CompletedProcess(argv, code, stdout, stderr)
            else:
                completed = run_bounded(
                    argv,
                    shell=False,
                    cwd=self.root,
                    timeout=timeout,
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
            unsupported = unknown_command(completed.stderr)
            if not unsupported and not plain and raw_usable:
                if error := _structured_cli_error(completed.returncode, completed.stdout):
                    raise error
            if not completed.stderr:
                unsupported = unknown_command(completed.stdout)
            reason = ": unknown command" if unsupported else ""
            raise ToolError(f"ECC command exited with status {completed.returncode}{reason}")
        if plain:
            return completed.stdout
        if parsed is not None:
            return parsed
        if not raw_usable:
            raise ToolError("ECC command returned invalid JSON")
        try:
            return json.loads(completed.stdout)
        except (ValueError, RecursionError):
            raise ToolError("ECC command returned invalid JSON") from None
