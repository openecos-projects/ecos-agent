"""Errors safe to translate at the gateway."""


class DomainError(ValueError):
    """A rejected domain operation."""


class ToolError(DomainError):
    """A tool failure suitable for returning to the caller."""


class StructuredToolError(ToolError):
    """A domain failure with JSON fields for the gateway's normal error budget."""

    def __init__(self, message: str, payload: dict[str, object]):
        super().__init__(message)
        self.payload = payload


class BoundaryError(ToolError):
    """A resource lies outside the permitted boundary."""


class PolicyDeniedError(ToolError):
    """The authenticated policy is insufficient."""


class ValidationError(DomainError):
    """Arguments do not match a published schema."""
