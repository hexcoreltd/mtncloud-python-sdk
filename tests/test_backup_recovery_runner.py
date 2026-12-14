"""Recovery-runner state transitions and failure safety, with mocked cloud access."""

import json
import os
import shlex
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from mtn_cloud import ClientSettings
from mtn_cloud.models import (
    Backup,
    BackupJob,
    BackupRestore,
    BackupResult,
    BackupValidation,
    Instance,
    User,
)
from mtn_cloud.modern_exceptions import MtnCloudError, NotFoundError
from tools import backup_recovery as recovery

NOW = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


@pytest.fixture
def state() -> recovery.RecoveryState:
    return recovery.RecoveryState(
        phase="planned",
        run_id="a" * 32,
        api_url="https://example.test/api",
        user_id=1,
        account_id=2,
        cloud_name="test-cloud",
        placement=recovery.Placement(
            group=3,
            zone=4,
            plan=5,
            layout=6,
            network_id=7,
            resource_pool="pool-8",
            type_code="test-image",
        ),
    )


@pytest.fixture
def store(tmp_path: Path, state: recovery.RecoveryState) -> recovery.StateStore:
    result = recovery.StateStore(tmp_path / "state.json")
    result.save(state)
    return result


@pytest.fixture
def client(state: recovery.RecoveryState) -> Mock:
    client = Mock()
    client.settings = ClientSettings(
        _env_file=None, base_url="https://example.test", token="unit-secret"
    )
    client.whoami.return_value = User(id=1, username="test-user", accountId=2)
    client.instances.provision.return_value = {
        "cloud": "test-cloud",
        "group_id": 3,
        "zone_id": 4,
        "layout": 6,
        "plan": 5,
        "resource_pool_id": "pool-8",
        "type": "test-image",
    }
    instance = Instance.model_validate(
        {
            "id": 100,
            "name": state.instance_name,
            "description": f"SDK recovery {state.run_id}",
            "status": "running",
            "cloud": {"id": 4},
            "group": {"id": 3},
            "containers": [300],
        }
    )
    client.instances.get.return_value = instance
    client.instances.create.return_value = instance
    backup = Backup.model_validate(
        {
            "id": 200,
            "name": state.backup_name,
            "instance": {"id": 100},
            "containerId": 300,
            "job": {"id": 400},
        }
    )
    client.backups.get.return_value = backup
    client.backups.create.return_value = backup
    client.backups.get_job.return_value = BackupJob(
        id=400, name=state.job_name, backups=[{"id": 200}], schedule=None, cronExpression=None
    )
    client.backups.validate_create.return_value = BackupValidation.model_validate(
        {
            "success": True,
            "backupSettings": {
                "defaultBackupSchedule": None,
                "defaultSyntheticFullBackupsEnabled": False,
            },
        }
    )
    client.backups.list_all_results.return_value = []
    client.backups.get_result.return_value = backup_result()
    client.backups.list_all_restores.return_value = []
    return client


@pytest.fixture
def runner(
    client: Mock,
    store: recovery.StateStore,
    state: recovery.RecoveryState,
    monkeypatch: pytest.MonkeyPatch,
) -> recovery.RecoveryRunner:
    monkeypatch.setenv("MTN_CLOUD_RUN_LIVE_TESTS", "1")
    monkeypatch.setenv("MTN_CLOUD_ALLOW_MUTATIONS", "1")
    monkeypatch.setattr(recovery, "datetime", FrozenDateTime)
    return recovery.RecoveryRunner(client, store, state)


def identified(state: recovery.RecoveryState, phase: recovery.Phase) -> None:
    state.instance_id, state.container_id, state.backup_id, state.job_id = 100, 300, 200, 400
    state.phase = phase
    state.console_evidence["original"] = state.digest("original")
    state.backup_requested_at = NOW
    if phase == "original_confirmed":
        state.backup_id = state.job_id = None
    if phase in {
        "awaiting_overwrite",
        "overwrite_confirmed",
        "restore_pending",
        "restore_submitted",
        "awaiting_recovered",
        "verified",
    }:
        state.result_id = 500
        state.backup_success_status = "provider-success"
    if phase in {
        "overwrite_confirmed",
        "restore_pending",
        "restore_submitted",
        "awaiting_recovered",
        "verified",
    }:
        state.console_evidence["overwrite"] = state.digest("overwritten")
        state.restore_requested_at = NOW
    if phase in {"restore_submitted", "awaiting_recovered", "verified"}:
        state.restore_id = 600
        state.restore_success_status = "provider-success"
    if phase == "verified":
        state.recovery_verified = True
        state.console_evidence["recovered"] = state.digest("original")


def backup_result(**overrides) -> BackupResult:
    return BackupResult.model_validate(
        {
            "id": 500,
            "backup": {"id": 200},
            "instanceId": 100,
            "containerId": 300,
            "startDate": NOW,
            "endDate": NOW + timedelta(seconds=1),
            "status": "provider-success",
            **overrides,
        }
    )


def restore_record(**overrides) -> BackupRestore:
    return BackupRestore.model_validate(
        {
            "id": 600,
            "backupId": 200,
            "backupResultId": 500,
            "instance": {"id": 100},
            "restoreToNew": False,
            "status": "provider-success",
            "startDate": NOW,
            "endDate": NOW + timedelta(seconds=1),
            **overrides,
        }
    )


def test_state_is_atomic_private_and_rejects_credential_fields(
    store: recovery.StateStore, state: recovery.RecoveryState
) -> None:
    assert store.load().run_id == state.run_id
    assert os.stat(store.path).st_mode & 0o077 == 0
    assert "unit-secret" not in store.path.read_text()
    content = json.loads(store.path.read_text())
    content["token"] = "unit-secret"
    store.path.write_text(json.dumps(content))
    with pytest.raises(recovery.RecoveryError, match="Invalid recovery state") as raised:
        store.load()
    assert "unit-secret" not in str(raised.value)


def test_command_lock_prevents_concurrent_writes(store: recovery.StateStore) -> None:
    with store.locked():
        with pytest.raises(recovery.RecoveryError, match="lock"):
            with store.locked():
                pytest.fail("Lock must not be acquired twice")
    assert not store.path.with_name("state.json.lock").exists()


def test_existing_state_is_never_reinitialized(
    client: Mock,
    store: recovery.StateStore,
    state: recovery.RecoveryState,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MTN_CLOUD_RUN_LIVE_TESTS", "1")
    with pytest.raises(recovery.RecoveryError, match="already exists"):
        recovery.initialize(client, store, state.placement)
    client.instances.provision.assert_not_called()


def test_init_is_read_only_and_saves_only_resolved_placement(
    client: Mock, tmp_path: Path, state: recovery.RecoveryState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MTN_CLOUD_RUN_LIVE_TESTS", "1")
    store = recovery.StateStore(tmp_path / "new.json")
    result = recovery.initialize(client, store, state.placement)
    assert result.phase == "planned" and result.instance_id is None
    assert client.instances.provision.call_args.kwargs["dry_run"] is True
    client.instances.create.assert_not_called()
    assert "unit-secret" not in store.path.read_text()


@pytest.mark.parametrize("method", ["provision", "submit_backup", "submit_restore", "cleanup"])
def test_mutations_require_guard_before_any_cloud_calls(
    runner: recovery.RecoveryRunner, client: Mock, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    monkeypatch.delenv("MTN_CLOUD_ALLOW_MUTATIONS")
    with pytest.raises(recovery.RecoveryError, match="ALLOW_MUTATIONS"):
        getattr(runner, method)()
    assert not client.mock_calls


@pytest.mark.parametrize(
    "field,value", [("api_url", "https://other.test/api"), ("user_id", 9), ("account_id", 9)]
)
def test_cross_account_or_host_state_never_mutates(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock, field: str, value
) -> None:
    setattr(state, field, value)
    with pytest.raises(recovery.RecoveryError, match="different API"):
        runner.provision()
    client.instances.create.assert_not_called()


def test_timeout_persists_intent_and_resume_never_repeats_provision(
    runner: recovery.RecoveryRunner, store: recovery.StateStore, client: Mock
) -> None:
    client.instances.create.side_effect = MtnCloudError("uncertain delivery")
    with pytest.raises(MtnCloudError):
        runner.provision()
    persisted = store.load()
    assert persisted.phase == "provision_pending" and persisted.pending_write == "provision"
    resumed = recovery.RecoveryRunner(client, store, persisted)
    with pytest.raises(recovery.RecoveryError, match="phase"):
        resumed.provision()
    assert client.instances.create.call_count == 1
    client.instances.list_all.return_value = [client.instances.get.return_value]
    resumed.reconcile()
    assert store.load().instance_id == 100 and store.load().pending_write is None
    assert client.instances.create.call_count == 1


def test_readiness_requires_explicit_single_workload_and_console_hash(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, store: recovery.StateStore
) -> None:
    runner.provision()
    runner.observe()
    assert store.load().phase == "awaiting_original"
    assert state.container_id == 300
    with pytest.raises(recovery.RecoveryError, match="hash"):
        runner.confirm("original", state.digest("overwritten"))
    assert not state.console_evidence
    runner.confirm("original", state.digest("original"))
    assert store.load().phase == "original_confirmed"


@pytest.mark.parametrize("containers", [[], [300, 301]])
def test_missing_or_multiple_workloads_do_not_advance(
    runner: recovery.RecoveryRunner, client: Mock, state: recovery.RecoveryState, containers
) -> None:
    runner.provision()
    client.instances.get.return_value.containers = containers
    with pytest.raises(recovery.RecoveryError, match="one explicit workload"):
        runner.observe()
    assert state.phase == "instance_created"


def test_foreign_instance_is_never_used_for_backup_or_cleanup(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "original_confirmed")
    client.instances.get.return_value.name = "production-vm"
    with pytest.raises(recovery.RecoveryError, match="ownership"):
        runner.submit_backup()
    client.backups.create.assert_not_called()
    client.instances.delete.assert_not_called()


def test_backup_create_timeout_is_reconciled_without_replay(
    runner: recovery.RecoveryRunner,
    state: recovery.RecoveryState,
    store: recovery.StateStore,
    client: Mock,
) -> None:
    identified(state, "original_confirmed")
    client.backups.create.side_effect = MtnCloudError("uncertain")
    with pytest.raises(MtnCloudError):
        runner.submit_backup()
    assert store.load().pending_write == "config"
    with pytest.raises(recovery.RecoveryError):
        runner.submit_backup()
    client.backups.list_all.return_value = [client.backups.get.return_value]
    runner.reconcile()
    assert state.phase == "configured" and state.job_id == 400
    runner.submit_backup()
    client.backups.create.assert_called_once()
    client.backups.execute.assert_called_once_with(200)


def test_backup_execution_timeout_is_never_automatically_resubmitted(
    runner: recovery.RecoveryRunner,
    state: recovery.RecoveryState,
    store: recovery.StateStore,
    client: Mock,
) -> None:
    identified(state, "configured")
    client.backups.execute.side_effect = MtnCloudError("uncertain")
    with pytest.raises(MtnCloudError):
        runner.submit_backup()
    assert store.load().pending_write == "backup"
    with pytest.raises(recovery.RecoveryError):
        runner.submit_backup()
    client.backups.execute.assert_called_once()


@pytest.mark.parametrize(
    "overrides",
    [
        {"instanceId": 101},
        {"containerId": 301},
        {"startDate": None},
        {"startDate": NOW.replace(tzinfo=None)},
        {"startDate": NOW - timedelta(seconds=1)},
        {"backup": {"id": 201}},
    ],
)
def test_old_unscoped_or_unrelated_result_cannot_unlock_restore(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock, overrides
) -> None:
    identified(state, "backup_submitted")
    state.backup_requested_at = NOW
    client.backups.list_all_results.return_value = [backup_result(**overrides)]
    client.backups.get_result.return_value = backup_result(**overrides)
    runner.observe(success_status="provider-success")
    assert state.phase == "backup_submitted" and state.result_id is None


def test_result_requires_explicit_status_label_and_end_time(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "backup_submitted")
    state.backup_requested_at = NOW
    client.backups.list_all_results.return_value = [backup_result()]
    client.backups.get_result.return_value = backup_result(endDate=None)
    runner.observe(success_status="provider-success")
    assert state.phase == "backup_submitted"
    client.backups.get_result.return_value = backup_result()
    runner.observe()
    assert state.phase == "backup_submitted"
    runner.observe(success_status="provider-success")
    assert state.phase == "awaiting_overwrite"
    with pytest.raises(recovery.RecoveryError):
        runner.submit_restore()
    runner.confirm("overwrite", state.digest("overwritten"))
    assert state.phase == "overwrite_confirmed"


def test_restore_timeout_reconciles_one_fresh_owned_record(
    runner: recovery.RecoveryRunner,
    state: recovery.RecoveryState,
    client: Mock,
    store: recovery.StateStore,
) -> None:
    identified(state, "overwrite_confirmed")
    state.result_id = 500
    client.backups.restore_existing.side_effect = MtnCloudError("uncertain")
    with pytest.raises(MtnCloudError):
        runner.submit_restore()
    assert store.load().pending_write == "restore"
    with pytest.raises(recovery.RecoveryError):
        runner.submit_restore()
    client.backups.list_all_restores.return_value = [restore_record()]
    client.backups.get_restore.return_value = restore_record()
    runner.observe(success_status="provider-success")
    assert state.phase == "awaiting_recovered" and state.restore_id == 600
    assert not state.recovery_verified
    runner.confirm("recovered", state.digest("original"))
    assert state.recovery_verified and state.phase == "verified"
    client.backups.restore_existing.assert_called_once()


def test_reading_recovered_hash_never_outputs_a_write_command(
    state: recovery.RecoveryState,
) -> None:
    state.phase = "awaiting_recovered"
    document = recovery.summary(state)
    assert document["console_commands"] == [f"sha256sum {state.marker_path}"]
    assert ">" not in document["console_commands"][0]


def configure_cleanup(client: Mock, state: recovery.RecoveryState) -> None:
    identified(state, "verified")
    client.backups.get.side_effect = [client.backups.get.return_value, NotFoundError("gone")]
    client.backups.list_all_results.side_effect = [[backup_result()], []]
    client.backups.get_result.side_effect = [backup_result(), NotFoundError("gone")]
    client.backups.get_job.side_effect = [
        BackupJob(id=400, name=state.job_name, backups=[]),
        NotFoundError("gone"),
    ]


def test_cleanup_verifies_api_absence_but_not_provider_artifacts(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    configure_cleanup(client, state)
    runner.cleanup()
    assert state.phase == "api_cleaned" and not state.artifact_cleanup_verified
    client.backups.delete_result.assert_called_once_with(500, backup_id=200)
    client.backups.delete_job.assert_called_once_with(400)
    client.instances.delete.assert_called_once_with(100, force=True)
    runner.confirm_artifacts()
    assert state.phase == "cleaned" and state.artifact_cleanup_verified


def test_failed_artifact_cleanup_still_attempts_vm_cleanup(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "verified")
    client.backups.list_all_results.return_value = [backup_result()]
    client.backups.delete_result.side_effect = MtnCloudError("unit-secret")
    with pytest.raises(recovery.RecoveryError, match="incomplete"):
        runner.cleanup()
    client.instances.delete.assert_called_once_with(100, force=True)
    assert state.phase == "cleaning" and not state.artifact_cleanup_verified
    assert "unit-secret" not in runner.store.path.read_text()


def test_delete_result_404_does_not_mean_backup_absent(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "verified")
    client.backups.list_all_results.return_value = [backup_result()]
    client.backups.delete_result.side_effect = NotFoundError("missing")
    client.backups.get_result.return_value = backup_result()
    with pytest.raises(recovery.RecoveryError):
        runner.cleanup()
    assert state.phase == "cleaning" and any(
        item.startswith("backup:") for item in state.cleanup_errors
    )
    client.instances.delete.assert_called_once()


def test_unresolved_submission_survives_cleanup_retries(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    state.phase = "restore_pending"
    state.pending_write = "restore"
    for _ in range(2):
        with pytest.raises(recovery.RecoveryError):
            runner.cleanup()
    assert state.phase == "restore_pending" and state.pending_write == "restore"
    client.instances.delete.assert_not_called()


@pytest.mark.parametrize(
    "containers,expected",
    [
        ([300], [300]),
        ([{"id": 300, "name": "workload", "config": {"password": "unit-secret"}}], [300]),
        ([], []),
    ],
)
def test_instance_workload_references_are_typed_and_projected(containers, expected) -> None:
    instance = Instance.model_validate({"id": 100, "containers": containers})
    assert instance.container_ids == expected
    assert "unit-secret" not in str(instance.model_dump())


def test_job_id_is_durable_when_ownership_inspection_fails(
    runner: recovery.RecoveryRunner,
    state: recovery.RecoveryState,
    client: Mock,
    store: recovery.StateStore,
) -> None:
    identified(state, "original_confirmed")
    client.backups.get_job.side_effect = MtnCloudError("denied")
    with pytest.raises(MtnCloudError):
        runner.submit_backup()
    saved = store.load()
    assert saved.job_id == 400 and saved.job_discovery_pending
    assert saved.phase == "config_pending"
    client.backups.execute.assert_not_called()


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"schedule": {"id": 9}, "cronExpression": None},
        {"schedule": None, "cronExpression": "0 0 * * *"},
    ],
)
def test_scheduled_or_unknown_job_never_starts_backup(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock, metadata
) -> None:
    identified(state, "configured")
    client.backups.get_job.return_value = BackupJob(
        id=400, name=state.job_name, backups=[{"id": 200}], **metadata
    )
    with pytest.raises(recovery.RecoveryError, match="schedule"):
        runner.submit_backup()
    client.backups.execute.assert_not_called()


def test_unknown_account_schedule_prevents_creation(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "original_confirmed")
    client.backups.validate_create.return_value = BackupValidation(success=True)
    with pytest.raises(recovery.RecoveryError, match="unscheduled"):
        runner.submit_backup()
    client.backups.create.assert_not_called()


def test_sparse_result_listing_uses_detail_evidence(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "backup_submitted")
    client.backups.list_all_results.return_value = [BackupResult(id=500)]
    client.backups.get_result.return_value = backup_result()
    runner.observe(success_status="provider-success")
    assert state.phase == "awaiting_overwrite" and state.result_id == 500


@pytest.mark.parametrize(
    "change",
    [
        {"phase": None},
        {"phase": "planned", "instance_id": 100},
        {"phase": "awaiting_recovered", "instance_id": 100, "container_id": 300},
    ],
)
def test_incomplete_or_reset_state_cannot_bypass_checkpoints(
    store: recovery.StateStore, change
) -> None:
    document = json.loads(store.path.read_text())
    document.update(change)
    if document["phase"] is None:
        document.pop("phase")
    store.path.write_text(json.dumps(document))
    with pytest.raises(recovery.RecoveryError, match="Invalid recovery state"):
        store.load()


@pytest.mark.parametrize(
    "phase,kind", [("awaiting_original", "original"), ("awaiting_overwrite", "overwritten")]
)
def test_console_shell_commands_produce_the_exact_marker_hash(
    state: recovery.RecoveryState, tmp_path: Path, phase, kind
) -> None:
    state.phase = phase
    target = tmp_path / "marker with spaces.txt"
    commands = recovery.summary(state)["console_commands"]
    script = "\n".join([commands[0], commands[-1]]).replace(
        state.marker_path, shlex.quote(str(target))
    )
    result = subprocess.run(["sh", "-eu", "-c", script], capture_output=True, text=True, check=True)
    assert target.read_text() == state.marker(kind)
    assert result.stdout.split()[0] == state.digest(kind)


def test_empty_result_listing_cannot_hide_a_recorded_result(
    runner: recovery.RecoveryRunner, state: recovery.RecoveryState, client: Mock
) -> None:
    identified(state, "verified")
    client.backups.list_all_results.return_value = []
    client.backups.get_result.return_value = backup_result()
    with pytest.raises(recovery.RecoveryError, match="incomplete"):
        runner.cleanup()
    assert state.phase == "cleaning" and state.cleanup_result_ids == [500]
    client.backups.delete_result.assert_called_once_with(500, backup_id=200)


def test_failed_backup_read_retains_job_discovery_across_resume(
    runner: recovery.RecoveryRunner,
    state: recovery.RecoveryState,
    client: Mock,
    store: recovery.StateStore,
) -> None:
    identified(state, "original_confirmed")
    backup = client.backups.get.return_value
    client.backups.get.side_effect = [MtnCloudError("read failed"), backup, NotFoundError("gone")]
    with pytest.raises(MtnCloudError):
        runner.submit_backup()
    saved = store.load()
    assert saved.backup_id == 200 and saved.job_discovery_pending
    client.backups.list_all_jobs.return_value = [BackupJob(id=400, name=state.job_name)]
    client.backups.get_job.side_effect = [
        BackupJob(id=400, name=state.job_name, backups=[]),
        NotFoundError("gone"),
    ]
    resumed = recovery.RecoveryRunner(client, store, saved)
    resumed.cleanup()
    assert resumed.state.phase == "api_cleaned" and not resumed.state.job_discovery_pending
    client.backups.delete_job.assert_called_once_with(400)
