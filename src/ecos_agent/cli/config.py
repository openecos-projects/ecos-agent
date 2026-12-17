"""Generate public client registration snippets without credentials."""

import argparse
import json

from ecos_agent.runtime.discovery import resolve_ecc_bin
from ecos_agent.runtime.launch import agent_command


def _http_client_config(args: argparse.Namespace) -> str:
    url = f"{args.cloud_url}/api/mcp"
    if args.print_client_config == "codex":
        return "\n".join(
            [
                "[mcp_servers.ecos_ecc]",
                f"url = {json.dumps(url, ensure_ascii=False)}",
                f"bearer_token_env_var = {json.dumps(args.token_env, ensure_ascii=False)}",
            ]
        )
    config = {
        "type": "http",
        "url": url,
        "headers": {"Authorization": f"Bearer ${{{args.token_env}}}"},
    }
    return json.dumps({"mcpServers": {"ecos-ecc": config}}, indent=2)


def _client_config(args: argparse.Namespace) -> str:
    command, *argv = agent_command()
    argv.append("mcp")
    argv += [
        "--mode",
        args.mode,
        "--policy",
        args.policy,
        "--max-output-bytes",
        str(args.max_output_bytes),
    ]
    if args.mode == "local":
        argv += ["--project", str(args.project)]
        if args.ecc_bin:
            argv += ["--ecc-bin", resolve_ecc_bin(args.ecc_bin)[0]]
    else:
        argv += ["--cloud-url", args.cloud_url, "--token-env", args.token_env]
    config = {"command": command, "args": argv}
    if args.print_client_config == "codex":
        lines = [
            "[mcp_servers.ecos_ecc]",
            f"command = {json.dumps(command, ensure_ascii=False)}",
            f"args = {json.dumps(argv, ensure_ascii=False)}",
        ]
        if args.mode == "cloud":
            lines.append(f"env_vars = {json.dumps([args.token_env])}")
        return "\n".join(lines)
    return json.dumps({"mcpServers": {"ecos-ecc": {"type": "stdio", **config}}}, indent=2)
