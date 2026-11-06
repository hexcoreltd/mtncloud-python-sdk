# Snapshot contracts and recovery

Modern snapshot adapters follow the upstream Morpheus contract and have
mocked regression coverage. Instance snapshot listing passed live on
2026-11-05; successful creation, restore and deletion remain unverified on MTN.
This feature corrects earlier adapters that assumed synchronous creation and
used different creation/deletion paths. Existing legacy `MTNCloud` resource
managers are unchanged and are not evidence of current contract validity.

## Discovery

```python
from mtn_cloud import MtnCloudClient

with MtnCloudClient() as cloud:
    snapshots = cloud.instances.list_snapshots(100)
    for snapshot in snapshots:
        print(snapshot.id, snapshot.name, snapshot.status)

    # Use existing IDs/names from your tenant.
    snapshot = cloud.instances.get_snapshot(100, 81)
    named = cloud.instances.get_snapshot_by_name(100, "pre-upgrade")
    detail = cloud.snapshots.get(snapshot.id)
```

`list_snapshots` reads the instance collection. The upstream contract declares
no pagination/filter parameters, so the SDK does not invent them. Scoped ID
and name lookup require unique matches; missing matches raise
`LookupNotFoundError`, duplicates `AmbiguousLookupError`. An explicit
conflicting instance reference is rejected. Missing parent metadata remains
unknown; collection membership is evidence from the scoped endpoint, not an
independent ownership assertion.

`cloud.snapshots.get(id)` retrieves global snapshot detail and checks that the
returned ID matches the request. IDs must be positive integers. Models accept
upstream string/null `state` and `datastore` alongside legacy dictionary
values. They retain `currentlyActive`, snapshot flags, storage size, parent
reference and file metadata. Missing status/flags stay unknown; no readiness
or recovery-success classification is inferred.

## Asynchronous creation: compatibility change

`instances.create_snapshot(instance_id, SnapshotCreate(...))` now performs
`PUT /instances/{id}/snapshot` and returns `SnapshotSubmission`:

```python
from mtn_cloud import MtnCloudClient
from mtn_cloud.models import SnapshotCreate

# MUTATING: run deliberately against a supported instance after MTN verification.
with MtnCloudClient() as cloud:
    submission = cloud.instances.create_snapshot(
        100, SnapshotCreate(name="pre-upgrade", memory_snapshot=False, for_export=False)
    )
    print(submission.instance_id, submission.process_ids)
```

This replaces the earlier POST adapter and `Snapshot` return value. Replace
uses of `created.id` with submission tracking and later snapshot discovery.
Process IDs identify operations, not snapshots; never pass them to snapshot
deletion or restore. Multiple processes can correspond to an instance with
multiple servers. An empty process list supplies no tracking identifiers.

Only explicit boolean `success: true` is accepted. Missing or malformed
process-ID data raises an SDK error with the instance ID in
`error.response["instance_id"]`. Inspect the instance before resubmitting;
an invalid response does not establish that the mutation failed. The SDK
does not automatically retry submissions or poll guessed completion states.
Read-only process inspection and caller-configured status polling are now
available through `cloud.processes`; see the [process guide](processes.md).
MTN status semantics and verified snapshot-completion policies remain pending.

`SnapshotCreate` retains name/description and adds optional `memory_snapshot`
and `for_export` flags. Explicit false values are preserved. Provider support
for those options still requires MTN verification.

## Provider support

Live runs on 2026-11-05 showed that MTN Cloud decides snapshot support per
instance type. `create_snapshot` on an `MTN-U24.04LTS` instance returned HTTP
400 with "Instance type does not support snapshots", raised as the SDK's
`ValidationError`.

MTN's instance-type detail includes layout `provisionType.hasSnapshots` and
`provisionType.hasMemorySnapshots`. Inspect these through the modern SDK:

```python
with MtnCloudClient() as cloud:
    layout = cloud.instance_types.get_layout(327, instance_type_id=104)
    flags = layout.provision_type
    supported = flags.has_snapshots if flags else None
```

Use IDs from your tenant. The required `instance_type_id` selects
`GET /instance-types/{id}`; the outer type ID and the layout's parent reference
must both explicitly match. Missing flags remain `None`; a provider code, OS
name or default layout does not establish capability. Explicit true flags
describe the provision type, not tenant permissions or support for every
instance type. The API may still reject a particular instance.

Live checks on 2026-11-06 correct the earlier claim that layouts have no
capability metadata. All 47 visible instance types were inspected through
their detail endpoints: all 48 layouts reported `hasSnapshots: false`.
The collection response omitted those flags, so collection-only inspection
cannot determine capability. Upstream `GET /library/layouts/{id}` returned
404 for three known layouts; the SDK uses the working instance-type detail
route instead. No snapshot-capable candidate was found in this tenant.
This does not establish whether separate backup or volume snapshot workflows
are supported.

Subsequent backup discovery on 2026-11-06 found `openstackSnapshot` in the
backup catalog, and non-persisting validation offers it for the Ubuntu VM.
That separate workflow now has typed adapters and live preflight evidence;
successful backup/restore remains unverified. See [backup recovery](backup-recovery.md).

The SDK discovery example now succeeds from the development host. A separate
unauthenticated `/ping` comparison returned 403 with Requests' default
User-Agent but 200 with the SDK's User-Agent; changing only `Accept` still
returned 403. The standalone monitor now identifies itself explicitly and
also returns 200. The earlier 403 results are not a current authentication
blocker, and their original cause was not established. No resources were
created or changed during these checks.

The [capability example](../examples/snapshot_capabilities.py) prints only
selected flags. It performs one GET and does not create a trial instance.

## Restore and deletion

`instances.revert_snapshot(instance_id, snapshot_id)` checks the instance
collection before submitting the existing PUT restore action.
`instances.delete_snapshot(instance_id, snapshot_id)` performs the same
membership check, then deletes through `/snapshots/{snapshot_id}`. Missing,
duplicate or conflicting membership prevents the write. This introduces a
read permission requirement and an extra GET. The check and mutation are not
atomic; a provider-side change can still occur between them.

`snapshots.delete(snapshot_id)` deliberately targets a global snapshot ID
without an instance check. Both deletion variants and restore return true
only on explicit boolean acknowledgement. Empty, malformed and explicit
failed responses raise an SDK error. True means submission acknowledged;
it does not prove deletion, restored data consistency or application readiness.
404 and permission errors propagate, and writes are not automatically retried.
Restore is destructive to later changes and needs an independently tested
recovery procedure. No restore or deletion was run during this implementation.

## Verification and sources

The contract reference is HPE's
[OpenAPI specification at revision cec1593](https://github.com/HewlettPackard/morpheus-openapi/tree/cec1593e56d04d0515ffa904b1da9f7c56e9f007).
Relevant paths are
[instance snapshot creation](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40instances%40id%40snapshot.yaml),
[instance collection](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40instances%40id%40snapshots.yaml)
and [global detail/deletion](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40snapshots%40id.yaml).
Layout discovery follows the same revision's
[layout detail endpoint](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40library%40layouts%40id.yaml)
and [provision-type capability schema](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/components/schemas/provisionType.yaml).
Upstream documentation establishes the implementation reference, not MTN
tenant permissions, enabled provider capabilities or completed live validation.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_TEST_INSTANCE_ID=100 \
  uv run pytest tests/integration/test_live_snapshots.py -q -x --tb=short
```

Use an existing instance ID. Optionally set `MTN_CLOUD_TEST_SNAPSHOT_NAME`
for exact-name lookup. The guarded suite performs GET requests only. Missing
configuration or empty collections skip relevant checks without claiming
detail or lifecycle coverage. Set `MTN_CLOUD_TEST_LAYOUT_ID` and
`MTN_CLOUD_TEST_INSTANCE_TYPE_ID` to additionally exercise the GET-only layout
capability check. The capability lookup and snapshot collection check pass
live; snapshot detail checks currently skip because the selected VM has none.

## Guarded lifecycle verification

`tests/integration/test_live_snapshot_lifecycle.py` provisions its own billable,
disposable VM. Configure the seven explicit placement selectors described in
[live contract tests](live-contract-tests.md), and set
`MTN_CLOUD_TEST_RESTORE_PROCESS_TYPE` to a restore-specific `processType.code`
verified for your tenant. No code is guessed or supplied as a default. The
test checks configuration and layout capability metadata before provisioning;
unknown/false capability skips and lookup errors fail before resource creation.

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_ALLOW_MUTATIONS=1 \
  uv run pytest tests/integration/test_live_snapshot_lifecycle.py -q -x --tb=short
```

Creation must supply process IDs, and each must reach `complete`. Before
restore, the test records visible process IDs and the UTC request boundary.
After acknowledgement it requires exactly one fresh process with the explicit
instance reference, configured restore type and a timezone-aware start time
at or after that boundary. Only after that process reaches `complete` does
it check VM readiness and delete the snapshot. `failed` fails the waiter.
A VM already reporting `running` cannot establish restore completion.

Process history is a provider-selected page. Missing records, ambiguous
matches, absent metadata or server clock skew can prevent verification;
the test fails without claiming success. These test status labels are not a
general SDK recovery policy. Multi-process restores and restored disk or
application consistency require additional live evidence and are not verified
by this harness.

On failure or interruption, cleanup attempts to remove the disposable VM,
including lookup by its unique name. If restore delivery or completion is
uncertain, it avoids explicitly deleting the snapshot, but still attempts VM
deletion to limit resource leakage. Inspect that VM's remaining resources if
cleanup fails; the provider's deletion behavior during restore is unverified.
The full creation/restore/deletion lifecycle remains pending on MTN Cloud.

Snapshot files, descriptions, state and datastore data can contain sensitive
metadata. Model representations omit metadata and rendered validation errors
hide input values. Raw serialization and structured validation details remain sensitive. The
[read-only example](../examples/list_snapshots.py) prints selected fields.
