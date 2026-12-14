# Backup capabilities, configuration and recovery

The modern `cloud.backups` service inspects existing configurations, job
definitions, execution results and restore history. It also exposes typed
instance configuration validation, configuration creation and an explicit
restore-to-existing submission. Successful backup execution and guest-data
recovery remain unverified; scheduling mutations and retention management are
not implemented.

## Discover capabilities and validate an instance

```python
from mtn_cloud import MtnCloudClient
from mtn_cloud.models import BackupInstanceCreate

with MtnCloudClient() as cloud:
    types = cloud.backups.list_all_types()
    for kind in types:
        print(kind.id, kind.code, kind.restore_existing_enabled)

    request = BackupInstanceCreate(
        name="disposable-recovery-test",
        instance_id=100,
        container_id=200,
        backup_type="openstackSnapshot",
    )
    checked = cloud.backups.validate_create(request)
    print(checked.success, len(checked.errors))
```

Replace IDs with tenant resources; container IDs are returned by instance
detail. Catalog list/page/all-page methods support `code` and `active`, with
`get_type(id)` for detail. Absent capability flags remain `None`. An active
catalog entry does not establish compatibility with a particular VM.

`validate_create` performs `POST /backups/create`, documented as non-persisting.
It creates no configuration or job. The typed response retains instance and
container references, offered type codes, field errors and selected account
defaults. A successful response must explicitly match the requested instance
and workload; failed validation can be inspected without creating resources.
Submitted/default configuration and error messages remain sensitive.

The [example](../examples/backup_preflight.py) lists types using GET by default;
`--validate` explicitly opts into the non-persisting POST. Missing metadata
does not imply that a type is supported or a job will be unscheduled.

Live on 2026-11-06: the catalog lists 42 active types, including type 27,
`openstackSnapshot`. Validation against instance 4638/container 110776 returns
success and offers that type. This is separate from the instance snapshot
action whose layouts report `hasSnapshots: false`; see [snapshots](snapshots.md).
No backup configuration, execution or restore was submitted during discovery.

## Create a configuration deliberately

`cloud.backups.create(request)` always validates first, requires the requested
type to be explicitly offered and then submits `POST /backups`. It returns
a typed `Backup` only after explicit acknowledgement and matching name,
instance, container and type identities. Defaults can create a scheduled job;
inspect `checked.backup_settings` and choose job settings deliberately.

`BackupInstanceCreate` supports new jobs, cloning and adding to an existing
job. Clone/add operations require `job_id`; adding to a job rejects new-job
settings. Names and type codes must be nonempty and IDs must be positive
integers. Retention values are passed through without assigning special
semantics to zero. Provider-specific database credentials and arbitrary
configuration are outside this request model.

```python
# MUTATING: use a disposable instance and deliberate job settings.
with MtnCloudClient() as cloud:
    backup = cloud.backups.create(request)
```

Configuration creation does not prove a usable backup exists. A malformed
response can follow a successful mutation: inspect configurations before
resubmitting. Matching response IDs are included in errors where available.
Live configuration creation remains pending.

## Read configurations and history

```python
from mtn_cloud import MtnCloudClient

with MtnCloudClient() as cloud:
    for backup in cloud.backups.list_all():
        print(backup.id, backup.name, backup.last_status)
        results = cloud.backups.list_all_results(backup.id, page_size=50)
        for result in results:
            print(result.id, result.status, result.start_date, result.end_date)

    for job in cloud.backups.list_all_jobs(page_size=50):
        print(job.id, job.name, job.cron_expression)
```

`list_results()` and `list_jobs()` remain single-page operations. For explicit
page control, use `list_results_page(backup_id, limit=50, offset=0)` and
`list_jobs_page(limit=50, offset=0)`. Both return typed `Page` objects containing
`items`, `offset`, `limit` and `total`.

Result history now uses the documented global `GET /backups/results` with
`backupId` as a query filter. This corrects the earlier nested
`/backups/{id}/results` assumption in the modern service; public method names
are preserved, and omitting `backup_id` reads the global history. Legacy
resource managers retain their existing behavior.

`get_result(result_id, backup_id=...)` requires an explicit matching backup
reference. The upstream nested `backup: {id, name}` is normalized into the
existing `backup_id`/`backup_name` fields; conflicting flat/nested IDs fail.
`Backup.backup_type` accepts both legacy strings and a typed reference. CLI
output projects a reference to its code to retain scalar output.

All-page methods use the existing collection adapter and propagate API failures
instead of returning a partial history after an error. Pagination is not a
transactional snapshot; records can change during traversal. Provider support
for result offsets and metadata interpretation still needs live verification.
An explicitly mismatched `backupId` in a result fails parent validation;
missing parent metadata is accepted without claiming ownership is verified.

## Read-only CLI

```bash
mtncloud backups list --name nightly -o json
mtncloud backups describe nightly
mtncloud backups jobs -o json
mtncloud backups results 42 -o json
mtncloud inventory --only instances,backups -o json
```

Configuration names are matched exactly by `describe` across all pages.
`list --name` uses the API's phrase search. Missing names exit 4 and ambiguous
names exit 5. The SDK also exposes `cloud.backups.get_by_name(name)` with typed
lookup errors.

Jobs and results use `mtncloud.list/v1` envelopes with resource names
`backup-jobs` and `backup-results`. Result output additionally includes a
top-level `backup_id`: the requested configuration ID, not fabricated parent
metadata on result items. Results require a positive numeric ID and preserve
provider status strings. JSON and table outputs exclude raw error messages,
result configuration and nested provider metadata.

Group/zone scope is unsupported and fails with exit code 2 before requests.
Configuration inventory is opt-in through `--only backups`; jobs and results
are not inventory sections. Default inventory remains instances, networks
and routers. Normal errors preserve exit codes and operation metadata while
using generic messages. Debug traces may contain original provider details.

There are no CLI execute, delete, or restore commands in this increment.

## Submit executions deliberately

`execute(backup_id)` and `execute_job(job_id)` perform POST requests and return
the provider's submission object. They are never automatically retried. An
explicit `success: true` is required; missing, malformed or failed acknowledgements
raise `MtnCloudError`. An accepted response does
not establish that backup data was created, is usable, or can be restored.
Status strings remain provider values until lifecycle transitions are verified.
The SDK does not introduce completion waiters based on guessed statuses.

`delete(backup_id)` targets a backup configuration and requires explicit
boolean acknowledgement. Its effect on schedules, retained artifacts and provider
data must be established before using it in recovery automation.

Provider execution responses, result configuration and error details may
contain sensitive data; the example prints only selected operational fields.

## Restore submissions and history

`list_restores`, `list_restores_page` and `list_all_restores` read
`GET /backups/restores`, optionally filtered by `backup_id` and
`backup_result_id`. Explicit conflicting parent IDs are rejected; omitted
references remain unknown. `get_restore(id, backup_id=..., backup_result_id=...)`
requires explicit matches for supplied parent IDs.

```python
# DESTRUCTIVE: restores the result's original instance. Use a disposable VM.
with MtnCloudClient() as cloud:
    submitted = cloud.backups.restore_existing(77, backup_id=42, instance_id=100)
    record = cloud.backups.get_restore(submitted.id, backup_id=42, backup_result_id=77)
    print(record.id, record.status)
```

Before the POST, the SDK retrieves result detail and requires matching backup
and original instance IDs. The returned submission must explicitly identify
the requested result, backup and instance, and report `restoreToNew: false`.
These checks do not make the read/write sequence atomic. A mismatch after
submission raises an error with reconciliation IDs, not a claim that nothing
was restored. Writes are never automatically retried.

Restore-to-new instance configuration and automatic result/restore waiters
remain pending. Provider status strings are preserved; no completion policy
is inferred from HTTP acknowledgement, catalog flags, a percentage or VM state.
The restore write adapter follows upstream examples and has mocked regression
coverage; its MTN submission and completion behavior remain unverified.

## Verification status

Mocked tests cover pagination, failed envelopes, parent references, invalid
arguments, error propagation, and single-attempt mutations. Shared collection
and detail adapters reject explicit failed envelopes before parsing. Page
metadata retains a reported zero total and uses request values when offset or
limit metadata is absent.

The discovery suite uses only GET requests:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 uv run pytest \
  tests/integration/test_live_backups.py -q -x --tb=short
```

They verify existing configuration/job details, result items and offset
pagination when the tenant has enough records. Missing test data skips the
corresponding checks; permission and connection errors fail the run. No live
execution, deletion or restore is performed.

For the non-persisting validation POST, opt in separately:

```bash
MTN_CLOUD_RUN_LIVE_TESTS=1 MTN_CLOUD_RUN_BACKUP_PREFLIGHT=1 \
MTN_CLOUD_TEST_INSTANCE_ID=100 MTN_CLOUD_TEST_CONTAINER_ID=200 \
MTN_CLOUD_TEST_BACKUP_TYPE_CODE=openstackSnapshot \
  uv run pytest tests/integration/test_live_backup_preflight.py -q -x --tb=short
```

The combined suites passed 10 checks and skipped 8 on 2026-11-06. Catalog
detail/code filtering/pagination, configuration/job/result/restore collection
envelopes, CLI reads and non-persisting validation pass. Configuration, job,
result and restore item checks remain unverified because those collections
are empty. The validation check uses unique names and verifies that no matching
configuration or job is persisted. A projected live fixture retains response
shape with resource IDs and names replaced; see `tests/fixtures/README.md`.

The [resumable recovery runner](backup-recovery-experiment.md) now implements
the guarded experiment, source-bound result/job deletion and manual console
checkpoints. Workload IDs and job membership/schedule metadata are typed;
unknown or scheduled jobs cannot proceed. Its GET-only plan and creation
submission pass live; disposable VM 4763 is provisioning. Hash checkpoints,
backup/restore and provider reclamation still need completion of that experiment.

The recovery test uses its own disposable VM: write and record a
unique test marker/hash, complete a backup, overwrite the marker, restore,
then read and compare the original hash. The development host cannot reach
private VM addresses; guest verification needs a floating IP, bastion/VPN,
or a manual MTN web-console checkpoint. No existing VM is modified to work
around that missing test path. VM `running` and backup job success do not
establish recovered data integrity. Mutation tests must retain the separate
`MTN_CLOUD_ALLOW_MUTATIONS=1` guard and cleanup their disposable resources.

`delete_result(result_id, backup_id=...)` verifies the result's source before
submitting `DELETE /backups/results/{id}`. `delete_job(job_id)` explicitly
targets a job ID; the runner additionally verifies its generated name and empty
membership before using it. Both require boolean acknowledgement and perform
no automatic retries. No cascade flags are inferred. Retention and provider
storage reclamation effects remain unverified until checked independently.

Contract sources are HPE's pinned OpenAPI revision
[cec1593](https://github.com/HewlettPackard/morpheus-openapi/tree/cec1593e56d04d0515ffa904b1da9f7c56e9f007):
[types](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40backups%40types.yaml),
[validation](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40backups%40create.yaml),
[creation](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40backups.yaml),
[results](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40backups%40results.yaml)
and [restores](https://github.com/HewlettPackard/morpheus-openapi/blob/cec1593e56d04d0515ffa904b1da9f7c56e9f007/paths/api%40backups%40restores.yaml).
Upstream contracts do not establish MTN permissions or successful recovery.
