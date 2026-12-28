"""Publish complete files in trusted directories (exports and private staging)."""

import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_bytes_atomic(path: Path, content: bytes) -> None:
    """For workspace edits use the descriptor-relative guards in security instead."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        mode = None
    else:
        if not stat.S_ISREG(mode):
            raise ValueError("Expected a regular output file")

    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with stream:
            stream.write(content)
        if mode is not None:
            os.chmod(stream.name, mode & 0o777)
        os.replace(stream.name, path)
    except BaseException:
        Path(stream.name).unlink(missing_ok=True)
        raise
