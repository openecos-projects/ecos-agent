"""Adapt the optional ECC-FE CLI to the local MCP tool contract."""

from pathlib import Path

from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import read_bytes
from ecos_agent.security.path_guard import PathGuard

from .reports import _report_record


def _handoff(result: object, directory: Path) -> Arguments:
    row = _report_record(result, "handoff")
    source = row.get("clock_port_source")
    if source == "parameter":
        source = "declared"
    elif source == "detected":
        source = "inferred"
    filelist = row.get("filelist")
    if isinstance(filelist, str) and Path(filelist).is_relative_to(directory):
        # Return the generated list itself because the temporary file is removed.
        filelist = read_bytes(PathGuard(directory).resolve_unlinked(filelist)).decode()
    return {
        "top": row.get("top"),
        "clock_port": row.get("clock_port"),
        "clock_port_source": source,
        "filelist": filelist,
        "constraints": row.get("constraints", {"sdc": row.get("sdc")}),
    }
