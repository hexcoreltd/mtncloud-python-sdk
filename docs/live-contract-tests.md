# Live contract tests

The live tests use credentials from `.env` through `ClientSettings`.

## Process history (read contracts verified)

Live on 2026-11-06: history envelopes, instance filtering and scoped detail
pass against instance 4638 and process 32482. Its visible page has five processes with status `complete`;
these are provisioning/workflow records, not snapshot restore evidence.
Status transitions and recovery completion semantics remain unverified.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_processes.py -q -x --tb=short
```

Set `MTN_CLOUD_TEST_PROCESS_ID` for detail lookup and optionally
`MTN_CLOUD_TEST_INSTANCE_ID` for binding/filter checks. The suite performs GET
requests only, without assuming a terminal status or invoking process actions.
Missing selectors or insufficient data skip affected checks. History page
metadata is inspected without undocumented paging queries; see the
[process guide](processes.md).

## Snapshot discovery (partially verified)

Instance snapshot listing passed on 2026-11-05 and again on 2026-11-06.
Layout capability lookup now passes through instance-type detail; the
upstream library layout route returned 404. All 48 layouts across the 47
visible types report `hasSnapshots: false`. Detail checks need existing
snapshots, so restore/deletion remain unverified. SDK authentication and
inventory succeed on retry; the earlier 403 is not a current blocker.
With instance 4638, layout 309, type 89 and process 32482 selected, the combined
snapshot/process suite passed five checks and skipped three snapshot item
checks because the selected VM had no snapshots. No mutations ran.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_TEST_INSTANCE_ID=100 \
  uv run pytest tests/integration/test_live_snapshots.py -q -x --tb=short
```

Use an existing instance ID and optionally `MTN_CLOUD_TEST_SNAPSHOT_NAME` for
name lookup. These checks inspect collections and global details using GET
requests only. Missing configuration or data skips affected checks. No create,
restore or delete runs; upstream contract corrections and the creation return
type migration are described in the [snapshot guide](snapshots.md).

Set `MTN_CLOUD_TEST_LAYOUT_ID` and `MTN_CLOUD_TEST_INSTANCE_TYPE_ID` to include
the GET-only layout capability check.
The separately guarded `test_live_snapshot_lifecycle.py` needs all seven VM
placement selectors below, plus `MTN_CLOUD_TEST_RESTORE_PROCESS_TYPE` set to a
tenant-verified restore-specific process code. It requires explicit positive
layout snapshot capability metadata before provisioning and fresh process
completion before treating restore as successful. See the snapshot guide for
mutation commands, cleanup behavior and remaining live-verification limits.

## CLI instance planning (pending live verification)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_cli_plan.py -q -x --tb=short
```

Configure existing placement selectors as described in
[CLI planning](cli-planning.md#live-verification). Missing selectors skip this
test. The command resolves selections through GET requests only and checks
the JSON summary; it does not create an instance or validate its lifecycle.

## Virtual images (pending live verification)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_virtual_images.py -q -x --tb=short
```

These GET-only checks cover collection/detail envelopes, pagination and an
optional unique-name lookup with `MTN_CLOUD_TEST_IMAGE_NAME`. They preserve
the provider's default image scope. Empty/insufficient collections skip
affected item and pagination checks. Origin-filter behavior, image lifecycle
and provisioning compatibility remain pending; see the
[virtual-image guide](virtual-images.md). No images or instances are created.

## Running the suites

Run read-only checks:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest tests/integration -q -m "not mutation"
```

The create/delete test is separately guarded because it creates billable
resources:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 \
MTN_CLOUD_ALLOW_MUTATIONS=1 \
uv run pytest tests/integration/test_live_contract.py -q -m mutation
```

The mutation test selects a network whose zone pool matches the selected
resource pool, waits up to 30 minutes for provisioning, and verifies deletion.

The read-only suite also verifies router discovery, router types, network
types, subnet parent relationships, and provisioned-application discovery.

Focused networking checks, including raw collection envelopes and router
interface responses, are in `tests/integration/test_live_networking.py`.
They authenticate first and fail on connection or permission errors. Empty
collections skip the corresponding detail checks. See
[networking contract status](networking-contracts.md) for the latest evidence
and remaining contract gaps.

## Router lifecycle (pending live verification)

The router test uses a dedicated test subnet supplied by the operator and
does not allocate an external gateway. Use an unattached subnet reserved for
this test; it creates a router and removes that router in `finally`, including
when creation succeeds but a follow-up read or waiter fails. The subnet and
its parent network are retained.

`test_live_network_and_router_lifecycle` needs no existing subnet. It creates a
throwaway network (CIDR from `MTN_CLOUD_TEST_NETWORK_CIDR`, default
`10.254.254.0/24`) in the selected group, zone and pool with
`MTN_CLOUD_TEST_NETWORK_TYPE_ID`, waits for its subnet, attaches a router, then
deletes the router and the network. Cleanup also finds the network by its
unique name if the create request timed out. Right after creation, MTN Cloud
can answer the subnet listing with another network's subnet; the SDK drops it,
so the test simply waits for the new network's own subnet.

The VM test (`test_live_create_wait_delete`) never picks the first type, pool
or plan the API returns. Set `MTN_CLOUD_TEST_GROUP_ID`, `MTN_CLOUD_TEST_ZONE_ID`,
`MTN_CLOUD_TEST_POOL_ID`, `MTN_CLOUD_TEST_PLAN_ID`, `MTN_CLOUD_TEST_LAYOUT_ID`,
`MTN_CLOUD_TEST_NETWORK_ID` and `MTN_CLOUD_TEST_INSTANCE_TYPE_CODE`. It dry-runs
the selection, provisions one instance, waits until it is running, then
force-deletes it, cleaning up by name if provisioning fails partway.

Set `MTN_CLOUD_TEST_GROUP_ID`, `MTN_CLOUD_TEST_ZONE_ID`,
`MTN_CLOUD_TEST_POOL_ID`, and `MTN_CLOUD_TEST_ROUTER_SUBNET_ID` to positive IDs
for that test environment, then run:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_ALLOW_MUTATIONS=1 \
uv run pytest tests/integration/test_live_networking.py \
  -q -m mutation --tb=short
```

Both live and mutation flags are required. Missing test resource IDs fail
before creation. Passing unit tests does not mark this lifecycle live-verified;
run it when the MTN control plane is available and record the outcome.

## Network creation preflight (pending live verification)

The read-only `test_live_network_create_preflight` additionally accepts
`MTN_CLOUD_TEST_GROUP_ID`, `MTN_CLOUD_TEST_ZONE_ID`, `MTN_CLOUD_TEST_POOL_ID`,
and `MTN_CLOUD_TEST_NETWORK_TYPE_ID`. It checks placement for a sample
documentation-range CIDR using GET requests only, without creating a network.
If any ID is absent, this specific test skips; invalid supplied IDs fail.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_networking.py -q -k preflight
```

## Block-storage discovery (pending live verification)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_block_storage.py -q -x --tb=short
```

This suite uses existing volumes only: it checks collection/detail envelopes,
`instanceId` attachment evidence, and volume-type retrieval. No resources are
created or modified. Authentication/permission/transport errors fail the run.
Empty collections skip item checks; a detail response without `instanceId`
skips ownership verification while asserting the SDK classifies it as unknown.
No fixture or lifecycle contract should be marked verified from those skips.

The same suite includes a CLI `inventory --only volumes` check for the JSON
envelope, attachment-state fields and provider-metadata exclusions. This live
CLI check is prepared but has not been run against a healthy control plane.

## Object-storage configurations (pending live verification)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_object_storage.py -q -x --tb=short
```

These GET-only tests verify storage-bucket collection/detail retrieval and,
when at least two configurations exist, pagination. Provider credentials are
not printed or saved. Empty collections skip detail checks; missing/insufficient
pagination metadata skips the pagination check. Authentication, permission and
transport errors fail the run. The suite does not create/delete configurations
or S3 objects; mutation lifecycle verification remains pending.

The object-storage suite also includes a CLI `inventory --only storage-buckets`
check for the output envelope and credential-bearing field exclusions. Its
live validation remains pending. CLI scope validation, pagination, JSON/table
projection, error-message sanitization and exit codes have mocked regression
coverage. Debug tracebacks remain sensitive because they include original
exception causes.

## Backup capabilities and discovery (partially verified)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_backups.py -q -x --tb=short
```

These GET-only checks inspect existing configurations, results and job details,
and compare successive one-item pages when at least two items are reported.
Empty collections or insufficient pagination data skip the corresponding
checks. They never trigger execution, deletion or restore; those lifecycle
contracts remain pending. See the [backup guide](backup-recovery.md).

Live on 2026-11-06: catalog detail/code filtering/pagination, collection
envelopes and CLI inventory/job reads pass. The catalog has 42 active types;
`openstackSnapshot` (27) is offered for instance 4638/container 110776 by the
separate non-persisting validation endpoint. Configuration/job/result/restore
collections are empty; item and lifecycle verification remain pending.

Opt into that validation POST separately:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_RUN_BACKUP_PREFLIGHT=1 \
MTN_CLOUD_TEST_INSTANCE_ID=100 MTN_CLOUD_TEST_CONTAINER_ID=200 \
MTN_CLOUD_TEST_BACKUP_TYPE_CODE=openstackSnapshot \
  uv run pytest tests/integration/test_live_backup_preflight.py -q -x --tb=short
```

Use your tenant's IDs. The combined discovery/preflight suites passed 10
checks and skipped 8; unique-name reads confirm validation does not persist
a configuration or job. No execution, deletion or restore runs. Guest recovery
testing needs a disposable VM and access through a floating IP, bastion/VPN
or manual web-console checkpoint because private IPs are unreachable here.

The [resumable recovery experiment](backup-recovery-experiment.md) is separate
from pytest because it deliberately pauses for console hash observations.
It requires both live and mutation guards, provisions its own VM and saves
credential-free state under `.mtncloud-recovery/`. Its GET-only plan and
creation submission pass live; VM 4763 is provisioning, with console hash
checkpoints and full recovery still pending. Ordinary CI never starts it.

The backup suite also includes CLI configuration inventory, job listing and
execution-history checks. These use the same live guard and perform only GET
requests. No backup execution, deletion or restore command is invoked. CLI
configuration inventory and job reads pass against empty collections;
execution-history output still needs existing backup data. Unavailable data
skips affected checks without claiming item or lifecycle coverage.

## Applications (pending live verification)

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_applications.py -q -x --tb=short
```

Checks use the shared authenticated fixture and existing applications only.
Set `MTN_CLOUD_TEST_APP_NAME` to exercise unique-name lookup. No catalog order
or database mutation occurs. Pagination/item checks skip when insufficient
tenant data exists. Application inventory is not evidence of managed-database
lifecycle coverage; see the [application guide](application-discovery.md).
