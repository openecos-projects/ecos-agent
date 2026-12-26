import json
import re
import time
from pathlib import Path
from typing import Any

from ecos_agent.core.errors import BoundaryError
from ecos_agent.security.filesystem import directory_fd, read_bytes, replace_at


class PathGuard:
    def __init__(self, allowed_root: Path | str):
        self.allowed_root = Path(allowed_root).absolute()
        if self.allowed_root.is_symlink():
            raise BoundaryError("Symbolic links are not allowed as roots")

    def resolve(self, path: Path | str) -> Path:
        if "\0" in str(path):
            raise BoundaryError("Paths cannot contain NUL bytes")
        try:
            resolved = (self.allowed_root / path).resolve(strict=False)
        except RuntimeError:
            raise BoundaryError(f"Cannot resolve path: {path}") from None
        if not resolved.is_relative_to(self.allowed_root):
            raise BoundaryError(f"Path escapes the allowed root: {path}")
        return resolved

    def resolve_unlinked(self, path: Path | str) -> Path:
        if "\0" in str(path):
            raise BoundaryError("Paths cannot contain NUL bytes")
        candidate = self.allowed_root / path
        if ".." in candidate.parts or not candidate.is_relative_to(self.allowed_root):
            raise BoundaryError(f"Path escapes the allowed root or contains traversal: {path}")
        current = self.allowed_root
        for part in candidate.relative_to(self.allowed_root).parts:
            current /= part
            if current.is_symlink():
                raise BoundaryError(f"Symbolic links are not allowed: {path}")
        return candidate

    @staticmethod
    def workspace_id(name: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) is None:
            raise BoundaryError("Invalid workspace ID")
        return name


def read_object(path: Path) -> dict[str, Any]:
    # External tools may truncate and rewrite a live manifest or snapshot.
    # Reopen through the guard each time, without retrying I/O or schema errors.
    for delay in (0.005, 0.015, 0.03, None):
        try:
            value = json.loads(read_bytes(path))
            break
        except (json.JSONDecodeError, UnicodeDecodeError):
            if delay is None:
                raise
            time.sleep(delay)
    if not isinstance(value, dict):
        raise BoundaryError(f"{path.name} must contain a JSON object")
    return value


def write_atomic(
    guard: PathGuard,
    path: Path,
    content: str,
    *,
    mode: int | None = None,
    expected: str | None = None,
) -> None:
    target = guard.resolve_unlinked(path)
    with directory_fd(target.parent) as fd:
        replace_at(fd, target.name, content, mode=mode, expected=expected)
