"""List, read, and atomically edit guarded project text files."""

import os
import stat
from collections.abc import Iterator
from pathlib import Path

from ecos_agent.adapters.rtl.source_text import (
    MAX_TEXT_BYTES,
    TEXT_SUFFIXES,
    patch_input,
    prepare_patch,
    source_path,
    text_slice,
    validate_text,
)
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.runtime.filesystem import directory_fd, open_binary, replace_at
from ecos_agent.security.path_guard import PathGuard

_SKIP = {
    ".git",
    "work",
    "workspaces",
    ".ecc",
    ".ecc_agent_tuning",
    ".ecc-agent-sim",
    ".web-sim",
    "node_modules",
    "__pycache__",
}
_LIST_SKIP = frozenset({".generations", ".staging", ".quarantine"})


def walk_files(
    guard: PathGuard, directory: Path, *, extra_skip: frozenset[str] = frozenset()
) -> Iterator[Path]:
    skipped = _SKIP | extra_skip
    for root, dirs, names in os.walk(directory):
        folder = guard.resolve_unlinked(root)
        dirs[:] = sorted(name for name in dirs if not (folder / name).is_symlink())
        dirs[:] = [name for name in dirs if name not in skipped]
        for name in sorted(names):
            path = folder / name
            if not path.is_symlink() and path.is_file():
                yield guard.resolve_unlinked(path)


def read_text(path: Path) -> str:
    if not path.is_file():
        raise ToolError("Expected an existing regular text file")
    with open_binary(path) as stream:
        raw = stream.read(MAX_TEXT_BYTES + 1)
    if len(raw) > MAX_TEXT_BYTES:
        raise ToolError("Source file exceeds the text size limit")
    try:
        return validate_text(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise ToolError("Expected a UTF-8 text file") from None


def file_list(guard: PathGuard, args: Arguments) -> Arguments:
    root = guard.allowed_root
    if any(part in _LIST_SKIP for part in root.parts):
        query = args.get("query", "").casefold()
        return {"matches" if query else "files": [], "truncated": False}
    prefix = args.get("prefix", "")
    guard.resolve_unlinked(prefix)
    limit = min(args.get("maxResults", 100), 1000)
    query = args.get("query", "").casefold()
    results: list[str | Arguments] = []
    for path in walk_files(guard, root, extra_skip=_LIST_SKIP):
        relative = path.relative_to(root).as_posix()
        if not relative.startswith(prefix) or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        entries: Iterator[str | Arguments]
        if query:
            try:
                lines = read_text(path).splitlines()
            except (OSError, ToolError):
                continue
            entries = (
                {"path": relative, "line": number, "text": line[:400]}
                for number, line in enumerate(lines, 1)
                if query in line.casefold()
            )
        else:
            entries = iter((relative,))
        for entry in entries:
            if len(results) == limit:
                return {"matches" if query else "files": results, "truncated": True}
            results.append(entry)
    return {"matches" if query else "files": results, "truncated": False}


def file_read(guard: PathGuard, args: Arguments) -> Arguments:
    path = source_path(args["path"])
    return text_slice(path, read_text(guard.resolve_unlinked(path)), args)


def file_patch(guard: PathGuard, args: Arguments) -> Arguments:
    path, full = patch_input(args)
    destination = guard.resolve_unlinked(path)
    if any(part in _LIST_SKIP for part in destination.parts):
        raise ToolError("Cannot patch protected generation storage directory")
    # Atomic replacement changes the inode. Lock its stable parent so concurrent
    # MCP writers cannot both validate the same base before replacing the file.
    with directory_fd(destination.parent, lock=True) as directory:
        destination = guard.resolve_unlinked(path)
        exists = destination.exists()
        current = read_text(destination) if exists or not full else ""
        content, result = prepare_patch(path, args, current)
        if not args.get("dryRun"):
            mode = (
                stat.S_IMODE(
                    os.stat(destination.name, dir_fd=directory, follow_symlinks=False).st_mode
                )
                if exists
                else None
            )
            replace_at(
                directory, destination.name, content, mode=mode, expected=result["baseSha256"]
            )
        return result
