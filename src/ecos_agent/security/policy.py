"""Policy tiers, local path containment, and JSON output bounds."""

from pathlib import Path
from typing import Any

from ecos_agent.core.errors import PolicyDeniedError
from ecos_agent.core.models import PolicyTier
from ecos_agent.core.models import parse_policy as parse_policy
from ecos_agent.security.path_guard import PathGuard, read_object


def is_candidate_record(name: str, record: dict[str, Any]) -> bool:
    if record.get("status") == "baseline" or record.get("baseline") is True:
        return False
    tags = record.get("tags")
    return (
        name.startswith(("cand_", "ecc_cand_"))
        or (isinstance(tags, list) and "ai_candidate" in tags)
        or bool(record.get("source_workspace_id"))
    )


def is_candidate_workspace(name: str, project_root: Path | str | None = None) -> bool:
    PathGuard.workspace_id(name)
    if project_root is not None:
        manifest = PathGuard(project_root).resolve_unlinked("project.json")
        if manifest.is_file():
            project = read_object(manifest)
            if (project.get("qor_baseline") or {}).get("workspace_id") == name:
                return False
            for record in project.get("workspaces", []):
                if record.get("workspace_id") == name:
                    return is_candidate_record(name, record)
    return is_candidate_record(name, {})


def effective_policy(requested: str, host: str, token: str = "workspace-write") -> PolicyTier:
    """An unknown ceiling fails closed. The remote API still authenticates each call."""
    return min(parse_policy(requested), parse_policy(host), parse_policy(token))


def authorize(tool: str, required: PolicyTier, policy: PolicyTier) -> None:
    if policy < required:
        name = required.name.lower().replace("_", "-")
        raise PolicyDeniedError(f"{tool} requires the {name} policy")
