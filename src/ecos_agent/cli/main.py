"""OpenECOS agent command line."""

import argparse
import sys
from pathlib import Path

from ecos_agent import __version__, run_mcp
from ecos_agent.contracts.exporter import check, export


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    parser = argparse.ArgumentParser(prog="ecos-agent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True)
    commands.add_parser("mcp")
    contract = commands.add_parser("contract").add_subparsers(dest="operation", required=True)
    contract.add_parser("export").add_argument("--output", type=Path)
    contract.add_parser("check")
    args = parser.parse_args(argv)
    try:
        if args.operation == "check":
            print(check())
        else:
            export(args.output)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0
