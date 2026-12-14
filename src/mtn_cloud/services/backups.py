"""Modern service for configured backups and backup executions."""

from typing import Any, List, TypeVar

from pydantic import ValidationError as ModelValidationError

from mtn_cloud.core import CoreClient
from mtn_cloud.models.backup import (
    Backup,
    BackupInstanceCreate,
    BackupJob,
    BackupReference,
    BackupRestore,
    BackupResult,
    BackupType,
    BackupValidation,
)
from mtn_cloud.models.base import BaseModel
from mtn_cloud.modern_exceptions import AmbiguousLookupError, LookupNotFoundError, MtnCloudError
from mtn_cloud.services.base import Page, Service

T = TypeVar("T", bound=BaseModel)


def _positive_id(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


class _BackupCollection(Service[T]):
    def _list_page(self, *, params: dict[str, Any] | None = None) -> Page[T]:
        try:
            return super()._list_page(params=params)
        except ModelValidationError as exc:
            raise MtnCloudError(
                "Invalid backup collection data", method="GET", path=self.path
            ) from exc

    def _decode(self, body: Any, *, path: str, method: str, resource_id: int | None = None) -> T:
        if not isinstance(body, dict) or not isinstance(body.get(self.item_key), dict):
            raise MtnCloudError("Invalid backup detail response", method=method, path=path)
        if body.get("success") is False:
            raise MtnCloudError("Backup request was rejected", method=method, path=path)
        raw = body[self.item_key]
        if (
            type(raw.get("id")) is not int
            or raw["id"] <= 0
            or (resource_id is not None and raw["id"] != resource_id)
        ):
            raise MtnCloudError(
                "Backup detail returned a different or invalid ID", method=method, path=path
            )
        try:
            return self.model.model_validate(raw)
        except ModelValidationError as exc:
            raise MtnCloudError("Invalid backup detail data", method=method, path=path) from exc

    def _get_checked(self, resource_id: int) -> T:
        _positive_id(resource_id, "resource_id")
        path = f"{self.path}/{resource_id}"
        return self._decode(
            self._core.request("GET", path), path=path, method="GET", resource_id=resource_id
        )


def _validate_pagination(limit: int | None, offset: int) -> None:
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")


class _BackupResultsService(_BackupCollection[BackupResult]):
    """Use the common pagination adapter for a backup's result collection."""

    item_key = "result"
    list_key = "results"
    model = BackupResult

    def __init__(self, core: CoreClient, backup_id: int | None) -> None:
        super().__init__(core)
        if backup_id is not None:
            _positive_id(backup_id, "backup_id")
        self._backup_id = backup_id
        self.path = "/backups/results"

    def list_page(self, *, limit: int | None = None, offset: int = 0) -> Page[BackupResult]:
        _validate_pagination(limit, offset)
        params: dict[str, Any] = {}
        if self._backup_id is not None:
            params["backupId"] = self._backup_id
        if limit is not None:
            params["max"] = limit
        if offset:
            params["offset"] = offset
        page = self._list_page(params=params or None)
        if self._backup_id is not None and any(
            result.backup_id not in (None, self._backup_id) for result in page.items
        ):
            raise MtnCloudError(
                "Backup result references a different parent backup", method="GET", path=self.path
            )
        return page


class _BackupJobsService(_BackupCollection[BackupJob]):
    """Use the common pagination/detail adapters for backup job definitions."""

    path = "/backups/jobs"
    item_key = "job"
    list_key = "jobs"
    model = BackupJob

    def list_page(self, *, limit: int | None = None, offset: int = 0) -> Page[BackupJob]:
        _validate_pagination(limit, offset)
        return self._list_page(params={"max": limit, "offset": offset})

    def get(self, job_id: int) -> BackupJob:
        return self._get_checked(job_id)


class _BackupTypesService(_BackupCollection[BackupType]):
    path = "/backups/types"
    item_key = "backupType"
    list_key = "backupTypes"
    model = BackupType

    def list_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        code: str | None = None,
        active: bool | None = None,
    ) -> Page[BackupType]:
        _validate_pagination(limit, offset)
        if code is not None and (not isinstance(code, str) or not code.strip()):
            raise ValueError("code must be a nonempty string")
        if active is not None and type(active) is not bool:
            raise ValueError("active must be a boolean")
        return self._list_page(
            params={
                k: v
                for k, v in {"max": limit, "offset": offset, "code": code, "active": active}.items()
                if v is not None
            }
        )


class _BackupRestoresService(_BackupCollection[BackupRestore]):
    path = "/backups/restores"
    item_key = "restore"
    list_key = "restores"
    model = BackupRestore

    def list_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        backup_id: int | None = None,
        backup_result_id: int | None = None,
    ) -> Page[BackupRestore]:
        _validate_pagination(limit, offset)
        for name, value in (("backup_id", backup_id), ("backup_result_id", backup_result_id)):
            if value is not None:
                _positive_id(value, name)
        page = self._list_page(
            params={
                k: v
                for k, v in {
                    "max": limit,
                    "offset": offset,
                    "backupId": backup_id,
                    "backupResultId": backup_result_id,
                }.items()
                if v is not None
            }
        )
        if any(
            (backup_id is not None and item.backup_id not in (None, backup_id))
            or (
                backup_result_id is not None
                and item.backup_result_id not in (None, backup_result_id)
            )
            for item in page.items
        ):
            raise MtnCloudError(
                "Restore history references a different parent", method="GET", path=self.path
            )
        return page


class BackupsService(_BackupCollection[Backup]):
    """Inspect backup configurations, jobs, and execution results."""

    path = "/backups"
    item_key = "backup"
    list_key = "backups"
    model = Backup

    def list_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        phrase: str | None = None,
    ) -> Page[Backup]:
        _validate_pagination(limit, offset)
        params = {"max": limit, "offset": offset, "phrase": phrase}
        return self._list_page(
            params={key: value for key, value in params.items() if value is not None}
        )

    def list(self, **kwargs: Any) -> List[Backup]:
        return self.list_page(**kwargs).items

    def get(self, backup_id: int) -> Backup:
        return self._get_checked(backup_id)

    def list_types_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        code: str | None = None,
        active: bool | None = None,
    ) -> Page[BackupType]:
        """Discover catalog types, retaining unknown capabilities as unknown."""
        return _BackupTypesService(self._core).list_page(
            limit=limit, offset=offset, code=code, active=active
        )

    def list_types(self, **filters: Any) -> List[BackupType]:
        return self.list_types_page(**filters).items

    def list_all_types(self, *, page_size: int = 100, **filters: Any) -> List[BackupType]:
        return _BackupTypesService(self._core).list_all(page_size=page_size, **filters)

    def get_type(self, backup_type_id: int) -> BackupType:
        return _BackupTypesService(self._core)._get_checked(backup_type_id)

    def validate_create(self, request: BackupInstanceCreate) -> BackupValidation:
        """POST a documented non-persisting validation; no configuration is created."""
        request = BackupInstanceCreate.model_validate(request.model_dump())
        path = f"{self.path}/create"
        body = self._core.request("POST", path, json=request.to_api_payload())
        try:
            result = BackupValidation.model_validate(body)
        except ModelValidationError as exc:
            raise MtnCloudError(
                "Invalid backup validation response", method="POST", path=path
            ) from exc
        if result.success:
            submitted = result.backup or {}
            if (
                result.instance is None
                or result.instance.id != request.instance_id
                or not any(item.id == request.container_id for item in result.containers)
                or any(
                    type(submitted.get(key)) is not int or submitted[key] != value
                    for key, value in (
                        ("instanceId", request.instance_id),
                        ("containerId", request.container_id),
                    )
                )
            ):
                raise MtnCloudError(
                    "Backup validation does not explicitly match the requested target",
                    method="POST",
                    path=path,
                )
        return result

    def create(self, request: BackupInstanceCreate) -> Backup:
        """Validate then create a configuration; provider defaults may create a schedule.

        Neither POST is automatically retried. Creation is not a completed
        backup and this mutation has not yet been verified live on MTN.
        """
        request = BackupInstanceCreate.model_validate(request.model_dump())
        validation = self.validate_create(request)
        if (
            not validation.success
            or validation.errors
            or validation.backup_types is None
            or not any(item.code == request.backup_type for item in validation.backup_types)
        ):
            raise MtnCloudError(
                "Backup validation did not establish compatibility",
                method="POST",
                path=f"{self.path}/create",
            )
        body = self._core.request("POST", self.path, json=request.to_api_payload())
        self._require_success(body, method="POST", path=self.path)
        backup = self._decode(body, path=self.path, method="POST")
        code = (
            backup.backup_type.code
            if isinstance(backup.backup_type, BackupReference)
            else backup.backup_type
        )
        if (
            type(backup.instance_id) is not int
            or backup.instance_id != request.instance_id
            or backup.container_id != request.container_id
            or backup.name != request.name
            or code != request.backup_type
        ):
            raise MtnCloudError(
                "Created backup does not explicitly match the request; inspect before resubmitting",
                method="POST",
                path=self.path,
                response={"backup_id": backup.id, "instance_id": request.instance_id},
            )
        return backup

    def get_result(self, result_id: int, *, backup_id: int | None = None) -> BackupResult:
        result = _BackupResultsService(self._core, backup_id)._get_checked(result_id)
        if backup_id is not None and result.backup_id != backup_id:
            raise MtnCloudError(
                "Result does not explicitly reference the requested backup",
                method="GET",
                path=f"/backups/results/{result_id}",
            )
        return result

    def delete_result(self, result_id: int, *, backup_id: int) -> bool:
        """Request result deletion after verifying its explicit backup reference.

        HPE OpenAPI revision cec1593e56d04d0515ffa904b1da9f7c56e9f007
        documents no query options for this DELETE. Only this result is
        targeted; no related deletions are submitted. The DELETE is never
        automatically retried. True acknowledges the request, not reclaimed
        storage or completed provider cleanup; those effects are unverified
        live on MTN.
        """
        _positive_id(result_id, "result_id")
        _positive_id(backup_id, "backup_id")
        self.get_result(result_id, backup_id=backup_id)
        path = f"{self.path}/results/{result_id}"
        body = self._core.request("DELETE", path)
        self._require_success(body, method="DELETE", path=path)
        return True

    def list_restores_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        backup_id: int | None = None,
        backup_result_id: int | None = None,
    ) -> Page[BackupRestore]:
        return _BackupRestoresService(self._core).list_page(
            limit=limit, offset=offset, backup_id=backup_id, backup_result_id=backup_result_id
        )

    def list_restores(self, **filters: Any) -> List[BackupRestore]:
        return self.list_restores_page(**filters).items

    def list_all_restores(self, *, page_size: int = 100, **filters: Any) -> List[BackupRestore]:
        return _BackupRestoresService(self._core).list_all(page_size=page_size, **filters)

    def get_restore(
        self, restore_id: int, *, backup_id: int | None = None, backup_result_id: int | None = None
    ) -> BackupRestore:
        for name, value in (("backup_id", backup_id), ("backup_result_id", backup_result_id)):
            if value is not None:
                _positive_id(value, name)
        restore = _BackupRestoresService(self._core)._get_checked(restore_id)
        if (backup_id is not None and restore.backup_id != backup_id) or (
            backup_result_id is not None and restore.backup_result_id != backup_result_id
        ):
            raise MtnCloudError(
                "Restore does not explicitly reference the requested parent",
                method="GET",
                path=f"/backups/restores/{restore_id}",
            )
        return restore

    def restore_existing(
        self, result_id: int, *, backup_id: int, instance_id: int
    ) -> BackupRestore:
        """Destructively restore the result's original instance; never retried.

        Requires explicit matching result, backup and instance identities.
        A returned restore record acknowledges submission, not recovered data.
        The restore mutation remains unverified live on MTN.
        """
        _positive_id(instance_id, "instance_id")
        _positive_id(backup_id, "backup_id")
        result = self.get_result(result_id, backup_id=backup_id)
        if result.instance_id != instance_id:
            raise MtnCloudError(
                "Backup result does not explicitly reference the requested instance",
                method="GET",
                path=f"/backups/results/{result_id}",
            )
        path = "/backups/restores"
        body = self._core.request(
            "POST",
            path,
            json={
                "restore": {
                    "backupResultId": result_id,
                    "restoreInstance": "existing",
                    "instanceId": instance_id,
                }
            },
        )
        self._require_success(body, method="POST", path=path)
        restore = _BackupRestoresService(self._core)._decode(body, path=path, method="POST")
        if (
            restore.backup_id != backup_id
            or restore.backup_result_id != result_id
            or restore.instance is None
            or restore.instance.id != instance_id
            or restore.restore_to_new is not False
        ):
            raise MtnCloudError(
                "Restore submission does not explicitly match the request; inspect before resubmitting",
                method="POST",
                path=path,
                response={
                    "backup_id": backup_id,
                    "result_id": result_id,
                    "instance_id": instance_id,
                    "restore_id": restore.id,
                },
            )
        return restore

    def get_by_name(self, name: str) -> Backup:
        """Find a unique exact configuration name across all phrase-search pages."""
        matches = [backup for backup in self.list_all(phrase=name) if backup.name == name]
        if not matches:
            raise LookupNotFoundError(f"Backup '{name}' was not found")
        if len(matches) > 1:
            ids = sorted(backup.id for backup in matches)
            raise AmbiguousLookupError(f"Backup name '{name}' is ambiguous: ids {ids}")
        return matches[0]

    def delete(self, backup_id: int) -> bool:
        """Request configuration deletion; provider retention effects require verification."""
        _positive_id(backup_id, "backup_id")
        path = f"{self.path}/{backup_id}"
        body = self._core.request("DELETE", path)
        self._require_success(body, method="DELETE", path=path)
        return True

    def execute(self, backup_id: int) -> dict[str, Any]:
        """Submit a backup execution; the response does not prove completion."""

        _positive_id(backup_id, "backup_id")
        path = f"{self.path}/{backup_id}/execute"
        body = self._core.request("POST", path)
        self._require_success(body, method="POST", path=path)
        if not isinstance(body, dict):
            raise MtnCloudError("Invalid backup execution response", method="POST", path=path)
        return body

    def list_results(
        self, backup_id: int | None = None, *, limit: int | None = None, offset: int = 0
    ) -> List[BackupResult]:
        """Return one result page; use list_all_results for full history."""
        return self.list_results_page(backup_id, limit=limit, offset=offset).items

    def list_results_page(
        self, backup_id: int | None = None, *, limit: int | None = None, offset: int = 0
    ) -> Page[BackupResult]:
        """Return a result page with offset, limit and total metadata."""
        return _BackupResultsService(self._core, backup_id).list_page(limit=limit, offset=offset)

    def list_all_results(
        self, backup_id: int | None = None, *, page_size: int = 100
    ) -> List[BackupResult]:
        """Follow result pages; API errors propagate without returning partial history."""
        return _BackupResultsService(self._core, backup_id).list_all(page_size=page_size)

    def list_jobs(self, *, limit: int | None = None, offset: int = 0) -> List[BackupJob]:
        """Return one page of job definitions, not execution outcomes."""
        return self.list_jobs_page(limit=limit, offset=offset).items

    def list_jobs_page(self, *, limit: int | None = None, offset: int = 0) -> Page[BackupJob]:
        return _BackupJobsService(self._core).list_page(limit=limit, offset=offset)

    def list_all_jobs(self, *, page_size: int = 100) -> List[BackupJob]:
        """Follow all pages of job definitions."""
        return _BackupJobsService(self._core).list_all(page_size=page_size)

    def get_job(self, job_id: int) -> BackupJob:
        return _BackupJobsService(self._core).get(job_id)

    def delete_job(self, job_id: int) -> bool:
        """Request job deletion without submitting related backup/result deletions.

        HPE OpenAPI revision cec1593e56d04d0515ffa904b1da9f7c56e9f007
        documents no query options for this DELETE, so no cascade flags are
        sent. The DELETE is never automatically retried. True acknowledges
        the request only; retention, provider cleanup and any server-side
        cascade effects remain unverified live on MTN.
        """
        _positive_id(job_id, "job_id")
        path = f"{self.path}/jobs/{job_id}"
        body = self._core.request("DELETE", path)
        self._require_success(body, method="DELETE", path=path)
        return True

    def execute_job(self, job_id: int) -> dict[str, Any]:
        """Submit a job execution without interpreting it as successful recovery."""
        _positive_id(job_id, "job_id")
        path = f"{self.path}/jobs/{job_id}/execute"
        body = self._core.request("POST", path)
        self._require_success(body, method="POST", path=path)
        if not isinstance(body, dict):
            raise MtnCloudError("Invalid backup-job execution response", method="POST", path=path)
        return body

    @staticmethod
    def _require_success(body: Any, *, method: str, path: str) -> None:
        if isinstance(body, dict) and body.get("success") is False:
            raise MtnCloudError("Backup operation was rejected", method=method, path=path)
        if not isinstance(body, dict) or body.get("success") is not True:
            raise MtnCloudError(
                "Invalid backup acknowledgement: expected explicit success",
                method=method,
                path=path,
            )
