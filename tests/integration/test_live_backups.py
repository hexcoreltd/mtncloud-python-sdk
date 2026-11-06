"""Opt-in backup discovery checks; never execute or delete a backup."""

import json

import pytest

from mtn_cloud import MtnCloudClient


@pytest.mark.parametrize("kind", ["configurations", "jobs", "results", "restores", "types"])
def test_live_backup_collection_envelopes(storage_client: MtnCloudClient, kind: str) -> None:
    # Empty tenant collections still establish the collection contract; item
    # and lifecycle checks below skip separately when data is unavailable.
    path, key, read_page = {
        "configurations": ("/backups", "backups", storage_client.backups.list_page),
        "jobs": ("/backups/jobs", "jobs", storage_client.backups.list_jobs_page),
        "results": ("/backups/results", "results", storage_client.backups.list_results_page),
        "restores": ("/backups/restores", "restores", storage_client.backups.list_restores_page),
        "types": ("/backups/types", "backupTypes", storage_client.backups.list_types_page),
    }[kind]
    body = storage_client._core.request("GET", path, params={"max": 5})
    assert isinstance(body, dict) and isinstance(body.get(key), list)
    page = read_page(limit=5)
    assert all(item.id > 0 for item in page.items)


def test_live_backup_type_detail_and_filter(storage_client: MtnCloudClient) -> None:
    types = storage_client.backups.list_types(limit=1)
    if not types:
        pytest.skip("No backup types available")
    selected = types[0]
    detail = storage_client.backups.get_type(selected.id)
    assert (detail.id, detail.code) == (selected.id, selected.code)
    filtered = storage_client.backups.list_all_types(code=selected.code)
    assert filtered and all(item.code == selected.code for item in filtered)


def test_live_backup_type_pagination(storage_client: MtnCloudClient) -> None:
    first = storage_client.backups.list_types_page(limit=1)
    if not first.items or first.total is None or first.total < 2:
        pytest.skip("Two backup types are needed for pagination verification")
    second = storage_client.backups.list_types_page(limit=1, offset=1)
    assert second.offset == 1 and second.items
    assert first.items[0].id != second.items[0].id


@pytest.mark.parametrize("kind", ["result", "restore"])
def test_live_global_backup_history_detail(storage_client: MtnCloudClient, kind: str) -> None:
    if kind == "result":
        items = storage_client.backups.list_results(limit=1)
        read_detail = storage_client.backups.get_result
    else:
        items = storage_client.backups.list_restores(limit=1)
        read_detail = storage_client.backups.get_restore
    if not items:
        pytest.skip(f"No {kind} history available; detail contract was not exercised")
    assert read_detail(items[0].id).id == items[0].id


def test_live_backup_collection_and_detail(storage_client: MtnCloudClient) -> None:
    page = storage_client.backups.list_page(limit=5)
    if not page.items:
        pytest.skip("No backups available; backup detail contract was not exercised")
    assert storage_client.backups.get(page.items[0].id).id == page.items[0].id


def test_live_backup_result_collection(storage_client: MtnCloudClient) -> None:
    backups = storage_client.backups.list(limit=5)
    if not backups:
        pytest.skip("No backup available; result contract was not exercised")
    page = storage_client.backups.list_results_page(backups[0].id, limit=5)
    if not page.items:
        pytest.skip("No execution results available; result item contract was not exercised")
    assert all(result.id > 0 for result in page.items)
    assert all(result.backup_id in (None, backups[0].id) for result in page.items)


def test_live_backup_job_detail(storage_client: MtnCloudClient) -> None:
    page = storage_client.backups.list_jobs_page(limit=5)
    if not page.items:
        pytest.skip("No backup jobs available; job detail contract was not exercised")
    assert storage_client.backups.get_job(page.items[0].id).id == page.items[0].id


@pytest.mark.parametrize("kind", ["results", "jobs"])
def test_live_backup_pagination(storage_client: MtnCloudClient, kind: str) -> None:
    backup_id = None
    if kind == "results":
        backups = storage_client.backups.list(limit=1)
        if not backups:
            pytest.skip("No backup available for result pagination")
        backup_id = backups[0].id
        first = storage_client.backups.list_results_page(backup_id, limit=1)
    else:
        first = storage_client.backups.list_jobs_page(limit=1)
    if not first.items or first.total is None or first.total < 2:
        pytest.skip("At least two items and total metadata are needed to verify pagination")
    second = (
        storage_client.backups.list_results_page(backup_id, limit=1, offset=1)
        if backup_id is not None
        else storage_client.backups.list_jobs_page(limit=1, offset=1)
    )
    if not second.items:
        pytest.fail(
            "Second page is empty despite total metadata reporting more items", pytrace=False
        )
    assert first.items[0].id != second.items[0].id


@pytest.mark.parametrize("kind", ["inventory", "jobs", "results"])
def test_live_backup_cli_read_commands(
    storage_client: MtnCloudClient, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    from mtn_cloud.cli import main

    backup_id = None
    if kind == "inventory":
        args = ["inventory", "--only", "backups"]
    elif kind == "jobs":
        args = ["backups", "jobs"]
    else:
        backups = storage_client.backups.list(limit=1)
        if not backups:
            pytest.skip("No backup available; CLI execution history was not exercised")
        backup_id = backups[0].id
        args = ["backups", "results", str(backup_id)]
    assert main([*args, "-o", "json"], client_factory=lambda settings: storage_client) == 0
    document = json.loads(capsys.readouterr().out)
    if kind == "inventory":
        assert document["schema"] == "mtncloud.inventory/v1"
        assert list(document["resources"]) == ["backups"]
        items = document["resources"]["backups"]["items"]
    else:
        assert document["schema"] == "mtncloud.list/v1"
        assert document["resource"] == ("backup-jobs" if kind == "jobs" else "backup-results")
        if kind == "results":
            assert document["backup_id"] == backup_id
        items = document["items"]
    for item in items:
        assert not {
            "config",
            "error_message",
            "server",
            "storage_provider",
            "instance",
            "container",
            "job",
            "site",
        }.intersection(item)
