"""OpenECOS agent command line."""

import argparse
import sys
from pathlib import Path

from ecos_agent.cli.mcp import run_mcp
from ecos_agent.contracts.exporter import check, export
from ecos_agent.contracts.metadata import __version__
from ecos_agent.sessions.standalone.worker import run_worker

from .probe import probe


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    if argv[:1] == ["_tune-worker"]:
        worker = argparse.ArgumentParser()
        worker.add_argument("--project", required=True, type=Path)
        worker.add_argument("--session-id", required=True)
        worker.add_argument("--ecc-bin")
        options = worker.parse_args(argv[1:])
        return run_worker(options.project.resolve(), options.session_id, options.ecc_bin)
    parser = argparse.ArgumentParser(prog="ecos-agent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp")
    config = commands.add_parser(
        "config", usage="ecos-agent config {claude-code,codex,cursor} [MCP options]"
    )
    config.add_argument("client", choices=["claude-code", "codex", "cursor"])
    for name in ("probe", "doctor"):
        sub = commands.add_parser(name)
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--ecc-bin")
    contract = commands.add_parser("contract").add_subparsers(dest="operation", required=True)
    contract.add_parser("export").add_argument("--output", type=Path)
    contract.add_parser("check")
    if argv[:1] == ["config"]:
        opts = config.parse_args(argv[1:2])
        return run_mcp(["--print-client-config", opts.client, *argv[2:]])
    args = parser.parse_args(argv)
    try:
        if args.command in ("probe", "doctor"):
            probe(args.ecc_bin, args.json)
        elif args.operation == "check":
            print(check())
        else:
            export(args.output)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0
