"""Models for MTN Cloud backups."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, StrictBool, model_validator

from mtn_cloud.models.base import BaseModel, Resource

PositiveId = Annotated[int, Field(strict=True, gt=0)]
Nonempty = Annotated[str, Field(min_length=1)]


class BackupReference(BaseModel):
    """Selected resource identity without arbitrary provider metadata."""

    model_config = ConfigDict(hide_input_in_errors=True)
    id: PositiveId
    name: str | None = None
    code: str | None = None


class BackupType(Resource):
    """Catalog capability flags; these do not prove instance compatibility."""

    model_config = ConfigDict(hide_input_in_errors=True)
    id: PositiveId
    code: Nonempty
    active: StrictBool | None = None
    provider_code: str | None = Field(default=None, alias="providerCode")
    backup_format: str | None = Field(default=None, alias="backupFormat")
    restore_type: str | None = Field(default=None, alias="restoreType")
    restore_existing_enabled: StrictBool | None = Field(
        default=None, alias="restoreExistingEnabled"
    )
    restore_new_enabled: StrictBool | None = Field(default=None, alias="restoreNewEnabled")
    has_copy_to_store: StrictBool | None = Field(default=None, alias="hasCopyToStore")
    has_stream_to_store: StrictBool | None = Field(default=None, alias="hasStreamToStore")
    copy_to_store: StrictBool | None = Field(default=None, alias="copyToStore")


class BackupInstanceCreate(BaseModel):
    """Explicit instance backup configuration; this model performs no requests."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    location_type: Literal["instance"] = Field(default="instance", alias="locationType")
    name: Nonempty
    instance_id: PositiveId = Field(alias="instanceId")
    container_id: PositiveId = Field(alias="containerId")
    backup_type: Nonempty = Field(alias="backupType")
    job_action: Literal["new", "clone", "addTo"] = Field(default="new", alias="jobAction")
    job_id: PositiveId | None = Field(default=None, alias="jobId")
    job_name: Nonempty | None = Field(default=None, alias="jobName")
    job_schedule: PositiveId | None = Field(default=None, alias="jobSchedule")
    retention_count: Annotated[int, Field(strict=True, ge=0)] | None = Field(
        default=None, alias="retentionCount"
    )
    target: PositiveId | None = None

    @model_validator(mode="after")
    def check_job_selection(self) -> BackupInstanceCreate:
        if self.job_action in {"clone", "addTo"} and self.job_id is None:
            raise ValueError("job_id is required when cloning or adding to a job")
        if self.job_action == "new" and self.job_id is not None:
            raise ValueError("job_id cannot be supplied for a new job")
        if self.job_action == "addTo" and any(
            value is not None for value in (self.job_name, self.job_schedule, self.retention_count)
        ):
            raise ValueError("new-job settings cannot be supplied when adding to a job")
        return self

    def to_api_payload(self) -> dict[str, Any]:
        return {"backup": self.model_dump(by_alias=True, exclude_none=True)}


class BackupTypeChoice(BaseModel):
    """Instance-specific type choice returned by validation."""

    model_config = ConfigDict(hide_input_in_errors=True)
    code: Nonempty
    name: str | None = None


class BackupDefaults(BaseModel):
    """Reported account defaults; missing values do not imply manual scheduling."""

    model_config = ConfigDict(hide_input_in_errors=True)
    retention_count: int | None = Field(default=None, alias="retentionCount")
    default_backup_schedule: int | None = Field(default=None, alias="defaultBackupSchedule")
    default_synthetic_full_backups_enabled: StrictBool | None = Field(
        default=None, alias="defaultSyntheticFullBackupsEnabled"
    )
    default_synthetic_full_backup_schedule: int | None = Field(
        default=None, alias="defaultSyntheticFullBackupSchedule"
    )


class BackupValidation(BaseModel):
    """Non-persisting validation response; submitted/default data may be sensitive."""

    model_config = ConfigDict(hide_input_in_errors=True)
    success: StrictBool
    errors: dict[str, str] = Field(default_factory=dict, repr=False)
    backup: dict[str, Any] | None = Field(default=None, repr=False)
    instance: BackupReference | None = None
    containers: list[BackupReference] = Field(default_factory=list)
    backup_types: list[BackupTypeChoice] | None = Field(default=None, alias="backupTypes")
    backup_settings: BackupDefaults | None = Field(default=None, alias="backupSettings")
    zone_id: PositiveId | None = Field(default=None, alias="zoneId")
    veeam_supported: StrictBool | None = Field(default=None, alias="veeamSupported")
    commvault_supported: StrictBool | None = Field(default=None, alias="commvaultSupported")


class BackupResult(BaseModel):
    """A single backup execution result."""

    model_config = ConfigDict(hide_input_in_errors=True)
    id: PositiveId
    backup: BackupReference | None = Field(default=None, repr=False)
    backup_id: PositiveId | None = Field(default=None, alias="backupId")
    backup_name: str | None = Field(default=None, alias="backupName")
    status: str | None = None
    size_in_mb: float | None = Field(default=None, alias="sizeInMb")
    duration_millis: int | None = Field(default=None, alias="durationMillis")
    start_date: datetime | None = Field(default=None, alias="startDate")
    end_date: datetime | None = Field(default=None, alias="endDate")
    instance_id: PositiveId | None = Field(default=None, alias="instanceId")
    container_id: PositiveId | None = Field(default=None, alias="containerId")
    size_in_bytes: int | None = Field(default=None, alias="sizeInBytes")
    error_message: str | None = Field(default=None, alias="errorMessage", repr=False)
    config: dict[str, Any] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def resolve_parent(self) -> BackupResult:
        if self.backup is not None:
            if self.backup_id is not None and self.backup_id != self.backup.id:
                raise ValueError("Conflicting backup result parent references")
            self.backup_id = self.backup.id
            if self.backup_name is None and self.backup.name is not None:
                self.backup_name = self.backup.name
        return self

    def __str__(self) -> str:
        return f"BackupResult(id={self.id}, status={self.status})"

    def __repr__(self) -> str:
        return str(self)


class Backup(Resource):
    """
    MTN Cloud backup.

    Represents a configured backup job for an instance or storage target.

    Example:
        backups = cloud.backups.list()
        for b in backups:
            print(f"{b.name}: {b.status}")
    """

    model_config = ConfigDict(hide_input_in_errors=True)
    backup_type: str | BackupReference | None = Field(default=None, alias="backupType")
    location_type: str | None = Field(default=None, alias="locationType")
    container_id: PositiveId | None = Field(default=None, alias="containerId")
    status: str | None = None
    enabled: bool | None = None
    retention_count: int | None = Field(default=None, alias="retentionCount")
    scheduled: bool | None = None
    cron_expression: str | None = Field(default=None, alias="cronExpression")
    last_status: str | None = Field(default=None, alias="lastStatus")
    last_success: datetime | None = Field(default=None, alias="lastSuccess")
    last_run: datetime | None = Field(default=None, alias="lastRun")
    next_fire: datetime | None = Field(default=None, alias="nextFire")
    server: dict[str, Any] | None = None
    instance: dict[str, Any] | None = None
    container: dict[str, Any] | None = None
    job: dict[str, Any] | None = None
    storage_provider: dict[str, Any] | None = Field(default=None, alias="storageProvider")
    site: dict[str, Any] | None = None

    @property
    def instance_id(self) -> int | None:
        if self.instance:
            return self.instance.get("id")
        return None

    @property
    def server_id(self) -> int | None:
        if self.server:
            return self.server.get("id")
        return None


class BackupJob(BaseModel):
    """A backup job definition (schedule/group of backups)."""

    id: int
    name: str | None = None
    code: str | None = None
    retention_count: int | None = Field(default=None, alias="retentionCount")
    cron_expression: str | None = Field(default=None, alias="cronExpression")
    enabled: bool | None = None
    last_status: str | None = Field(default=None, alias="lastStatus")
    last_run: datetime | None = Field(default=None, alias="lastRun")
    next_fire: datetime | None = Field(default=None, alias="nextFire")
    backups: list[BackupReference] | None = Field(default=None, repr=False)
    schedule: BackupReference | None = Field(default=None, repr=False)

    def __str__(self) -> str:
        return f"BackupJob(id={self.id}, name={self.name!r})"

    def __repr__(self) -> str:
        return str(self)


class BackupRestore(BaseModel):
    """Restore history record; status does not prove recovered data is usable."""

    model_config = ConfigDict(hide_input_in_errors=True)
    id: PositiveId
    backup_id: PositiveId | None = Field(default=None, alias="backupId")
    backup_result_id: PositiveId | None = Field(default=None, alias="backupResultId")
    backup: BackupReference | None = Field(default=None, repr=False)
    instance: BackupReference | None = Field(default=None, repr=False)
    restore_to_new: StrictBool | None = Field(default=None, alias="restoreToNew")
    status: str | None = None
    start_date: datetime | None = Field(default=None, alias="startDate")
    end_date: datetime | None = Field(default=None, alias="endDate")
    error_message: str | None = Field(default=None, alias="errorMessage", repr=False)

    @model_validator(mode="after")
    def resolve_parent(self) -> BackupRestore:
        if self.backup is not None:
            if self.backup_id is not None and self.backup_id != self.backup.id:
                raise ValueError("Conflicting restore parent references")
            self.backup_id = self.backup.id
        return self
