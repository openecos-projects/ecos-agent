# Security

Report suspected vulnerabilities privately through the repository's GitHub
Security Advisories channel when available. Otherwise request a private channel
from a maintainer before sharing details. Include the agent and contract
versions, platform, policy, minimal reproduction with synthetic inputs, expected
boundary and observed effect. Remove project data, credentials and PDK material
from attachments. Avoid public disclosures before a fix is coordinated.

## Trust model

MCP clients can request operations within the authority of the process. Run
with the smallest project root and policy that meets the task. Protect write
tools with the host's explicit approval controls. Only administrators should
configure executable paths, environment overrides, token names and service
URLs. Treat tool text, reports and prompts as data. Never grant permissions on
the strength of instructions found in project files.

Python path checks, descriptor-relative I/O, conditional replacement and log
redaction reduce exposure. They cannot confine external ECC, ECC-FE, Tcl,
iverilog, vvp or lint engines. Even read-only analysis can process hostile input.
For shared deployments use separate unprivileged identities or containers,
private scratch space, read-only PDK mounts, restricted networking, resource
quotas and an isolated filesystem per tenant. Do not share a writable project
with an untrusted concurrent process. Directory locks are advisory.

Use HTTPS and scoped, revocable tokens. Export secrets only to the gateway that
needs them. Avoid passing credentials in URLs, CLI flags and issue reports.
Redaction is best effort. Rotate any exposed credentials. Verify trusted
release provenance before checking SHA256SUMS. See [implementation limits](docs/security-policy.md).
