# Connecting ECC Web

## Client configuration

Prefer the Web service's HTTP MCP endpoint. Supply the deployment base URL,
including any path prefix. Config appends /api/mcp.

```sh
ecos-agent config codex --mode cloud --transport http --cloud-url https://factory.openecos.com/eda
ecos-agent config cursor --mode cloud --transport stdio --cloud-url https://factory.openecos.com/eda --token-env ECC_API_TOKEN
```

Copy tokens separately into a secure environment. Show the actual allowed
policy derived from token scopes in the client UI. Direct HTTP bypasses the
local process, so the service must enforce every minimum and tenant boundary.

For stdio-only clients install the agent alone. Use a scoped token and send
`ecc_list_projects` first. Supply an explicit projectId for project operations.
The REST adapter exposes 31 core tools. Three require a local ECC installation.
Calls to `ecc_area_estimate`, `ecc_timing_estimate` and `ecc_pdk_inspect`
return a local-mode guidance error without making an HTTP request. The HTTP MCP bridge is a
foundation for reviewed JSON exchanges. It is separate from the default
REST path. Do not retry an uncertain write across transports.

## Synchronize a snapshot

1. Verify the release checksum from a trusted channel. Extract the contract
   archive into a fresh staging directory. Check manifest.json, contractDigest,
   every file hash, the nine playbook sizes and all action policies.
2. In the Web repository mirror the snapshot into upstream/ecos-agent. Generate
   contract.ts and playbookContent.ts deterministically from the manifest.
   Commit generated files with the snapshot. The normal Web build can then
   operate offline without Python or an ECC checkout.
3. Implement Web-side sync-ecos-agent.mjs with local directory, release and
   check modes. Generate proposal minima from the same document and keep
   confirmation UX in @ecos/ai-core.
4. Compare tools/list, prompts/list and resources/list with the snapshot.
   Exercise every core operation on independent disposable projects through
   HTTP MCP and the stdio proxy. Compare missing project selection, invalid
   arguments, token denials, revision conflicts and escaped output limits.
   Normalize volatile job IDs and timestamps only. Use contracts/fixtures as
   language-independent expected decisions.

Keep ECOS_AGENT_BIN or ECOS_AGENT_REPO separate from ECC_BIN or ECOS_ECC_REPO
in deployment and seam tests. Test both transports independently. Give the
agent its own installation health check.
