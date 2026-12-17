# Authorization and execution limits

## Authorization

The CLI defaults to read-only. The least permissive of --policy,
ECOS_AGENT_MAX_POLICY and the cloud-only ECOS_AGENT_TOKEN_POLICY sets the
gateway ceiling. A host that knows token scopes can supply a stricter ceiling.
The remote service must authenticate every call against actual token scopes.
The gateway never derives privileges from a token string. Require all applicable
workspace constraints and host approvals even when the policy permits a call.

| Minimum | Examples | Extra checks |
| --- | --- | --- |
| read-only | project discovery, reports, files, VCD, tune status | Validate selectors and bound evidence |
| candidate | fork, sweep, candidate run, simulation, tuning start | Check candidate lineage, baseline protection and directory isolation where applicable |
| workspace-write | parameter edits, adoption, project configuration and file patches | Review the preview and use revision or digest preconditions |

The manifest overrides minima by action. For example, project discovery can
run read-only. A dry run of adoption still requires workspace-write. The
internal worker has no tool binding. See [all actions](mcp-tools.md).

## Files and execution

Reject traversal, symbolic links and malformed workspace IDs on guarded paths.
Walk parent directories with O_DIRECTORY and O_NOFOLLOW. Check regular files
on the opened descriptor. File edits lock the parent, compute SHA256 over the
exact UTF-8 bytes, stage an exclusive file, recheck the digest and replace
within the same directory. A stale base returns FILE_CONTENT_CHANGED. Refresh
the file and re-evaluate the patch. A noncooperating writer can still race a
check. External tools require separate isolation as described in [SECURITY](../SECURITY.md).

Executable discovery ignores relative PATH entries, the working directory and
world-writable directories. Use absolute overrides from trusted host settings.
Subprocesses receive a role-specific allowlist of host, locale, scratch, PDK
and managed tool paths. The runner strips arbitrary PYTHONPATH, cloud tokens and
LLM credentials, and restores LD_LIBRARY_PATH_ORIG for external binaries.
It drains both pipes and retains a bounded prefix per stream. Timeouts signal
the POSIX process group with TERM then KILL. Set OS limits for CPU, disk and
memory, including child processes that detach themselves.

## Wire limits

| Boundary | Limit |
| --- | --- |
| Input frame and total Content-Length headers | 4 MiB and 8 KiB |
| JSON depth and requests per batch | 64 and 32 |
| Encoded request ID | 1 KiB, further limited by the tool budget |
| Discovery response | 512 KiB per response |
| Tool result | 16 KiB including escaped content, envelope, ID and framing allowance |
| Compact probe | Less than 16 KiB |
| Cloud response read | 16 MiB |
| Source text and VCD window | 2 MiB and 8 MiB |

Set --max-output-bytes between 1024 and 16384. Larger values are capped.
Tool limits apply individually in a batch. JSON previews identify the original
size and may end within a token. Ask for a narrower slice. Cloud requests
reject redirects. Treat timeout of a write as an unknown outcome and reconcile
with the owner before any retry.
