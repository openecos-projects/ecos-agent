# Architecture

[Overview diagram](../README.md#architecture) · [Repository decision](adr/0001-independent-ecos-agent-repository.md) · [Contract decision](adr/0002-declarative-json-mcp-contract.md)

## One call end to end

1. The CLI resolves the trusted project root or validates the cloud URL.
   Bootstrap intersects policy ceilings, captures available profiles and binds
   their tool specifications to explicit callables. A missing handler fails startup.
2. Stdio accepts one JSON value per line or a Content-Length body. JSON-RPC
   isolates the request ID in a context variable for the wire budget. Initialize
   negotiates a supported protocol date before discovery and calls.
3. Registry validates the schema subset and applies the action override or
   tool minimum. Invalid arguments return -32602. Policy and domain failures
   return a tool result with isError set. Unexpected exceptions return -32603
   without an internal traceback.
4. The selected adapter issues a bounded subprocess command, reads a guarded
   project artifact, delegates a session, or sends a cloud request. Redaction
   precedes JSON serialization and budget enforcement. A tool result carries
   JSON text, including when the result is an error or preview.

## Dependency rules

| Layer | Components and responsibilities |
| --- | --- |
| L0 | `core` owns shared values, typed errors, context, profiles and ports |
| L1 | `contracts` owns schemas, manifest metadata and routing. `security` owns guarded file access, environment policy, redaction and wire budgets |
| L2 | `knowledge` loads playbooks. `protocol` serves JSON-RPC. `runtime` discovers and launches processes and resolves projects |
| L3 | `adapters` implements backend, frontend, RTL and cloud operations independently of the protocol |
| L4 | `__init__` and `__main__` expose the CLI. `cli` uses `bootstrap` and the session worker. `bootstrap` binds providers and `sessions` orchestrates tuning with concrete adapters |

Components import only lower layers and their own modules. L4 also allows the
entrypoint and composition links shown above. Both the module and component
graphs must be acyclic. The AST checks in `tests/architecture` include local
and type-only imports. `tests/contract` also checks runtime independence.

Engine command arguments are lists. ECC paths resolve in order from --ecc-bin,
ECOS_ECC_BIN and trusted PATH. A missing backend leaves the core catalog visible.
Individual backend operations then report an actionable availability error.
Standalone file, waveform, lint, simulation and frontend adapters remain usable
with their respective inputs and executables.

## Durable work

Standalone tuning considers a bounded parameter space and isolated cand_l2_
workspaces. It records ownership and planned IDs under a directory lock before
forking. A detached worker checks its PID against the receipt. Updates preserve
the owner, idempotency key and contract identity. Status and cancellation are
routed to that owner. A stale worker cannot claim another worker's receipt.
Do not automatically resubmit a start after an ambiguous disconnect. List
sessions and inspect persisted state first.

The [standalone planner](local-tuning.md) takes the source snapshot, the ECC
parameter catalog and the requested flow range at session start. Each trial
forks the original workspace and carries forward the changes from the best
measured point. When ECC supports tuning reports, the agent can check the
parameter preview before a fork and the project comparison after a run.
The session checks the ECC executable and saved inputs before ranking results.
It records the best search point, improvement over the original baseline
and goal attainment separately. Adoption is a separate, human-approved call.

The optional one-shot ECC_TUNE_PLANNER_BIN can choose indices from a shortlist.
Proposal generation and bounds remain local. Desktop orchestration belongs to
ecos-ai-runner. Shared PPA, Autopilot, priors and general tuning algorithms
belong to @ecos/ai-core. Cloud jobs belong to the Web worker. DelegatedProvider
accepts explicit lookup and dispatch callbacks. It checks owner identity and
performs no fallback to standalone.

## Adding a capability

Update the manifest and schemas, add a provider implementation and a reviewed
binding, then test enabled, absent, denied and malformed cases. Include cloud
tests for core operations. Compare discovery with the release snapshot and
update the tool reference. Numbered playbooks use the manifest filename and slug,
so a tenth entry requires no filename parser change.
