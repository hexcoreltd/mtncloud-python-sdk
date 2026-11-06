"""Backup capability, validation and recovery adapter regressions."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from mtn_cloud import ClientSettings, MtnCloudClient
from mtn_cloud.models import BackupInstanceCreate, BackupRestore, BackupResult, BackupType
from mtn_cloud.modern_exceptions import MtnCloudError, ServerError
from mtn_cloud.transport import HttpResponse


@pytest.fixture
def transport() -> Mock:
    return Mock()


@pytest.fixture
def client(transport: Mock) -> MtnCloudClient:
    return MtnCloudClient(
        settings=ClientSettings(_env_file=None, token="unit-test", max_retries=0),
        transport=transport,
    )


@pytest.fixture
def request_model() -> BackupInstanceCreate:
    return BackupInstanceCreate(
        name="sdk-test", instance_id=100, container_id=200, backup_type="openstackSnapshot"
    )


def response(body: Any) -> HttpResponse:
    return HttpResponse(200, {}, body)


def validation(**overrides: Any) -> dict[str, Any]:
    return {
        "success": True,
        "errors": {},
        "instance": {"id": 100},
        "containers": [{"id": 200}],
        "backup": {"instanceId": 100, "containerId": 200},
        "backupTypes": [{"code": "openstackSnapshot", "name": "OpenStack Snapshot"}],
        **overrides,
    }


def result(**overrides: Any) -> dict[str, Any]:
    return {"id": 77, "backup": {"id": 7, "name": "sdk-test"}, "instanceId": 100, **overrides}


def restore(**overrides: Any) -> dict[str, Any]:
    return {
        "id": 88,
        "backupId": 7,
        "backupResultId": 77,
        "instance": {"id": 100},
        "restoreToNew": False,
        "status": "QUEUED",
        **overrides,
    }


def test_catalog_pagination_preserves_false_and_unknown_flags(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.side_effect = [
        response(
            {
                "backupTypes": [
                    {
                        "id": 27,
                        "code": "openstackSnapshot",
                        "active": False,
                        "restoreExistingEnabled": False,
                    }
                ],
                "meta": {"total": 2},
            }
        ),
        response({"backupTypes": [{"id": 28, "code": "other"}], "meta": {"total": 2}}),
    ]
    types = client.backups.list_all_types(page_size=1, active=False)
    assert types[0].active is False and types[0].restore_existing_enabled is False
    assert types[1].restore_new_enabled is None
    assert transport.request.call_args.args == ("GET", "/backups/types")
    assert transport.request.call_args.kwargs["params"] == {"max": 1, "offset": 1, "active": False}


@pytest.mark.parametrize("value", ["true", 1, 0])
def test_catalog_capabilities_are_strict(value: Any) -> None:
    with pytest.raises(ValidationError):
        BackupType(id=27, code="openstackSnapshot", restoreExistingEnabled=value)


@pytest.mark.parametrize(
    "options",
    [
        {"name": " "},
        {"instance_id": True},
        {"container_id": 0},
        {"backup_type": " "},
        {"job_action": "clone"},
        {"job_action": "addTo"},
        {"job_id": 8},
        {"job_action": "addTo", "job_id": 8, "retention_count": 7},
        {"unknown_option": True},
    ],
)
def test_request_rejects_invalid_targets_and_job_combinations(options: dict[str, Any]) -> None:
    fields = {
        "name": "sdk-test",
        "instance_id": 100,
        "container_id": 200,
        "backup_type": "openstackSnapshot",
        **options,
    }
    with pytest.raises(ValidationError):
        BackupInstanceCreate.model_validate(fields)


def test_validation_is_one_non_persisting_post(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate
) -> None:
    transport.request.return_value = response(validation())
    checked = client.backups.validate_create(request_model)
    assert checked.success and checked.backup_types[0].code == "openstackSnapshot"
    transport.request.assert_called_once()
    assert transport.request.call_args.args == ("POST", "/backups/create")
    assert transport.request.call_args.kwargs["json"] == {
        "backup": {
            "locationType": "instance",
            "name": "sdk-test",
            "instanceId": 100,
            "containerId": 200,
            "backupType": "openstackSnapshot",
            "jobAction": "new",
        }
    }


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"success": "true"},
        {"success": 1},
        validation(instance={"id": 101}),
        validation(containers=[]),
        validation(backup={"instanceId": True, "containerId": 200}),
    ],
)
def test_validation_requires_explicit_scope_and_boolean_ack(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate, body: Any
) -> None:
    transport.request.return_value = response(body)
    with pytest.raises(MtnCloudError):
        client.backups.validate_create(request_model)
    transport.request.assert_called_once()


@pytest.mark.parametrize(
    "overrides",
    [
        {"success": False, "errors": {"name": "unit-secret"}},
        {"backupTypes": []},
        {"backupTypes": None},
        {"errors": {"target": "unit-secret"}},
    ],
)
def test_failed_or_unestablished_validation_never_creates(
    client: MtnCloudClient,
    transport: Mock,
    request_model: BackupInstanceCreate,
    overrides: dict[str, Any],
) -> None:
    transport.request.return_value = response(validation(**overrides))
    with pytest.raises(MtnCloudError) as raised:
        client.backups.create(request_model)
    assert "unit-secret" not in str(raised.value)
    transport.request.assert_called_once()
    assert transport.request.call_args.args == ("POST", "/backups/create")


def test_creation_follows_validation_and_parses_nested_type(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate
) -> None:
    transport.request.side_effect = [
        response(validation()),
        response(
            {
                "success": True,
                "backup": {
                    "id": 7,
                    "name": "sdk-test",
                    "instance": {"id": 100},
                    "containerId": 200,
                    "backupType": {
                        "id": 27,
                        "code": "openstackSnapshot",
                        "name": "OpenStack Snapshot",
                    },
                },
            }
        ),
    ]
    backup = client.backups.create(request_model)
    assert backup.id == 7 and backup.backup_type.code == "openstackSnapshot"
    assert [call.args for call in transport.request.call_args_list] == [
        ("POST", "/backups/create"),
        ("POST", "/backups"),
    ]


def test_unmatched_creation_retains_reconciliation_ids(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate
) -> None:
    transport.request.side_effect = [
        response(validation()),
        response({"success": True, "backup": {"id": 7}}),
    ]
    with pytest.raises(MtnCloudError, match="inspect before resubmitting") as raised:
        client.backups.create(request_model)
    assert raised.value.response == {"backup_id": 7, "instance_id": 100}
    assert transport.request.call_count == 2


def test_nested_result_identity_is_normalized_for_scoped_detail(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.return_value = response({"result": result()})
    item = client.backups.get_result(77, backup_id=7)
    assert item.backup_id == 7 and item.backup_name == "sdk-test"
    assert item.model_dump(exclude_unset=True)["backup_id"] == 7
    assert transport.request.call_args.args == ("GET", "/backups/results/77")


@pytest.mark.parametrize("options", [{"backupId": 8}, {"backup": None}, {"backup": {"id": 8}}])
def test_result_binding_rejects_conflicting_or_missing_parent(
    client: MtnCloudClient, transport: Mock, options: dict[str, Any]
) -> None:
    transport.request.return_value = response({"result": result(**options)})
    with pytest.raises(MtnCloudError):
        client.backups.get_result(77, backup_id=7)


def test_global_results_do_not_invent_a_parent(client: MtnCloudClient, transport: Mock) -> None:
    transport.request.return_value = response({"results": [{"id": 77}]})
    assert client.backups.list_results()[0].backup_id is None
    assert transport.request.call_args.args == ("GET", "/backups/results")
    assert transport.request.call_args.kwargs["params"] is None


def test_restore_history_paginates_with_explicit_filters(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.side_effect = [
        response({"restores": [restore()], "meta": {"total": 2}}),
        response({"restores": [restore(id=89)], "meta": {"total": 2}}),
    ]
    assert [
        item.id
        for item in client.backups.list_all_restores(page_size=1, backup_id=7, backup_result_id=77)
    ] == [88, 89]
    assert transport.request.call_args.kwargs["params"] == {
        "max": 1,
        "offset": 1,
        "backupId": 7,
        "backupResultId": 77,
    }


@pytest.mark.parametrize("options", [{"backupId": 9}, {"backupResultId": 90}])
def test_restore_history_rejects_wrong_parent(
    client: MtnCloudClient, transport: Mock, options: dict[str, Any]
) -> None:
    transport.request.return_value = response({"restores": [restore(**options)]})
    with pytest.raises(MtnCloudError, match="different parent"):
        client.backups.list_restores(backup_id=7, backup_result_id=77)


def test_restore_submission_binds_source_and_target_before_write(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.side_effect = [
        response({"result": result()}),
        response({"success": True, "restore": restore()}),
    ]
    item = client.backups.restore_existing(77, backup_id=7, instance_id=100)
    assert item.id == 88 and item.status == "QUEUED"
    assert transport.request.call_args.args == ("POST", "/backups/restores")
    assert transport.request.call_args.kwargs["json"] == {
        "restore": {"backupResultId": 77, "restoreInstance": "existing", "instanceId": 100}
    }


@pytest.mark.parametrize("options", [{"instanceId": None}, {"instanceId": 101}, {"backup": None}])
def test_restore_rejects_unknown_or_conflicting_source_without_write(
    client: MtnCloudClient, transport: Mock, options: dict[str, Any]
) -> None:
    transport.request.return_value = response({"result": result(**options)})
    with pytest.raises(MtnCloudError):
        client.backups.restore_existing(77, backup_id=7, instance_id=100)
    assert all(call.args[0] == "GET" for call in transport.request.call_args_list)


@pytest.mark.parametrize(
    "options",
    [
        {"backupId": 8},
        {"backupResultId": 78},
        {"instance": None},
        {"restoreToNew": True},
        {"restoreToNew": None},
    ],
)
def test_ambiguous_restore_response_retains_tracking_ids(
    client: MtnCloudClient, transport: Mock, options: dict[str, Any]
) -> None:
    transport.request.side_effect = [
        response({"result": result()}),
        response({"success": True, "restore": restore(**options)}),
    ]
    with pytest.raises(MtnCloudError, match="inspect before resubmitting") as raised:
        client.backups.restore_existing(77, backup_id=7, instance_id=100)
    assert raised.value.response["restore_id"] == 88


@pytest.mark.parametrize(
    "operation",
    ["get", "get_job", "get_type", "get_result", "get_restore", "execute", "execute_job", "delete"],
)
@pytest.mark.parametrize("value", [0, True, "7", -1])
def test_public_ids_are_validated_before_requests(
    client: MtnCloudClient, transport: Mock, operation: str, value: Any
) -> None:
    with pytest.raises(ValueError):
        getattr(client.backups, operation)(value)
    transport.request.assert_not_called()


@pytest.mark.parametrize(
    "operation,key",
    [
        ("get", "backup"),
        ("get_job", "job"),
        ("get_type", "backupType"),
        ("get_result", "result"),
        ("get_restore", "restore"),
    ],
)
def test_detail_rejects_wrong_resource_id(
    client: MtnCloudClient, transport: Mock, operation: str, key: str
) -> None:
    transport.request.return_value = response({key: {"id": 8, "code": "example"}})
    with pytest.raises(MtnCloudError, match="different or invalid ID"):
        getattr(client.backups, operation)(7)


@pytest.mark.parametrize("operation", ["execute", "execute_job", "delete"])
@pytest.mark.parametrize("body", [None, {}, {"success": 1}, {"success": "true"}])
def test_mutations_require_explicit_boolean_success(
    client: MtnCloudClient, transport: Mock, operation: str, body: Any
) -> None:
    transport.request.return_value = response(body)
    with pytest.raises(MtnCloudError):
        getattr(client.backups, operation)(7)


def test_restore_writes_are_never_retried(transport: Mock) -> None:
    client = MtnCloudClient(
        settings=ClientSettings(_env_file=None, token="unit-test", max_retries=3),
        transport=transport,
        sleeper=Mock(),
    )
    transport.request.side_effect = [response({"result": result()}), HttpResponse(503, {}, {})]
    with pytest.raises(ServerError):
        client.backups.restore_existing(77, backup_id=7, instance_id=100)
    assert transport.request.call_count == 2


def test_rendered_validation_and_representations_hide_provider_values() -> None:
    item = BackupResult.model_validate(
        result(errorMessage="unit-secret", config={"password": "unit-secret"})
    )
    assert "unit-secret" not in repr(item)
    assert "unit-secret" in str(item.model_dump())
    with pytest.raises(ValidationError) as raised:
        BackupRestore.model_validate({"id": "unit-secret"})
    assert "unit-secret" not in str(raised.value)


def test_account_defaults_are_typed_without_inventing_a_schedule(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate
) -> None:
    transport.request.return_value = response(
        validation(
            backupSettings={
                "retentionCount": 0,
                "defaultBackupSchedule": None,
                "defaultSyntheticFullBackupsEnabled": False,
            }
        )
    )
    checked = client.backups.validate_create(request_model)
    assert checked.backup_settings is not None
    assert checked.backup_settings.retention_count == 0
    assert checked.backup_settings.default_backup_schedule is None
    assert checked.backup_settings.default_synthetic_full_backups_enabled is False


def test_projected_mtn_validation_fixture_matches_request_and_defaults(
    client: MtnCloudClient, transport: Mock, request_model: BackupInstanceCreate
) -> None:
    fixture = Path(__file__).parent / "fixtures" / "backup_validation_mtn.json"
    transport.request.return_value = response(json.loads(fixture.read_text()))
    checked = client.backups.validate_create(request_model)
    assert checked.success and checked.instance.id == 100
    assert checked.containers[0].id == 200
    assert [item.code for item in checked.backup_types] == ["openstackSnapshot"]
    assert checked.backup_settings.retention_count == 0
    assert checked.veeam_supported is False and checked.commvault_supported is False
