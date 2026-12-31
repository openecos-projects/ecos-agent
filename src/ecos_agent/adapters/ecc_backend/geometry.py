"""Locate a saved geometry manifest and call the optional native probe."""

import json
from io import TextIOWrapper
from itertools import chain
from pathlib import Path

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.rtl.files import walk_files
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import open_binary
from ecos_agent.runtime.json_stream import object_keys
from ecos_agent.runtime.project import LocalProject
from ecos_agent.security.path_guard import PathGuard

_EXPLICIT_MANIFESTS = {"geometry.manifest", "geometry-manifest.json"}
_GEOMETRY = {"shapes", "shape_count", "owners", "layers", "view", "sidmap"}
_INCOMPATIBLE = {"timing_models", "corners", "libs"}


def _candidate(path: Path, directory: Path) -> bool:
    if path.name != "manifest.json" and path.name not in _EXPLICIT_MANIFESTS:
        return False
    parents = path.relative_to(directory).parts[:-1]
    if ".staging" in parents:
        return False
    if path.name in _EXPLICIT_MANIFESTS:
        return True
    if "timing_models" in parents:
        return False
    try:
        with TextIOWrapper(open_binary(path), encoding="utf-8") as stream:
            prefix = stream.read(4097)
            if prefix.lstrip().startswith("{"):
                if len(prefix) <= 4096:
                    keys = json.loads(prefix).keys()
                else:
                    # Check for incompatible keys even after a large shapes array.
                    keys = object_keys(chain([prefix], iter(lambda: stream.read(65536), "")))
                geometry = False
                for key in keys:
                    if key in _INCOMPATIBLE:
                        return False
                    geometry |= key in _GEOMETRY
                return geometry
        keys = {part.partition("=")[0] for part in prefix.split() if "=" in part}
        return "schema_version" in keys and bool({"shapes", "meta", "shape_count", "owners"} & keys)
    except (OSError, ValueError, RecursionError):
        return False


def geometry_probe(
    project: LocalProject,
    runner: EccSubprocessRunner,
    executable: str,
    args: Arguments,
) -> object:
    guard = PathGuard(project.path)
    if "manifestPath" in args:
        manifest = guard.resolve_unlinked(args["manifestPath"])
    elif workspace_id := args.get("workspaceId"):
        entry = project.entry(workspace_id)
        directory = guard.resolve_unlinked(entry["workspace_path"])
        if directory == project.path:
            raise ToolError("Workspace resolves to a protected project path")
        manifest = max(
            (path for path in walk_files(guard, directory) if _candidate(path, directory)),
            key=lambda path: (path.name in _EXPLICIT_MANIFESTS, path.stat().st_mtime_ns, path),
            default=None,
        )
    else:
        raise ToolError("Provide manifestPath or workspaceId")
    if manifest is None or not manifest.is_file():
        raise ToolError("Geometry manifest not found")
    return runner.run(*_argv(manifest, args), command=(executable,))


def _argv(manifest: Path, args: Arguments) -> list[str]:
    argv = ["--manifest", str(manifest), "--json"]
    for key, flag in (
        ("name", "--name"),
        ("netName", "--net-name"),
        ("instanceName", "--instance-name"),
        ("pinName", "--pin-name"),
        ("layer", "--layer"),
    ):
        if key in args:
            value = str(args[key])
            if value.startswith("-"):
                argv.append(f"{flag}={value}")
            else:
                argv.extend((flag, value))
    for key, size in (("bbox", 4), ("point", 2)):
        if key in args:
            coordinates = args[key]
            if len(coordinates) != size or any(int(value) != value for value in coordinates):
                raise ToolError(f"{key} must contain {size} integer coordinates")
            argv.extend((f"--{key}", *(str(int(value)) for value in coordinates)))
    if "radius" in args:
        argv.extend(("--radius", str(args["radius"])))
    if args.get("nearest"):
        argv.append("--nearest")
    return argv
