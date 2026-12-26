# MCP tools in Contract 1.3.0

Use tools/list for full property schemas. The tables summarize the
[public contract](../contracts/mcp_contract.v1.json). A dash means there is
no unconditional required field. Some actions need additional selectors.
Pass exact projectId values in the cloud. In local mode omit projectId for
the active root. Prefer a dry run before writing and inspect isError before
using content.

A typical investigation starts with ecc_project_info and ecc_workspace_status.
Use ecc_diagnose to narrow the issue, then request a report or a smaller log
slice. For an experiment, fork with ecc_candidate_create, run the returned
candidateId, compare against the source, and ask for approval before adoption.

## Discovery and evidence

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_capabilities` | — | read-only | Discover runtime capabilities before choosing tools for this session. |
| `ecc_list_projects` | — | read-only | List accessible projects to obtain an exact cloud project ID. |
| `ecc_project_info` | — | read-only | Read design metadata and discover exact workspace IDs for subsequent calls. |
| `ecc_workspace_status` | workspaceId | read-only | Read workspace flow status to identify failed or pending steps. |
| `ecc_diagnose` | workspaceId | read-only | Triage failures and QoR with bounded findings, critical paths, and DRC hotspots. |
| `ecc_read_report` | workspaceId | read-only | Inspect overview or signoff readiness, or request a single step by stepId. |
| `ecc_read_log` | workspaceId | read-only | Read a step log, search workspace logs, or isolate structured failures and events. |
| `ecc_job_status` | — | read-only | Poll a cloud run by jobId or inspect a local candidate by workspaceId. |
| `ecc_mpc_validate` | — | read-only | Validate MPC metadata and the five-port mpc66-v1 RTL contract. Start locally with {}. |

## Workspace and parameters

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_param_list` | — | read-only | Look up supported parameter keys before setting overrides. |
| `ecc_param_diff` | — | read-only | Inspect overrides and baseline values before selecting keys. |
| `ecc_compare_workspaces` | workspaceId, otherWorkspaceId | read-only | Compare committed evidence for workspaceId (baseline) and otherWorkspaceId (candidate). |
| `ecc_param_apply` | workspaceId | workspace-write | Set or unset workspace parameter overrides in one batch, optionally guarded by revision. |
| `ecc_macro_manage` | workspaceId, action | read-only | Use action='show' under read-only policy. Mutations require workspace-write. |
| `ecc_project_configure` | action | workspace-write | Discover RTL tops, clocks, resets and MPC66, or configure and run. |

## Candidates and bounded sessions

For automatic local trials, follow the [standalone tuning guide](local-tuning.md)
or [中文调参指南](local-tuning.cn.md). With `ecc_tune_session`, pass
`workspaceId` to `start` and `sessionId` to `status` or `cancel`. After a
disconnect, use `list` with the optional `workspaceId` filter before starting
another session. A completed session can have exhausted its budget. Check
`stopReason`, `baselineGoalSatisfied` and `bestGoalSatisfied` before adoption.

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_candidate_create` | workspaceId | candidate | Fork workspaceId with overrides. Use the returned candidate ID to run and compare. |
| `ecc_sweep_create` | workspaceId, prefix, variants | candidate | Fork variants from the exact source workspaceId using prefix for candidate IDs. Set skipDisplayPlots=true for speed and runImmediately=false to create without running. |
| `ecc_sweep_compare` | workspaceId, candidateIds | read-only | Rank candidates against the baseline. Review the Pareto frontier before adoption. |
| `ecc_candidate_run` | candidateId | candidate | Run an existing candidate. Poll the returned cloud jobId with ecc_job_status. |
| `ecc_candidate_adopt` | workspaceId, candidateId | workspace-write | dryRun=true previews the exact parameter patch without mutating baseline. Apply selected overrides after human confirmation. |
| `ecc_tune_session` | action | candidate | Start, inspect (status/list), or cancel isolated cand_l2_* parameter-only tuning. Reuse project specTargets, default to proxy sta, and confirm adoption with a human. |

## Source, simulation and geometry

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_file_list` | — | read-only | Find project-relative paths by prefix or search source text before reading a file. |
| `ecc_file_read` | path | read-only | Read numbered source ranges to locate RTL, testbenches, or exact text for edits. |
| `ecc_file_patch` | path | workspace-write | Pass oldText and newText for an exact edit, or content for a full file replacement. |
| `ecc_fastcheck` | — | read-only | Run sub-second slang/verilator syntax and lint checks. Pass candidate RTL as overrides before applying a diff. |
| `ecc_sim_run` | — | candidate | Run RTL simulation, list saved runs, or inspect a run by simId. rtlFiles lists design RTL sources only (do not include testbench); omit rtlFiles to auto-discover under rtl/. |
| `ecc_waveform_inspect` | — | read-only | Inspect VCD by simId. Bound signals and transitions when tracing X/Z values. |
| `ecc_geometry_probe` | — | read-only | Probe saved layout geometry. Begin with a summary for the target workspace. |

## Local synthesis and PDK geometry

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_area_estimate` | — | candidate | Measure mapped standard cells with ECC's `fast-estimate-v1` profile. |
| `ecc_timing_estimate` | — | candidate | Check post-synthesis timing and mapped area in one local ECC run. |
| `ecc_pdk_inspect` | — | read-only | Read NAND2 reference area, site, tap, endcap, halo and routing geometry, plus PDK and library digests. |

All three core tools require local mode. Pass `{}` to inspect the active PDK or
`{"pdk":"ics55"}` to select it explicitly. Each estimate uses the active
project unless `projectId` selects a project under the allowed root. For example,
pass `{"topModule":"counter","clockPort":"clk","frequencyMhz":100}` or
`{"topModule":"alu","noClock":true}`. ECC writes into a private temporary
directory that the agent removes after the call. The timeout is 90 seconds
for synthesis and 30 seconds for PDK inspection. If the tool reports
`tool.not_available`, upgrade ECC or set `--ecc-bin`.

Area and timing synthesis failures return an MCP error with a canonical code,
a bounded operational error envelope and a routing decision. The measurement
status distinguishes failed synthesis, an STA failure and an unspecified
resource limit. A resource limit alone does not confirm an out-of-memory kill.
A tool crash requires manual escalation with zero automatic retries.

Use `status` to interpret the `ecc_area_estimate` Stage A measurement. ABC delay is a mapping
proxy. Timing always reports `staAvailable=false` and `verifiedFmaxMhz=null`.
For `unmapped_memory`, check `inferredMemories` for large `$mem` arrays. For
`unresolved_blackbox`, inspect `unresolvedInstances` and the
`UNRESOLVED_MACRO_GEOMETRY` code. Never infer total die area or template fit
from incomplete mapping. A `truncated` result may contain only the first
inventory entries. When present, `inventoryCounts` gives the original list sizes.

### Fast timing before place and route

Call `ecc_timing_estimate` with `{}` for `fast-timing-v1` and five paths. For
example, pass `{"top":"counter","clock":"clk","frequency_mhz":100,"top_paths":3}`.
Use `profile="timing-opt-v1"` to try the stronger delay optimization. Set
`top_paths` from 1 to 10. For a clockless design omit `clock` and pass
`no_clock=true`. The aliases `topModule`, `clockPort`, `frequencyMhz`, `topPaths`
and `noClock` also work. Use one spelling per argument.

Pass `sdc` as a project-relative path to a trusted constraints file. The agent
copies the file into the private temporary directory. ECC prioritizes user
constraints, then explicit clock settings, then inference. Check `sdcSource`
and `sdcSummary` before comparing results. If ECC reports
`tool.not_available`, upgrade ECC or select it with `--ecc-bin`.

Inspect `postSynthSta.pathGroups`, `criticalPaths` and `areaSummary` together.
The `post_synthesis` corner uses `zero_wireload`. Only the full flow can verify
signoff timing. `verifiedSignoffFmaxMhz` stays null. When timing is incomplete,
`postSynthSta` is null and `criticalPaths` is empty. For `unmapped_memory` or
`unresolved_blackbox`, check the sampled inventories in `areaSummary` when
available. A `truncated` response omits some details to fit the frame. The
agent returns no raw timing reports.

Local `ecc_diagnose` reads STA attribution from the current successful
step. Its `staCoverage` summary keeps endpoint totals separate from sampled
paths. A null total means the count is unknown. The summary includes up to
eight coverage rows with separate path-detail and endpoint truncation flags.

## Optional local profiles

| Tool | Required fields | Default minimum | Purpose |
| --- | --- | --- | --- |
| `ecc_fe_check` | — | read-only | Check, inspect, or run the local ECC-FE frontend flow. |
| `ecc_geom_probe` | path | read-only | Inspect a saved geometry manifest. |

Use `ecc_fe_check` with `{"action":"check","step":"review.timing"}` to
preflight a Review target. Use `run` with `only` for isolated execution.
A step-specific `status` request includes a saved `failure` summary when
ECC-FE can explain a failed step or isolated Review target. Check freshness,
stale steps and previous success timestamps before reusing downstream results.

## Action overrides

| Tool | Action and minimum |
| --- | --- |
| ecc_macro_manage | show → read-only, set → workspace-write, remove → workspace-write, import → workspace-write |
| ecc_sim_run | run → candidate, list → read-only, detail → read-only |
| ecc_project_configure | discover → read-only, configure → workspace-write |
| ecc_tune_session | start → candidate, status → read-only, list → read-only, cancel → candidate |
| ecc_fe_check | check → read-only, status → read-only, qor → read-only, coverage → read-only, handoff → read-only, run → candidate |

The core ecc_geometry_probe remains listed without a local probe executable.
The local-geometry profile adds ecc_geom_probe for manifest paths. The
frontend profile adds ecc_fe_check. Tool names are never inferred from
executable names.

## Playbooks

Use resources/read to fetch Markdown or prompts/get to request the same text
as a user message. Each pair has an independent SHA256 in the manifest.

| Resource URI | Prompt name |
| --- | --- |
| `ecc://playbooks/setup_and_pdk` | `playbook_setup_and_pdk` |
| `ecc://playbooks/mpc66_v1_workflow` | `playbook_mpc66_v1_workflow` |
| `ecc://playbooks/synthesis_and_timing` | `playbook_synthesis_and_timing` |
| `ecc://playbooks/floorplan_and_macros` | `playbook_floorplan_and_macros` |
| `ecc://playbooks/placement_and_congestion` | `playbook_placement_and_congestion` |
| `ecc://playbooks/cts_and_hold_closure` | `playbook_cts_and_hold_closure` |
| `ecc://playbooks/drc_lvs_signoff` | `playbook_drc_lvs_signoff` |
| `ecc://playbooks/candidate_exploration` | `playbook_candidate_exploration` |
| `ecc://playbooks/rtl_sim_and_waveform` | `playbook_rtl_sim_and_waveform` |
