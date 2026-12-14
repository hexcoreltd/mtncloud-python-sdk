# Disposable backup and recovery experiment

`tools/backup_recovery.py` runs a resumable experiment against its own VM,
backup configuration and generated job. It lives in the repository and source
distribution, not the installed SDK wheel. It is an operational validation tool;
passing its mocked tests does not establish successful recovery on MTN.

The workflow requires the MTN web console because the development host cannot
reach private VM addresses. The operator supplies hashes observed inside the
VM at three checkpoints. These are recorded console attestations, not automated
guest inspection or an application-consistency guarantee.

## Plan and provision

Configure SDK credentials through `.env` or `MTN_CLOUD_*` variables. Do not put
tokens or private keys in the recovery state. Run commands from the repository
root. Replace selectors below with explicit values from the intended test placement:

```bash
export MTN_CLOUD_RUN_LIVE_TESTS=1
uv run python -m tools.backup_recovery init \
  --group GROUP_ID --zone ZONE_ID --plan PLAN_ID --layout LAYOUT_ID \
  --network-id NETWORK_ID --resource-pool pool-POOL_ID --type-code INSTANCE_TYPE_CODE
```

`init` resolves provisioning through GET requests and saves a plan. It refuses
to replace an existing state. The default file is
`.mtncloud-recovery/recovery.json`, ignored by Git. Supply `--state PATH` before
the subcommand for a different experiment. State uses strict validation,
atomic replacement, private file permissions and a command lock. Preserve it
until cleanup is verified. A stale lock after a killed process needs inspection
before removal; it is never automatically stolen.

Actual resource mutations require the additional guard:

```bash
export MTN_CLOUD_ALLOW_MUTATIONS=1
uv run python -m tools.backup_recovery provision
uv run python -m tools.backup_recovery observe
```

Provisioning creates a uniquely named, billable VM with automatic backup
creation explicitly disabled. The network, group, pool and layout already
exist and are retained. Repeat `observe` while provisioning progresses. It
requires a running VM and exactly one explicit workload ID before moving to
`awaiting_original`. No existing VM can be selected as the experiment target.

`status` is local and works without credentials or live flags:

```bash
uv run python -m tools.backup_recovery status
```

## Record the original marker

Open the named VM's MTN web console. Run the `console_commands` shown in the
status output: write a run-specific file under `/var/tmp`, flush it, and read
its SHA-256. Record the actual console output:

```bash
uv run python -m tools.backup_recovery confirm original --sha256 HASH_FROM_CONSOLE
uv run python -m tools.backup_recovery backup
```

The runner validates instance-specific backup compatibility and explicitly
unscheduled account defaults. It creates a new configuration/job with retention
one, then verifies that the job belongs only to this run and explicitly has no
schedule or cron expression. Missing metadata remains unknown and blocks execution.
The currently supported experiment uses `openstackSnapshot`; this is separate
from the instance snapshot action.

The same `backup` command can execute an already configured experiment. A
write that times out stays pending and is never automatically resubmitted.
Use read-only reconciliation instead:

```bash
uv run python -m tools.backup_recovery reconcile
uv run python -m tools.backup_recovery observe
```

## Observe the backup, overwrite, and restore

Observations retain selected IDs and status labels, excluding provider logs
and raw configuration. The runner examines detail records for new candidate
IDs and requires explicit backup/instance/workload references, a timezone-aware
start time at or after the submission boundary, and an unambiguous match.
Missing metadata or clock skew can prevent correlation; neither triggers a
replacement execution.

`observe` without status options records evidence without claiming completion.
After establishing the provider's successful terminal label from the API and
console, supply it explicitly. There are no default terminal labels:

```bash
uv run python -m tools.backup_recovery observe \
  --success-status SUCCESS_LABEL --failure-status FAILURE_LABEL
```

The successful label and an end timestamp are both required. At
`awaiting_overwrite`, run the new console commands to replace the file with
the distinct overwrite marker, then record its hash and restore:

```bash
uv run python -m tools.backup_recovery confirm overwrite --sha256 HASH_FROM_CONSOLE
uv run python -m tools.backup_recovery restore
uv run python -m tools.backup_recovery observe
```

Restore is destructive to this disposable VM. Before submission, the runner
rechecks instance/configuration ownership and the unscheduled job. A restore
ID is saved, or an uncertain submission is reconciled through fresh, explicitly
bound restore history. Supply verified restore terminal labels to `observe`
when available, as for backup observations.

At `awaiting_recovered`, the console instructions **only read the hash**;
they never rewrite the marker. The original hash must have returned:

```bash
uv run python -m tools.backup_recovery confirm recovered --sha256 HASH_FROM_CONSOLE
```

Only this checkpoint sets `recovery_verified: true`. VM `running`, submission
acknowledgement, job status and an end timestamp alone do not verify the data.
The result covers a single test file, not database consistency or all guest data.

## Cleanup and retained artifacts

```bash
uv run python -m tools.backup_recovery cleanup
```

Cleanup checks ownership before deleting backup results, the configuration,
the now-empty generated job, and the VM. It verifies API absence and continues
independent cleanup stages after ordinary failures. A later `cleanup` command
can retry after inspecting saved errors. Cleanup can also abandon an experiment
before recovery verification; the recorded verification result remains false.
Unresolved provisioning/backup/restore writes must be reconciled before cleanup;
missing records are not permission to replay a submission or claim it never ran.

`api_cleaned` means the recorded resources are absent through their APIs.
It does not establish that underlying snapshots/images or retained provider
artifacts were reclaimed. Inspect those in the MTN console and only then attest:

```bash
uv run python -m tools.backup_recovery confirm-artifacts --absent
```

This records `artifact_cleanup_verified` separately, with console provenance.
Restore history may remain as an audit record: no undocumented history-deletion
endpoint or provider cascade flag is used. Keep the state/evidence until all
billable artifacts are accounted for. State is not a credential store or a
complete immutable audit log; file permissions do not replace host security.

## Verification status

The runner has mocked coverage for phase/hash prerequisites, account binding,
concurrent command exclusion, private atomic state, interrupted submissions,
no write replay, sparse detail discovery, scheduling checks and cleanup failures.
The SDK cleanup primitives follow HPE's pinned result/job DELETE contracts.
Live on 2026-11-06: GET-only placement and VM creation pass. The experiment
created instance **4763**, named
`sdk-recovery-d8f0ca9204ae487782e283775ccea47f`, in the existing lab network,
using the G1S1 plan and Ubuntu layout 309. Ownership checks pass; provisioning
is in progress. State is saved locally and ignored by Git. This billable VM is
intentionally retained for the console checkpoints; use `status`/`observe` to
resume and `cleanup` to abandon it once the submission is resolved.

No backup configuration or restore has been submitted for this run. Original
console hash evidence, provisioning completion, backup/restore transitions,
retention effects and recovered-file/provider-artifact verification remain
pending. See [backup contracts](backup-recovery.md).
