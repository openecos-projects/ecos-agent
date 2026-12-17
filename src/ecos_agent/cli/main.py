"""OpenECOS agent command line."""

import argparse
import sys

from ecos_agent import __version__, run_mcp


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    parser = argparse.ArgumentParser(prog="ecos-agent")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_subparsers(required=True).add_parser("mcp")
    parser.parse_args(argv)
    return 0
