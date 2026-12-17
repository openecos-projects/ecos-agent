"""Serve MCP stdio or print local discovery and client configuration."""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from ecos_agent.adapters.cloud.client import validate_cloud_url
from ecos_agent.bootstrap import _discover
from ecos_agent.cli.config import _client_config, _http_client_config
from ecos_agent.protocol.server import Server
from ecos_agent.protocol.stdio import serve


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ecc-mcp", description=__doc__)
    parser.add_argument("--mode", choices=("local", "cloud"), default="local")
    parser.add_argument(
        "--transport", choices=("stdio", "http"), default="stdio", help="Client config transport"
    )
    parser.add_argument(
        "--policy",
        choices=("read-only", "candidate", "workspace-write"),
        default="read-only",
    )
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="Local project boundary")
    parser.add_argument("--cloud-url", help="ECC Cloud base URL")
    parser.add_argument(
        "--token-env", default="ECC_API_TOKEN", help="Bearer token environment name"
    )
    parser.add_argument("--max-output-bytes", type=int, default=16384)
    parser.add_argument("--ecc-bin", help="Override the ECC CLI executable")

    output = parser.add_mutually_exclusive_group()
    output.add_argument("--probe-tools", action="store_true", help="Print capabilities and exit")
    output.add_argument("--print-client-config", choices=("claude-code", "codex", "cursor"))
    return parser


def run_mcp(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.transport == "http" and (args.mode != "cloud" or not args.print_client_config):
        parser.error("--transport http requires --mode cloud and --print-client-config")
    try:
        if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", args.token_env):
            raise ValueError("Expected a token environment name")
        if args.max_output_bytes < 1024:
            raise ValueError("--max-output-bytes must be at least 1024")
        if args.mode == "cloud":
            if not args.cloud_url:
                raise ValueError("--cloud-url is required in cloud mode")
            args.cloud_url = validate_cloud_url(args.cloud_url)
        else:
            args.project = args.project.expanduser().resolve()
            if not args.project.is_dir():
                raise ValueError("--project must be an existing directory")

        if args.print_client_config:
            formatter = _http_client_config if args.transport == "http" else _client_config
            print(formatter(args))
            return 0
        summary, registry = _discover(args, probe=args.probe_tools)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if registry is None:
        print(json.dumps(summary, indent=2))
    else:
        try:
            serve(sys.stdin.buffer, sys.stdout.buffer, Server(registry).dispatch)
        except (KeyboardInterrupt, BrokenPipeError):
            return 0
    return 0
