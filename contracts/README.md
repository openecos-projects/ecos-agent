# Contract v1

Edit only mcp_contract.v1.json. Copy it verbatim into src/ecos_agent/contracts/
and run `uv run ecos-agent contract check` from the repository root. The printed
SHA256 identifies the exact bytes exported by `ecos-agent contract export`.
Keep JSON arrays in publication order. Update playbook bytes, size and hash together.

The core profile is always listed. Merge optional profiles only when their provider
is available. Apply actionPolicies[action] when present, otherwise minimumPolicy.
Validate arguments before policy checks. The schema describes the supported
subset. The fixture files exercise invalid arguments, access checks and escaped
result limits with a default 36-byte request ID.

Add optional fields, tools or profiles in a minor release. Removing a name,
making a field required or changing incompatible semantics requires a major
release. Release the agent and MCP protocol independently.
