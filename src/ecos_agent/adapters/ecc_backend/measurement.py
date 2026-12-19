"""Shared ECC measurement command, validation and wire-budget checks."""

import re
import sys

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.measurement_errors import invalid_document, invalid_input
from ecos_agent.core.models import Arguments
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.redaction import redact


def nonnegative(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= sys.float_info.max
    )


def run_measurement(runner: EccSubprocessRunner, *argv: str, timeout: int) -> Arguments:
    return runner.run(*argv, "--json", timeout=timeout, measurement=True)


def fits(value: Arguments, budget: OutputBudgeter) -> bool:
    # Account for redaction expansion and the escaped JSON-RPC envelope, including the live ID.
    try:
        return budget.fits_wire_budget(json_text(redact(value)))
    except (ValueError, RecursionError):
        raise invalid_document("Invalid ECC JSON result") from None


def synthesis_options(args: Arguments) -> list[str]:
    if args.get("noClock") and "clockPort" in args:
        raise invalid_input("clockPort conflicts with noClock=true")
    if "frequencyMhz" in args and not 0 < args["frequencyMhz"] <= sys.float_info.max:
        raise invalid_input("frequencyMhz must be positive and finite")
    options = []
    for key, flag in (
        ("topModule", "--top"),
        ("clockPort", "--clock"),
        ("frequencyMhz", "--frequency-mhz"),
    ):
        if key in args:
            if key != "frequencyMhz" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", args[key]):
                raise invalid_input(f"Invalid {key} identifier")
            options.extend((flag, str(args[key])))
    if args.get("noClock"):
        options.append("--no-clock")
    return options
