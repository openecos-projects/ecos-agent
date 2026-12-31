"""Remove credentials from diagnostics and structured tool output before budgeting."""

import os
import re
from typing import Any

_CREDENTIAL = (
    r"(?:api[_-]?key|(?:private|secret|access)[_-]?key|(?:access|refresh|session|auth|id|api)"
    r"[_-]?token|client[_-]?secret|token|password|passwd|secret|authorization)"
)
_SECRET = re.compile(r"(?i)(?:^|[_-])" + _CREDENTIAL + "$")
_VALUE = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\[redacted\]|[^\s"',;}\]]+)"""
_AUTHORIZATION = re.compile(
    r"""(?i)((?<![\w-])[\w-]*authorization["']?[ \t]*[:=][ \t]*)"""
    # Digest credentials can contain several comma-separated, quoted parameters.
    r"(?:(?:basic|bearer|token)[ \t]+" + _VALUE + r"|digest[ \t]+[^\r\n]+)"
)
_BEARER = re.compile(r"""(?i)(\bbearer\s+)(?:\[redacted\]|[^\s"',;}\]]+)""")
_ASSIGNMENT = re.compile(
    r"""(?i)((?<![\w-])[\w-]*""" + _CREDENTIAL + r"""["']?\s*[:=]\s*)""" + _VALUE
)
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:sk-|gh[pousr]_|github_pat_|glpat-|xox[baprs]-)[\w.-]+"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{35}|eyJ[\w-]+\.[\w-]+\.[\w-]+)"
)


def _secret_key(key: str) -> bool:
    return bool(_SECRET.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)))


def redact(value: Any) -> Any:
    secrets = [v for k, v in os.environ.items() if _secret_key(k) and len(v) >= 6]

    def clean(item: Any) -> Any:
        if isinstance(item, str):
            for secret in secrets:
                item = item.replace(secret, "[redacted]")
            item = _AUTHORIZATION.sub(r"\1[redacted]", item)
            item = _BEARER.sub(r"\1[redacted]", item)
            item = _ASSIGNMENT.sub(r"\1[redacted]", item)
            return _TOKEN.sub("[redacted]", item)
        if isinstance(item, dict):
            return {
                clean(k): "[redacted]" if _secret_key(str(k)) else clean(v) for k, v in item.items()
            }
        if isinstance(item, (list, tuple)):
            return [clean(v) for v in item]
        return item

    return clean(value)
