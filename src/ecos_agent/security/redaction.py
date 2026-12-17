"""Remove credentials from diagnostics and structured tool output before budgeting."""

import os
import re
from typing import Any

_SECRET = re.compile(r"(?i)(?:^|_)(?:api_key|token|password|secret|access_key)$")
_MASK = re.compile(
    r"""(?i)(\bbearer\s+|\b[\w-]*(?:api[_-]?key|token|password|secret)["']?\s*[:=]\s*["']?)[^\s"',}]+"""
)


def redact(value: Any) -> Any:
    secrets = [v for k, v in os.environ.items() if _SECRET.search(k) and len(v) >= 6]

    def clean(item: Any) -> Any:
        if isinstance(item, str):
            for secret in secrets:
                item = item.replace(secret, "[redacted]")
            return _MASK.sub(r"\1[redacted]", item)
        if isinstance(item, dict):
            return {
                clean(k): "[redacted]" if _SECRET.search(str(k)) else clean(v)
                for k, v in item.items()
            }
        if isinstance(item, list):
            return [clean(v) for v in item]
        return item

    return clean(value)
