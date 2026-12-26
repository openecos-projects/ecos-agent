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


def _help(binary: str, *command: str) -> str:
    try:
        output = run_bounded([binary, *command, "--help"], timeout=3, role="frontend", limit=32768)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return output.stdout if not output.returncode else ""


def operations(binary: str | None) -> list[str]:
    """Report CLI subcommands without executing a project operation."""
    if not binary:
        return []
    help_text = _help(binary)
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
        if re.search(rf"(?m)^[\s│]*{name}\s", help_text):
            supported.append(name)
    if "report" in supported:
        report = _help(binary, "report")
        for name in ("qor", "failure"):
            if re.search(rf"(?m)^[\s│]*{name}\s", report):
                supported.append("report." + name)
    for name, option in (("check", "step"), ("run", "only")):
        if name in supported:
            details = _help(binary, name)
            if re.search(rf"--{option}\b", details):
                supported.append(f"{name}.{option}")
                if "review." in details:
                    supported.append(f"{name}.{option}.review")
    return supported
