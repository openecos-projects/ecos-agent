"""Linux local operations. No POSIX-only imports at cloud startup."""

import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO

from ecos_agent.core.errors import BoundaryError, ToolError


@contextmanager
def directory_fd(path: Path, *, lock: bool = False, create: bool = False) -> Iterator[int]:
    if os.name != "posix":
        raise BoundaryError("Local file operations require POSIX")
    path = path.absolute()
    if ".." in path.parts:
        raise BoundaryError("Path contains traversal")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
            sub = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = sub
        if lock:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _regular(fd: int, name: str) -> BinaryIO:
    raw = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    if not stat.S_ISREG(os.fstat(raw).st_mode):
        os.close(raw)
        raise BoundaryError("Expected a regular file")
    return os.fdopen(raw, "rb")


def open_binary(path: Path) -> BinaryIO:
    with directory_fd(path.parent) as fd:
        return _regular(fd, path.name)


def read_bytes(path: Path, limit: int = 16 * 1024 * 1024) -> bytes:
    with open_binary(path) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise BoundaryError("File exceeds the size limit")
    return data


def stage(*, fd: int, name: str) -> int:
    return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)


def replace_at(
    fd: int, name: str, content: str, *, mode: int | None = None, expected: str | None = None
) -> None:
    temp = ".ecos-" + secrets.token_hex(16)
    raw = stage(fd=fd, name=temp)
    try:
        with os.fdopen(raw, "wb") as stream:
            stream.write(content.encode())
            if mode is not None:
                os.fchmod(raw, mode & 0o777)
            stream.flush()
            os.fsync(raw)
        try:
            with _regular(fd, name) as current:
                checksum = hashlib.sha256()
                if expected:
                    while block := current.read(65536):
                        checksum.update(block)
                actual = checksum.hexdigest()
        except FileNotFoundError:
            actual = hashlib.sha256(b"").hexdigest()
        if expected and actual != expected.lower():
            raise ToolError(f"FILE_CONTENT_CHANGED currentSha256={actual}")
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=fd)
