# Standalone ECC tuning

Start a local MCP server for a registered project with
`ecos-agent mcp --mode local --project /path/to/project --policy candidate`.
Use `ecc_workspace_status` and `ecc_diagnose` to identify a workspace and
its quality blockers. The following `ecc_tune_session` example asks for
at least 30 ps of hold slack within a two-hour total budget.

```json
{
  "action": "start",
  "workspaceId": "baseline",
  "plannerMode": "deterministic",
  "objective": "timing",
  "targets": {"minHoldWnsNs": 0.03},
  "maxRounds": 2,
  "candidatesPerRound": 1,
  "maxWallSec": 7200
}
```

Use `{"action":"status","sessionId":"<sessionId>"}` to check progress.
After a disconnect, list sessions by workspace before submitting another start.
The worker runs independently of polling. In `step_approval` mode the host
runs the approved candidates with `ecc_candidate_run`. The optional
`ECC_TUNE_PLANNER_BIN` selects indices from a validated shortlist in later
rounds. The deterministic planner needs no model credentials. Studio,
delegated and cloud sessions remain with their existing owners.

## Trial selection

* The planner reads the workspace snapshot and the step-scoped placement
  catalog. It checks the effective value, declared bounds, available choices
  and the requested flow range. It excludes scoring-only `qor.profile` and
  the unverified `route.RT.-enable_timing` switch from automatic trials.
* Preserve configured `floorplan.core_util` and ECC defaults. For an unconfigured
  utilization-based floorplan without an area cap, the initial trial can use
  0.45 within the normal ICS55 v2 range of 0.40 to 0.50. Placement target
  density and observed standard-cell utilization have distinct meanings.
* When committed routing metrics include `route_la_total_overflow`, require
  positive layer assignment overflow and more than one independent DRC
  violation. If the metric is absent, require early global routing overflow
  together with multiple detailed routing violations, final DRC and LVS
  violations and multiple routing shorts. Each
  reduction starts from the best measured point and is at most 0.05, down
  to 0.40. Skip reductions for fixed or unknown sizing modes, or when
  measured geometry indicates a conflict with the area budget. A pre-route
  warning alone never prunes a candidate. Stage pruning uses the explicit
  area cap and the committed floorplan.
* Hold deficits prioritize additional repair margin. Setup, skew, area and
  power trials target mapping, placement and clock-tree parameters. Each
  candidate forks the same baseline and carries forward validated changes.
  The planner leaves RTL, clocks and corner selection intact.

## Comparing results

For catalogs with `support`, automatic trials require a known schema and
recommendable entry. The planner rejects explicit native exclusions and
checks `firstAffected`. Unknown native support can still be tested if ECC
allows it. The read-only `ecc report tuning --set` preview checks all deltas
against the original source revision before the fork. A missing, ineffective
or conflicting change stops with `parameter_preview_failed`. The candidate's
`parameterPreview.firstAffected` leaves the requested run range intact.

After a valid preview, if both measurements have STA corners, the agent
checks `ecc report tuning --compare` and exposes `projectComparison` and,
for a retained point, `bestProjectComparison`. Incompatible, insufficient or
unverifiable comparisons stop with `project_comparison_failed` and keep the
fork. Observational matches can inform exploration. A blocked gate or
excluded result cannot establish goal attainment. Legacy CLIs without
support metadata or the preview command still use the local checks. The
agent does not execute other suggestions in the project report.

For proof-aware ECC builds, optionally set `ECC_TUNING_VERIFY_INPUTS=1`
for both the baseline and the MCP host, with the same `ECC_PDK_ROOT`.
The agent forwards only an explicit `1`. Proof collection adds startup I/O
and cannot reconstruct missing historical measurements.

The default endpoint is STA. A power or IR objective requires its measurement
stage. An explicit range which cannot measure the requested target returns
an error. Generation-backed workspaces retain the default synthesis start
unless the caller chooses a narrower range. A `workspace_reuse_failed`
result preserves the failed workspace for inspection and stops further
trials. A fresh session may start at synthesis if the budget allows it.

Physical flows retain nonnegative setup and hold targets and zero DRC by
default. Comparisons use worst-corner measurements, available TNS and
violation counts, coverage, and applicable LVS, antenna and post-route
equivalence checks. The agent checks lineage, saved design and PDK binding,
copied files in `origin` and saved parameters. It allows the plot suppression
setting and rebased workspace-local file names. A `metrics_only` comparison
lacks saved input evidence. Verify external tool versions, PDK contents and
external dependencies separately.

| Receipt field | Interpretation |
| --- | --- |
| `decision` | Focus and utilization policy. `referenceWorkspaceId` and `currentValues` identify the starting point for new changes. Candidate `params` are cumulative relative to the original source. |
| `progress` | Number of completed steps, step count, last completed and first pending steps from the committed snapshot. |
| `baselineGoalSatisfied` | The source reached the endpoint and passed the session checks. Balanced sessions can stop at `baseline_satisfied`. |
| `bestCandidateWorkspaceId` and `bestComparison` | Retained search point and the reason it was selected. The baseline has no candidate ID. Ties keep the existing reference. |
| `improvedOverBaseline` | True for an `improved` winner measured against a complete source. A `first_measurement` or `physical_progress_only` leaves this flag false. |
| `lastTimingTradeoff` | Most recent timing tradeoff, including its reference, parameters, classification, regressions and both measurements. This survives fork cleanup. |
| `goalCheckSource` and `goalCheck` | Source of the displayed checks and their results. Missing evidence is unknown. |
| `goalCheck.advisories` | Remaining transition, capacitance and fanout violations, plus synthetic IR model warnings, within the measured prefix. Review these even when targets pass. |
| `bestGoalSatisfied` | A winning candidate met the goals. False when no candidate won. |
| `lastFailure` and `stopReason` | Execution failure and termination reason, including available step, exit code and redacted reason. |
| `runtimeCheck` | Whether ECC launcher metadata and a usable public version report were available at session start. |

Passing gates must stay closed and newly blocked ECC quality checks prevent
selection. Reducing the combined DRC, LVS and antenna count takes priority.
When this count does not fall, an otherwise winning trial with worse negative
setup or hold slack, more negative TNS or more violations is marked
`timing_tradeoff`. The next round keeps the previous best point. A trial can
spend positive slack within the targets. Missing reference timing metrics or
a different expected corner count preclude selection. ECC's reported violation
counts can include the same path at several corners.

If physical errors fall while unresolved timing worsens against the original
baseline, a `physical_progress_only` candidate can still guide the next
congestion trial. Later trials must recover relative to the original source
before they count as an improvement. A retained search point alone gives
no basis for adoption.

Keep the same CPU affinity and thread budget when creating the baseline, running
it and launching the host. ECC can recompute placement and legalization defaults
at fork time. A positive integer `ECC_THREADS` set by the host is forwarded to
the local ECC process and detached worker. The planner never raises the CPU
allocation or tunes the thread count.

Point `--ecc-bin` at a stable build. New sessions check launcher metadata
and the available identifiers from `ecc version --json` before forking, after
configuration, before automatic execution, after evaluation and before cleanup.
A change or lost version report stops further trials with `ecc_runtime_changed`.
An in-flight run is checked on return. Affected measurements stay out of the
ranking, and the workspace remains available. During approval waits only
launcher metadata is polled. Keep your own build records for the original
baseline, external executions, dependencies and changes between checks.

The session checks the fork after applying settings, before automatic execution
and after completion. A mismatch stops the session and keeps the fork.
`lastFailure.phase` reports `before_run` for an unexecuted candidate or
`after_run` for a result ineligible for selection. For `parameter_mismatch`
with `threadChanges`, compare the expected and observed values with the host
and per-step thread settings. Correct the environment before starting again.

ECC fills some generated IO constraints after loading the design. With the
original timing source present, recognized pending ECC templates in `pre_CTS`
and `post_CTS` must match the expected paths and bindings and remain unchanged
while queued. RTL and timing source content must match throughout. A completed
candidate must also match the full set of generated files before ranking.

An improved candidate may still fall short of the goal. The session retains
the best and failed workspaces. It checks lineage and revision before
cleaning up other evaluated forks, marking them `removed`. Use individual
`ecc_candidate_create` and `ecc_candidate_run` calls to keep every fork.

Oversized responses retain prioritized evidence and mark `truncated`.
Inspect individual steps or candidates for more detail. STA completion
covers the requested prefix only. Check electrical warnings, power, IR model,
Harden and any required signoff before accepting a design. Use the `signoff`
report in `ecc_read_report`. Treat IR numbers from a `synthetic` model as
experimental estimates. Candidate adoption
always requires separate human confirmation.
