"""Errors safe to translate at the gateway."""


class DomainError(ValueError):
    """A rejected domain operation."""


class ToolError(DomainError):
    """A tool failure suitable for returning to the caller."""


class BoundaryError(ToolError):
    """A resource lies outside the permitted boundary."""


class PolicyDeniedError(ToolError):
    """The authenticated policy is insufficient."""


class ValidationError(DomainError):
    """Arguments do not match a published schema."""
