"""The core knows no concrete provider or transport."""

from collections.abc import Sequence
from typing import Any, Protocol

from .models import Arguments


class ProcessRunner(Protocol):
    def run(
        self,
        *args: str,
        command: Sequence[str] | None = None,
        plain: bool = False,
        accepted: tuple[int, ...] = (0,),
        timeout: float | None = None,
    ) -> Any: ...


class BackendPort(Protocol):
    def workspace_status(self, args: Arguments) -> object: ...
    def project_info(self, args: Arguments) -> object: ...


class FrontendProvider(Protocol):
    def check(self, args: Arguments) -> object: ...


class SessionProvider(Protocol):
    provider: str

    def call(self, args: Arguments) -> object: ...
