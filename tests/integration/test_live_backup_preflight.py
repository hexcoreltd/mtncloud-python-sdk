"""Explicitly opted-in, non-persisting POST validation; never create a backup."""

import os
from uuid import uuid4

import pytest

from mtn_cloud import MtnCloudClient
from mtn_cloud.models import BackupInstanceCreate


def test_live_backup_validation_does_not_persist(authenticated_client: MtnCloudClient) -> None:
    if os.getenv("MTN_CLOUD_RUN_BACKUP_PREFLIGHT", "").strip().lower() not in {"1", "true", "yes"}:
        pytest.skip("Set MTN_CLOUD_RUN_BACKUP_PREFLIGHT=1 for non-persisting POST validation")
    selectors = {}
    for field, name in (
        ("instance_id", "MTN_CLOUD_TEST_INSTANCE_ID"),
        ("container_id", "MTN_CLOUD_TEST_CONTAINER_ID"),
    ):
        value = os.getenv(name, "")
        if not value.isascii() or not value.isdigit() or int(value) <= 0:
            pytest.fail(f"Set {name} to a positive resource ID", pytrace=False)
        selectors[field] = int(value)
    code = os.getenv("MTN_CLOUD_TEST_BACKUP_TYPE_CODE", "").strip()
    if not code:
        pytest.fail("Set MTN_CLOUD_TEST_BACKUP_TYPE_CODE before validation", pytrace=False)
    name = f"sdk-backup-preflight-{uuid4().hex}"
    client = authenticated_client
    job_name = f"{name}-job"
    assert not any(item.name == name for item in client.backups.list_all(phrase=name))
    assert not any(item.name == job_name for item in client.backups.list_all_jobs())
    request = BackupInstanceCreate(name=name, job_name=job_name, backup_type=code, **selectors)
    validation = client.backups.validate_create(request)
    assert validation.success and not validation.errors
    assert validation.backup_types is not None and any(
        item.code == code for item in validation.backup_types
    )
    assert not any(item.name == name for item in client.backups.list_all(phrase=name))
    assert not any(item.name == job_name for item in client.backups.list_all_jobs())
