# ecos-agent

[简体中文](README.cn.md) · [Local tuning](docs/local-tuning.md) · [Tool reference](docs/mcp-tools.md) · [Security](SECURITY.md) · [Migration](docs/migration-from-ecc.md)

Connect an MCP client to an OpenECOS project or ECC Cloud. Inspect RTL, diagnose
a failing step, fork a candidate workspace, and compare the result before
approving a change. The gateway uses Python 3.11+ and its standard library.
Install the EDA executables for the operations you need. Linux is the primary
local execution platform.

## Get started

From a checkout, run the following to inspect your environment and generate a
read-only client configuration for a trusted project.

```bash
uv sync --locked
uv run ecos-agent doctor
uv run ecos-agent probe --json
uv run ecos-agent config claude-code --mode local --project /path/to/project
```

For a released version, choose one installation method. The first two examples
require a published PyPI package. A local wheel also works with pip.

```bash
uvx ecos-agent@0.1.0 --version
python3 -m pip install ecos-agent==0.1.0
python3 -I /opt/ecos/ecos-agent.pyz --version
nix run github:openecos-projects/ecos-agent -- --version
```

For an offline host, verify the release checksums and copy the zipapp to a
persistent path. On Linux x86_64 (glibc >= 2.34) without a suitable Python,
unpack the entire onedir archive and run `ecos-agent/ecos-agent`. Keep its `_internal` directory.

## Start a server

```bash
ecos-agent mcp --mode local --project /path/to/project --policy read-only
ecos-agent mcp --mode local --project /path/to/project --ecc-bin /opt/ecc/bin/ecc --policy candidate
ecos-agent mcp --mode cloud --cloud-url https://factory.openecos.com/eda --token-env ECC_API_TOKEN
```

The server waits for JSON-RPC on stdin. Send `initialize`, then `tools/list`.
For a quick check in a shell, pipe a request into the process.

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}' | ecos-agent mcp
```

The protocol name is `ecc-mcp`. The `ecc-mcp` executable accepts the same flags
as `ecos-agent mcp`. The module form is `python3 -m ecos_agent mcp`. To see the
full catalog without opening a session use `ecos-agent mcp --probe-tools`.

Start with `ecc_capabilities`, then `ecc_project_info`. Use exact workspace IDs
from the response. Each tool returns JSON in the first text content item.
A truncated result includes a preview. Request a smaller range before using
the data for an edit. No ECC installation is needed to read sources, inspect a
VCD, use installed standalone linters or talk to the cloud.

## Integration

**Studio** can run `ecos-agent probe --json` and check `schemaVersion`,
`contractMajor` and `contractDigest`. Set `ECOS_ECC_BIN` and `ECOS_FE_CLI` in the
host process. Register the server as `ecc` inside Studio to preserve its tool
permissions. See [Studio launch and IPC](docs/integration-ecos-studio.md).

**Web and external clients** can use the service's HTTP MCP endpoint directly.
Place the token in the client's secret store or environment. The commands below
print configuration snippets with environment references. Supply a persistent
agent installation for stdio clients.

```bash
ecos-agent config codex --mode cloud --transport http --cloud-url https://factory.openecos.com/eda
ecos-agent config cursor --mode cloud --transport stdio --cloud-url https://factory.openecos.com/eda
ecos-agent config claude-code --mode local --project /path/to/project --policy read-only
```

Public registration keys are `ecos-ecc` and `ecos_ecc` for Codex. Read the
[Web guide](docs/integration-ecc-web.md) and [frontend guide](docs/integration-ecc-fe.md).

## Architecture

```mermaid
flowchart LR
  Client[Studio or IDE] --> CLI[CLI and bootstrap]
  CLI --> MCP[JSON-RPC registry]
  Contract[Contract v1.2.0] --> MCP
  Contract --> Books[Playbooks and prompts]
  Books --> MCP
  MCP --> Guard[Validation and policy]
  Guard --> Local[Local adapters]
  Guard --> Cloud[Cloud REST]
  Guard --> Sessions[Bounded sessions]
  Sessions --> Local
  Local --> Runtime[Guarded files and subprocesses]
  Runtime --> Engines[ECC / ECC-FE / RTL tools]
  Cloud --> Web[ECC Web]
  Client -->|HTTP MCP| Web
```

[Contract v1.2.0](contracts/README.md) publishes 31 core tools, two optional tools
and nine playbooks. `read-only` is the default. `candidate` permits isolated
experiments. `workspace-write` includes baseline changes and source edits.
External compilers and simulators execute project inputs. Isolate untrusted
designs in a dedicated OS sandbox. See [policy](docs/security-policy.md) and
[architecture](docs/architecture.md).

## Local automatic tuning

Use `ecc_project_info` to find the baseline workspace ID. Under the `candidate`
policy, start `ecc_tune_session` with measurable targets and a trial budget.
The default `balanced` objective skips trials if the baseline already passes.
Check `stopReason` and `bestGoalSatisfied` before reviewing a candidate.
The [standalone tuning guide](docs/local-tuning.md) covers the ICS55 v2
utilization policy, session recovery and adoption previews.

## Development and release

```bash
uv run ruff format --check src tests scripts
uv run ruff check src tests scripts
uv run basedpyright
uv run pytest
uv run ecos-agent contract check
uv run ecos-agent contract export --output /path/to/snapshot.json
uv build
python3 scripts/build_zipapp.py
uv run pyinstaller packaging/ecos-agent.spec
tar -C dist -czf dist/ecos-agent-linux-x86_64.tar.gz ecos-agent
python3 scripts/build_release.py
(cd dist && sha256sum --check SHA256SUMS)
```

For live tests set `ECOS_TEST_ECC_BIN` and `ECOS_TEST_FE_CLI` to trusted CLI
paths. Install slang, Verilator and Icarus for the optional RTL tests. See
[compatibility](docs/compatibility.md) for the matrix and
[provenance](docs/provenance.md) for upstream history. Licensed under
[Apache-2.0](LICENSE).
