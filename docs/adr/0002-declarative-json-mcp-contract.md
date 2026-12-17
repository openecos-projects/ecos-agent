# ADR 0002 — Declarative JSON MCP contract

Accepted for Contract 1.0.0.

Python and TypeScript clients need identical parameter validation, action
permissions, tool descriptions and playbook identity. Executing a Python
module to regenerate the Web catalog would couple builds to an engine checkout.

The root contracts/mcp_contract.v1.json owns definitions. Python loads an exact
packaged copy. Web can consume the checksummed release snapshot and generate
its own immutable source files. Keep the supported schema subset small and
publish golden input, denial and truncation cases. Bind callables explicitly.

This adds a copy step and a byte comparison to release checks. Formatting
changes can change the digest even when the parsed values are identical.
Review exported bytes before updating a consumer pin. Incompatible changes
require a new major contract.
