"""Compatibility exports for the guarded file operations."""

from ecos_agent.security.filesystem import directory_fd, open_binary, read_bytes, replace_at, stage

__all__ = ["directory_fd", "open_binary", "read_bytes", "replace_at", "stage"]
