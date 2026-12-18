# Connecting ECOS Studio

## Select a launch in Electron Main

Use a sibling ecos-agent submodule as a build input. Ship the verified zipapp
and manifest in resources/binaries/ecos-agent. Main can select an installation
with the following priority.

1. Respect ECOS_AGENT_BIN. Report an invalid explicit override.
2. Check the persistent managed tool:ecos-agent installation.
3. Check the bundled zipapp with a verified Python 3.11 or newer.
4. Search trusted PATH for ecos-agent and then ecc-mcp.
5. Offer the managed onedir package for Linux x86_64 (glibc >= 2.34) on old
   or offline hosts. Show a diagnostic if it cannot run.

In development prefer the explicit developer installation or pinned submodule
before PATH. Never scan the open project for executables. Nix consumers can
use the flake's packages for the host system, add ecos-agent to PATH and set
ECOS_AGENT_BIN to the installed wrapper.

```ts
interface AgentLaunch {
  command: string
  prefixArgs: string[]
  source: 'override' | 'managed' | 'zipapp' | 'path' | 'dev' | 'legacy-alias'
  version: string
  contractMajor: number
  contractDigest: string
}
```

Use prefixArgs of `["mcp"]`, `["-I", "/persistent/ecos-agent.pyz", "mcp"]`
or `[]` for ecc-mcp. Spawn with an argument array. Before launch, run the
main command with `probe --json` in place of mcp and verify schemaVersion 1,
contractMajor 1, digest and size. For the alias use `--probe-tools` and
negotiate initialize. Its verbose output has a different size budget.

## Permissions and lifecycle

Keep the internal key `ecc`, permission patterns such as `mcp__ecc__*` and
`mcp_servers.ecc.disabled_tools` intact. Keep adoption subject to human
confirmation. Main supplies --project, --policy, --ecc-bin and managed
ECOS_FE_CLI, ECOS_FE_COMPILER_ROOT, ECOS_SLANG, CHIPCOMPILER_OSS_CAD_DIR
and CHIPCOMPILER_ECC_FE_ROOT. Renderer input must never choose a program.

Keep IPC channel ecc-mcp:get-status and desktopApi.eccMcp.getStatus().
Extend status with agentVersion, contractMajor, contractDigest, launch,
localAvailable, cloudProxyAvailable, backendAvailable, frontendAvailable and
missingCapabilities. Compute localAvailable from successful startup and the
requested capability. Missing ECC alone need not disable RTL inspection.

Copy a bundled zipapp into a verified persistent user-data directory before
writing external client configuration or starting detached work. Never store
a /tmp/.mount_ECOS path. Test closing the app and restarting the client.
Handle long operations using submission and polling where available. Keep
ecos-ai-runner as the sole owner of desktop-approved tuning. Do not inspect
Python source paths to decide whether a session exists.
