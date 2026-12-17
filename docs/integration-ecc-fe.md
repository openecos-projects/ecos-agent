# Connecting ECC-FE

Set ECOS_FE_CLI to an absolute executable, or point ECOS_FE_COMPILER_ROOT or
CHIPCOMPILER_ECC_FE_ROOT at a trusted installation. The host can also supply
ECOS_FE_PYTHON for a source launcher with its own interpreter. A trusted
ecc-fe on PATH is the fallback.

```sh
ECOS_FE_CLI=/opt/ecc-fe/bin/ecc-fe ecos-agent probe --json
ECOS_FE_CLI=/opt/ecc-fe/bin/ecc-fe ecos-agent mcp --project /path/to/frontend --policy read-only
```

Inspect frontendAvailable and frontendOperations. The latter is a conservative
CLI help probe. An empty list can mean that version discovery failed. Verify
the installation before requesting a run. The frontend profile adds only
ecc_fe_check. No backend installation is needed.

| Action | Use |
| --- | --- |
| check | Inspect readiness, also the default for legacy calls |
| status | Supply workspaceDir or inspect the project, optionally filter by step |
| qor, coverage | Read report qor JSON, including evidence from unsuccessful simulations |
| handoff | Collect a generated filelist from a private temporary directory |
| run | Requires candidate policy and accepts bounded step selectors |

Use project-relative workspaceDir. Readiness does not establish that a
particular project or toolchain is safe. Run untrusted projects in isolation.

## Extending the provider

Implement FrontendProvider and map only reviewed capabilities in
adapters/ecc_frontend/capabilities.py. New groups may use ecc_fe_lint,
ecc_fe_sim, ecc_fe_coverage, ecc_fe_formal, ecc_fe_handoff or ecc_fe_generate
in a future contract. Add separate schemas and policies for each group.
A native MCP provider must verify the contract, map allowed tool names,
validate arguments and pass through gateway policy before forwarding. Keep
unknown remote tools hidden. Test missing binaries, old subcommands, bad JSON,
path escapes and denied calls.
