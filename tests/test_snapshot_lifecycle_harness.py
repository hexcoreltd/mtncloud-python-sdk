"""Local regressions for the guarded live harness; no network requests."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mtn_cloud.models import Process
from mtn_cloud.modern_exceptions import MtnCloudError
from tests.integration import test_live_snapshot_lifecycle as lifecycle

START = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return START


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(elapsed=0.0)

    def sleep(seconds: float) -> None:
        state.elapsed += seconds

    monkeypatch.setattr(
        lifecycle, "time", SimpleNamespace(monotonic=lambda: state.elapsed, sleep=sleep)
    )
    monkeypatch.setattr(lifecycle, "datetime", FrozenDateTime)
    return state


def process(**overrides: Any) -> Process:
    return Process.model_validate(
        {
            "id": 902,
            "instanceId": 100,
            "processType": {"code": "verified-restore"},
            "startDate": START,
            "status": "running",
            **overrides,
        }
    )


@pytest.fixture
def client() -> Mock:
    client = Mock()
    client.instances.revert_snapshot.return_value = True
    return client


def test_restore_requires_new_process_then_completion_before_vm_readiness(
    client: Mock, clock: SimpleNamespace
) -> None:
    old = process(id=901)
    client.processes.list.side_effect = [[old], [old], [old, process()]]
    lifecycle._restore_and_wait(client, 100, 81, "verified-restore", timeout=30, interval=5)
    client.processes.wait_for_status.assert_called_once_with(
        902, "complete", instance_id=100, failure_statuses={"failed"}, timeout=25, poll_interval=5
    )
    calls = [call[0] for call in client.mock_calls]
    assert calls.index("instances.revert_snapshot") < calls.index("processes.wait_for_status")
    assert calls.index("processes.wait_for_status") < calls.index("instances.wait_until_running")
    assert clock.elapsed == 5


@pytest.mark.parametrize(
    "overrides",
    [
        {"instanceId": 999},
        {"instanceId": None},
        {"processType": {"code": "create-snapshot"}},
        {"processType": None},
        {"startDate": None},
        {"startDate": START.replace(tzinfo=None)},
        {"startDate": START - timedelta(seconds=1)},
    ],
)
def test_restore_rejects_unrelated_or_unverifiable_history(
    client: Mock, clock: SimpleNamespace, overrides: dict[str, Any]
) -> None:
    client.processes.list.side_effect = [[], [process(**overrides)], [process(**overrides)]]
    with pytest.raises(pytest.fail.Exception, match="fresh restore process"):
        lifecycle._restore_and_wait(client, 100, 81, "verified-restore", timeout=6, interval=5)
    client.processes.wait_for_status.assert_not_called()
    client.instances.wait_until_running.assert_not_called()
    assert clock.elapsed == 6


def test_existing_complete_process_cannot_verify_a_new_restore(
    client: Mock, clock: SimpleNamespace
) -> None:
    client.processes.list.return_value = [process(status="complete")]
    with pytest.raises(pytest.fail.Exception, match="fresh restore process"):
        lifecycle._restore_and_wait(client, 100, 81, "verified-restore", timeout=5, interval=5)
    client.instances.wait_until_running.assert_not_called()
    client.processes.wait_for_status.assert_not_called()


def test_ambiguous_restore_history_fails_closed(client: Mock, clock: SimpleNamespace) -> None:
    client.processes.list.side_effect = [[], [process(), process(id=903)]]
    with pytest.raises(pytest.fail.Exception, match="Ambiguous"):
        lifecycle._restore_and_wait(client, 100, 81, "verified-restore")
    client.processes.wait_for_status.assert_not_called()


def test_failed_restore_never_checks_vm_readiness(client: Mock, clock: SimpleNamespace) -> None:
    client.processes.list.side_effect = [[], [process()]]
    client.processes.wait_for_status.side_effect = MtnCloudError("failed restore")
    with pytest.raises(MtnCloudError, match="failed restore"):
        lifecycle._restore_and_wait(client, 100, 81, "verified-restore")
    client.instances.wait_until_running.assert_not_called()


@pytest.fixture
def configured_client(client: Mock, monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(lifecycle, "_selectors", lambda: {"layout": 327, "type_code": "example"})
    monkeypatch.setattr(lifecycle, "uuid4", lambda: SimpleNamespace(hex="uniquetest"))
    monkeypatch.setenv("MTN_CLOUD_TEST_RESTORE_PROCESS_TYPE", "verified-restore")
    client.instance_types.get_by_code.return_value = SimpleNamespace(id=104)
    client.instance_types.get_layout.return_value = SimpleNamespace(
        provision_type=SimpleNamespace(has_snapshots=True)
    )
    client.instances.provision.return_value = SimpleNamespace(id=100)
    client.instances.list.return_value = []
    snapshot = SimpleNamespace(id=81, name="sdk-snapshot-uniquetest")
    client.instances.list_snapshots.return_value = [snapshot]
    client.instances.get_snapshot_by_name.return_value = snapshot
    client.snapshots.get.return_value = snapshot
    client.instances.create_snapshot.return_value = SimpleNamespace(
        instance_id=100, process_ids=[901]
    )
    client.processes.wait_for_status.return_value = process(id=901, status="complete")
    return client


def test_missing_verified_restore_type_fails_before_provisioning(
    configured_client: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MTN_CLOUD_TEST_RESTORE_PROCESS_TYPE")
    with pytest.raises(pytest.fail.Exception, match="RESTORE_PROCESS_TYPE"):
        lifecycle.test_live_snapshot_process_restore_delete(configured_client)
    configured_client.instances.provision.assert_not_called()


@pytest.mark.parametrize(
    "metadata", [None, SimpleNamespace(has_snapshots=None), SimpleNamespace(has_snapshots=False)]
)
def test_unknown_or_negative_capability_skips_before_provisioning(
    configured_client: Mock, metadata: Any
) -> None:
    configured_client.instance_types.get_layout.return_value.provision_type = metadata
    with pytest.raises(pytest.skip.Exception):
        lifecycle.test_live_snapshot_process_restore_delete(configured_client)
    configured_client.instances.provision.assert_not_called()


@pytest.mark.parametrize("error", [MtnCloudError("unverified restore"), KeyboardInterrupt()])
def test_uncertain_restore_preserves_snapshot_and_attempts_vm_cleanup(
    configured_client: Mock, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    monkeypatch.setattr(lifecycle, "_restore_and_wait", Mock(side_effect=error))
    with pytest.raises(type(error)):
        lifecycle.test_live_snapshot_process_restore_delete(configured_client)
    configured_client.instances.delete_snapshot.assert_not_called()
    configured_client.snapshots.delete.assert_not_called()
    configured_client.instances.delete.assert_called_once_with(100, force=True)
    configured_client.instances.wait_until_deleted.assert_called_once()


def test_empty_creation_process_ids_never_reach_restore(configured_client: Mock) -> None:
    configured_client.instances.create_snapshot.return_value.process_ids = []
    with pytest.raises(AssertionError, match="No creation process IDs"):
        lifecycle.test_live_snapshot_process_restore_delete(configured_client)
    configured_client.instances.revert_snapshot.assert_not_called()
    configured_client.instances.delete.assert_called_once_with(100, force=True)


def test_snapshot_deletion_follows_restore_completion(
    configured_client: Mock, clock: SimpleNamespace
) -> None:
    client = configured_client
    snapshot = client.instances.get_snapshot_by_name.return_value
    client.processes.list.side_effect = [[], [process()]]
    client.processes.wait_for_status.side_effect = [
        process(id=901, status="complete"),
        process(status="complete"),
    ]
    deleted = False

    def delete_snapshot(instance_id: int, snapshot_id: int) -> bool:
        nonlocal deleted
        assert client.processes.wait_for_status.call_count == 2
        assert client.processes.wait_for_status.call_args.args == (902, "complete")
        deleted = True
        return True

    client.instances.delete_snapshot.side_effect = delete_snapshot
    client.instances.list_snapshots.side_effect = lambda _: [] if deleted else [snapshot]
    lifecycle.test_live_snapshot_process_restore_delete(client)
    client.instances.delete_snapshot.assert_called_once_with(100, 81)
    client.instances.delete.assert_called_once_with(100, force=True)
    client.instances.wait_until_deleted.assert_called_once()


def test_failed_snapshot_cleanup_still_attempts_vm_cleanup(configured_client: Mock) -> None:
    configured_client.instances.create_snapshot.return_value.process_ids = []
    configured_client.snapshots.delete.side_effect = MtnCloudError("cleanup failed")
    with pytest.raises(MtnCloudError, match="cleanup failed"):
        lifecycle.test_live_snapshot_process_restore_delete(configured_client)
    configured_client.instances.delete.assert_called_once_with(100, force=True)
    configured_client.instances.wait_until_deleted.assert_called_once()
