# Developing ecos-agent

Use Python 3.11 syntax and the standard library under src/. Keep development
tools in the uv dev group. Never import an engine implementation in this
repository. Test executable boundaries with self-contained doubles and separate
black-box tests. Keep each Python module under 400 lines.

Read [architecture](docs/architecture.md) and [security policy](docs/security-policy.md)
before changing dispatch, credentials or workspace access. Keep protocol code
independent of adapters. Add explicit bindings in bootstrap.py and validate
capabilities before advertising optional operations. Keep stdout reserved for
JSON-RPC throughout an MCP session.

Edit tool definitions only in contracts/mcp_contract.v1.json. Follow
[the contract workflow](contracts/README.md). Preserve IDs, action policies,
playbook hashes, registration keys and local state paths within v1. Never hand
a live tuning session to a different provider. Keep full AI orchestration in
the host. Run untrusted designs under OS isolation.

Run these checks from the repository root.

```sh
uv sync --locked
uv run ruff format --check src tests scripts
uv run ruff check src tests scripts
uv run basedpyright
uv run ecos-agent contract check
uv run pytest
uv build
python3 scripts/build_zipapp.py
```

Use ECOS_TEST_ECC_BIN and ECOS_TEST_FE_CLI for integration tests. Do not
commit generated distributions, local projects, credentials or tool caches.
