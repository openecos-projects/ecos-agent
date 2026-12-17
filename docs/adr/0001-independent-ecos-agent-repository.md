# ADR 0001 — Independent ecos-agent repository

Accepted for 0.1.0.

The gateway connects backend implementation, frontend diagnostics, generic RTL
tools and cloud clients. Distributing it inside the backend forced every client
to take on compiler packaging and tied protocol upgrades to compiler releases.

Maintain a standalone Apache-2.0 Python package. Interact with engines through
public CLI arguments and JSON, with Web through authenticated HTTP. Retain a
bounded independent tuning provider. Studio and Web own their long-running
work. Preserve protocol and project identifiers across migration.

This decision allows a small zipapp and compiler-free cloud use. It adds a
version boundary. Release gates must test real CLIs, distribution startup and
contract digests. The initial extraction and mapping are in [provenance](../provenance.md).
