# Review CTS and hold closure

In the 17-step flow, PlaceOpt integrates post-CTS legalization into `cts`.
Check for the `LEGALIZED` design before reviewing the post-CTS clock topology.

## Inspect the clock implementation

1. Read the CTS report and relevant timing reports.
2. Check clock roots, sinks, buffers, insertion delay, and skew.
3. Inspect transition and fanout checks in each relevant clock domain.
4. Verify that the timing report uses propagated clocks as intended.
5. For a failed step, call `ecc_read_log` with its exact `stepId` and
   `errorsOnly=true`. In a separate call use `events=true`, `level="warning"`
   for structured warning and error events. Batch both reads in one turn when
   the step is known. These modes are mutually exclusive.

## Diagnose hold violations

- Inspect the fastest relevant corners and min-delay reports.
- Group violations by launch and capture domains and path endpoints.
- Check whether violations share a clock branch or data path segment.
- Confirm setup slack remains sufficient before changing delay or skew.
- Compare post-CTS and post-route metrics using consistent timing assumptions.

## Try and verify a correction

- Use `ecc_param_list` to check support and `firstAffected` for
  `timing_opt.hold_margin`. Target `routing` or `cts`, or start at
  `placement` when ECC identifies it as the first affected step.
- Treat standalone `timing_optimization` reports from historical 22-step
  workspaces as read-only evidence. Use the original step ID for log reads.
- Fork from the earliest affected step and modify the selected keys.
- Rerun through the timing stage used for verification.
- Compare setup, hold, slew, buffer count, area, and routing impact.
- Review both the improved paths and any new violations.

Keep the clock domain, corner, and flow stage with each comparison. Use
candidate adoption with a dry run so the exact parameter changes can be
reviewed alongside the timing evidence.
