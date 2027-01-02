"""Build a partial local result for a small MCP frame without losing its identity."""

from collections.abc import Callable, Iterable

from ecos_agent.core.models import Arguments
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.redaction import redact


def fields(row: object, keys: str, *, limit: int = 240) -> Arguments:
    if not isinstance(row, dict):
        return {}
    return {
        k: row[k][:limit] if isinstance(row[k], str) else row[k]
        for k in keys.split()
        if k in row and row[k] is not None
    }


def records(rows: object) -> list[Arguments]:
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


class Brief:
    """Add whole fields or records in priority order. Account for both layers of JSON."""

    def __init__(self, budget: OutputBudgeter):
        self.budget = budget
        self.data: Arguments = {"truncated": True}

    def put(self, key: str, value: object) -> bool:
        if not self.budget.fits_wire_budget(json_text({**self.data, key: value})):
            return False
        self.data[key] = value
        return True

    def update(self, fields: Arguments) -> None:
        for key, value in fields.items():
            self.put(key, value)

    def add(self, key: str, rows: Iterable[Arguments]) -> None:
        for row in rows:
            if row and not self.put(key, [*self.data.get(key, []), row]):
                break

    def metrics(self, key: str, data: object) -> None:
        if not isinstance(data, dict) or not data or self.put(key, data):
            return
        primary = fields(
            data,
            "setupWnsNs holdWnsNs frequencyMhz reg2regFrequencyMhz drcCount lvsCount postRouteLec staCorners expectedCorners missingCorners",
        )
        for k, v in {**primary, **data}.items():
            self.put(key, {**self.data.get(key, {}), k: v})


Handler = Callable[[Arguments], object]
Reducer = Callable[[Brief, object, Arguments], None]


def bounded(handler: Handler, budget: OutputBudgeter, reduce: Reducer) -> Handler:
    """Adapt public responses only. Internal readers and planners see full ECC data."""

    def run(args: Arguments) -> object:
        raw = handler(args)
        # Redact whole strings before excerpting. Leave diagnostic envelopes to
        # the normal P0 identity / circuit breaker / remediation budgeter.
        safe = redact(raw)
        if isinstance(safe, dict) and any(
            k in safe for k in ("ecos_error", "repair_card", "routing")
        ):
            return raw
        serialized = json_text(safe)
        if budget.fits_wire_budget(serialized):
            return raw
        result = Brief(budget)
        reduce(result, safe, args)
        if len(result.data) == 1:
            return raw
        result.put("original_bytes", len(serialized.encode()))
        return result.data

    return run
