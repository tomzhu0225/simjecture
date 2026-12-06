# Adjust research operating settings

A campaign's deadline and resource reservations remain authoritative. Worker turn
boundaries, model response budgets and review packet sizes serve different purposes;
they should not silently prevent a feasible investigation.

## Defaults

New studies have no fixed worker action count and no automatic five-minute
worker interruption. The director can review a long-running turn concurrently in
a separate process and context, returning its decision to the main supervisor for
validation and application. Director usage is included in campaign accounting.

The host enforces review handoffs, replans, pauses, cancellation, inactivity
timeouts, the campaign deadline, and the protected reporting phase.

A new director replan can interrupt an older worker turn. The successor gets time
to acknowledge that replan with a recorded plan or reasoned challenge; the pending
response gates new experiments without interrupting its own response turn.

| Setting | Default | Effect when set |
|---|---|---|
| `worker_action_limit` | `null` | End a built-in API turn after that many actions and save a checkpoint. |
| `worker_checkpoint_seconds` | `null` | Set a hard wall-time cap per worker turn (may interrupt in-flight requests). |
| `review_seconds` | `null` | Set the timeout for director and independent review calls within the remaining campaign budget. |

With `review_seconds: null`, an existing study keeps its recorded director allowance;
otherwise the turn allowance applies (the study CLI defaults to 600 seconds). Older
studies with a saved 120-second director policy keep that value unless you raise
`review_seconds`. The optional journal synthesizer keeps its own smaller budget.

Changes apply to subsequent calls. A currently running model request keeps its existing
settings. The scientific hypothesis, acceptance rules, experiment timeouts and total
wall/storage/memory allowances do not change.

## Browser

In a study card or its experiment monitor, use **Run settings**, beside the deadline.
Leave a field blank to remove the local worker ceiling or use the recorded review
allowance. Enter a reason and save. The same settings are available to CLI operators
and the research director. Public hosted trials retain their operator-managed service
quotas and do not expose this administrative control.

## Command line

Inspect the effective settings:

```bash
simjecture study limits --campaign /path/to/study
```

Write the requested changes to a JSON file, for example `limits.json`:

```json
{
  "worker_action_limit": null,
  "worker_checkpoint_seconds": null,
  "review_seconds": 900
}
```

Apply it with a reason:

```bash
simjecture study limits --campaign /path/to/study \
  --limits-file limits.json --reason "Allow time to inspect the complete diagnostic"
```

Omitted fields keep their current values; setting `null` clears an override. Invalid
updates are rejected before persistence. The active policy is stored in
`operating_limits.json`, with change history under `operating_limit_changes/`.
Resume loads this policy without modifying the original launch contract.

The director can return an `operating_limits` update in its decision without
changing campaign deadlines, resource reservations, or storage delegation policies.

If a private provider profile sets `action_limit`, that value applies unless
overridden at the study level. Clear it in the profile to rely solely on the
campaign deadline.

## Model-provider budgets

Both the built-in API adapter and the hosted service omit `max_tokens` by default
so provider defaults apply. Private API profiles can set `max_tokens`,
`action_limit`, and `request_timeout_seconds`; hosted profiles also support
role-specific overrides such as `reviewer_max_tokens` and `researcher_max_tokens`.

The built-in request watchdog follows the turn budget unless overridden; interactive
work and hosted requests default to a 600-second watchdog. Native CLIs follow their
own transport settings. The supervisor's inactivity timeout is configured separately
with `--turn-seconds`.

Provider failures return to the supervisor's recovery path after a single SDK retry.
A failed reconnect before new work preserves the previous turn's receipts and
transport context. On resume, any orphaned director process is stopped and its
usage recorded before continuing.

An empty or truncated reviewer response is treated as a retryable error rather than
approval, and review retries preserve the provider's reasoning mode.

## Complete evidence and paged review

Large source files and result documents are stored in a content-addressed
`review_objects/` directory with their SHA256 hashes. Small files appear inline in
review packets, while large files appear as object references so reviewers receive
an index to the complete record without exceeding prompt-size limits. Acceptance
hashes bind to the full packet, and reviewers fetch referenced objects on demand.

Built-in API reviewers use the read-only `read_review_asset` tool, which accepts an
object SHA256, optional JSON path, and byte offset, returning `next_offset` for
paging. It cannot write files, run commands, or read credential files. Native
reviewers use their own read-only file tools against the study's object store.

Worker file, skill, and instrument readers also support byte offsets, and webpage
fetches return `next_offset` for incremental reading. Remote source paging requires
a worker version that supports the offset argument.

## Console logs and downloads

Managed interactive commands and simulations rotate and compress completed console
log segments while keeping a compact live `output.log`. Open **Complete console
logs** in the run's output panel to inspect or download the full log history.

Headless API commands also retain complete console logs alongside a short excerpt.
Large local artifact downloads stream directly from disk, while inline figure
previews stay size-capped for browser responsiveness. Upload quotas, hosted broker
limits, and experiment storage reservations are configured separately.

For the complete table of effective defaults and hosted limits, see
[Default limits and their purpose](../reference/default-limits.md).
