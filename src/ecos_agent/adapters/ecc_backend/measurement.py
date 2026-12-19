"""Shared ECC measurement command, validation and wire-budget checks."""

import re
import sys

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.core.errors import StructuredToolError, ToolError
from ecos_agent.core.models import Arguments
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.redaction import redact

AREA_METRICS = (
    "mappedStdCellAreaUm2",
    "mappedStdCellCount",
    "gateEquivalentNand2",
    "nand2ReferenceAreaUm2",
)


def nonnegative(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= sys.float_info.max
    )


def run_measurement(runner: EccSubprocessRunner, *argv: str, timeout: int) -> Arguments:
    try:
        data = runner.run(*argv, "--json", timeout=timeout, structured_errors=True)
    except ToolError as exc:
        command = "pdk inspect" if argv[0] == "pdk" else argv[0]
        if not re.search(
            r"no such command|unknown (?:sub)?command|unrecognized (?:sub)?command|invalid choice",
            str(exc),
            re.IGNORECASE,
        ) or not any(word in str(exc) for word in command.split()):
            raise
        code = {
            "area-estimate": "ECC_AREA_ESTIMATE_UNSUPPORTED",
            "pdk inspect": "ECC_PDK_INSPECT_UNSUPPORTED",
            "timing-estimate": "ECC_TIMING_ESTIMATE_UNSUPPORTED",
        }[command]
        message = f"Upgrade ECC or set --ecc-bin to a version supporting 'ecc {command}'."
        payload = exc.payload if isinstance(exc, StructuredToolError) else {}
        raise StructuredToolError(message, {**payload, "code": code, "error": message}) from None
    except RecursionError:
        raise ToolError("ECC command returned excessively nested JSON") from None
    if not isinstance(data, dict):
        raise ToolError("Expected an ECC JSON object")
    return data


def fits(value: Arguments, budget: OutputBudgeter) -> bool:
    # Account for redaction expansion and the escaped JSON-RPC envelope, including the live ID.
    try:
        return budget.fits_wire_budget(json_text(redact(value)))
    except (ValueError, RecursionError):
        raise ToolError("Invalid ECC JSON result") from None


def synthesis_options(args: Arguments) -> list[str]:
    if args.get("noClock") and "clockPort" in args:
        raise ToolError("clockPort conflicts with noClock=true")
    if "frequencyMhz" in args and not 0 < args["frequencyMhz"] <= sys.float_info.max:
        raise ToolError("frequencyMhz must be positive and finite")
    options = []
    for key, flag in (
        ("topModule", "--top"),
        ("clockPort", "--clock"),
        ("frequencyMhz", "--frequency-mhz"),
    ):
        if key in args:
            if key != "frequencyMhz" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", args[key]):
                raise ToolError(f"Invalid {key} identifier")
            options.extend((flag, str(args[key])))
    if args.get("noClock"):
        options.append("--no-clock")
    return options
