"""Only approved, probed frontend groups may contribute handlers."""

import re
import subprocess
from collections.abc import Callable

from ecos_agent.contracts.catalog import FE_CHECK
from ecos_agent.core.models import Arguments
from ecos_agent.core.ports import FrontendProvider
from ecos_agent.runtime.process import run_bounded


def bindings(provider: FrontendProvider | None) -> dict[str, Callable[[Arguments], object]]:
    # Native MCP providers implement the same reviewed operations. Never merge remote lists.
    return {FE_CHECK.name: provider.check} if provider else {}


def operations(binary: str | None) -> list[str]:
    """Report CLI subcommands without executing a project operation."""
    if not binary:
        return []
    try:
        output = run_bounded([binary, "--help"], timeout=3, role="frontend", limit=32768)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if output.returncode:
        return []
    supported = []
    for name in (
        "check",
        "status",
        "run",
        "report",
        "lint",
        "sim",
        "coverage",
        "formal",
        "handoff",
    ):
        if re.search(rf"(?m)^[\s│]*{name}\s", output.stdout):
            supported.append(name)
    if "report" in supported:
        try:
            report = run_bounded(
                [binary, "report", "--help"], timeout=3, role="frontend", limit=32768
            )
        except (OSError, subprocess.TimeoutExpired):
            return supported
        if not report.returncode and re.search(r"\bqor\b", report.stdout):
            supported.append("report.qor")
    return supported
