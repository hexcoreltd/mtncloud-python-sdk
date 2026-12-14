"""Resumable disposable-VM recovery experiment with manual console evidence.

Run from the repository root: uv run python -m tools.backup_recovery --help
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mtn_cloud import ClientSettings, MtnCloudClient, MtnCloudError
from mtn_cloud.models import (
    Backup,
    BackupInstanceCreate,
    BackupResult,
    Instance,
    InstanceCreate,
    InstanceNetwork,
    InstanceVolume,
)
from mtn_cloud.modern_exceptions import NotFoundError

PositiveId = Annotated[int, Field(strict=True, gt=0)]
Phase = Literal[
    "planned",
    "provision_pending",
    "instance_created",
    "awaiting_original",
    "original_confirmed",
    "config_pending",
    "configured",
    "backup_pending",
    "backup_submitted",
    "awaiting_overwrite",
    "overwrite_confirmed",
    "restore_pending",
    "restore_submitted",
    "awaiting_recovered",
    "verified",
    "cleaning",
    "api_cleaned",
    "cleaned",
]


class RecoveryError(ValueError):
    """A generic, credential-free operator diagnostic."""


class Placement(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    group: PositiveId
    zone: PositiveId
    plan: PositiveId
    layout: PositiveId
    network_id: PositiveId
    resource_pool: Annotated[str, Field(pattern=r"^pool-[1-9][0-9]*$")]
    type_code: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+$")]
    root_volume_size_gb: PositiveId = 10


class RecoveryState(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    schema_version: Literal[1] = 1
    run_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    api_url: str
    user_id: PositiveId
    account_id: PositiveId
    cloud_name: str
    placement: Placement
    phase: Phase
    pending_write: Literal["provision", "config", "backup", "restore"] | None = None
    job_discovery_pending: bool = False
    instance_id: PositiveId | None = None
    container_id: PositiveId | None = None
    backup_id: PositiveId | None = None
    job_id: PositiveId | None = None
    result_id: PositiveId | None = None
    restore_id: PositiveId | None = None
    backup_requested_at: datetime | None = None
    restore_requested_at: datetime | None = None
    backup_success_status: str | None = None
    restore_success_status: str | None = None
    before_result_ids: list[PositiveId] = Field(default_factory=list)
    before_restore_ids: list[PositiveId] = Field(default_factory=list)
    cleanup_result_ids: list[PositiveId] = Field(default_factory=list)
    observations: list[dict[str, str | int | None]] = Field(default_factory=list)
    console_evidence: dict[str, str] = Field(default_factory=dict)
    cleanup_errors: list[str] = Field(default_factory=list)
    recovery_verified: bool = False
    artifact_cleanup_verified: bool = False

    @model_validator(mode="after")
    def consistent(self) -> RecoveryState:
        phase = self.phase
        ids = (
            self.instance_id,
            self.container_id,
            self.backup_id,
            self.job_id,
            self.result_id,
            self.restore_id,
        )
        if phase == "planned" and (
            any(value is not None for value in ids) or self.pending_write or self.console_evidence
        ):
            raise ValueError("Planned state must not contain resources or evidence")
        expected_intent = {
            "provision_pending": "provision",
            "backup_pending": "backup",
            "restore_pending": "restore",
        }.get(phase)
        if expected_intent is not None and self.pending_write != expected_intent:
            raise ValueError("Pending phase requires its matching write intent")
        if self.pending_write is not None and phase not in {
            "provision_pending",
            "config_pending",
            "backup_pending",
            "restore_pending",
        }:
            raise ValueError("Write intent is inconsistent with the phase")
        if self.job_discovery_pending and phase not in {"config_pending", "cleaning"}:
            raise ValueError("Unresolved job metadata must remain pending")
        active = phase not in {"planned", "provision_pending", "cleaning", "api_cleaned", "cleaned"}
        if active and self.instance_id is None:
            raise ValueError("This phase requires an instance ID")
        if active and phase != "instance_created" and self.container_id is None:
            raise ValueError("This phase requires a workload ID")
        original = {
            "original_confirmed",
            "config_pending",
            "configured",
            "backup_pending",
            "backup_submitted",
            "awaiting_overwrite",
            "overwrite_confirmed",
            "restore_pending",
            "restore_submitted",
            "awaiting_recovered",
            "verified",
        }
        if phase in original and self.console_evidence.get("original") != self.digest("original"):
            raise ValueError("Original console evidence is required")
        if phase in {"awaiting_original", "original_confirmed"} and any(
            value is not None for value in ids[2:]
        ):
            raise ValueError("Pre-backup phases must not contain later resource IDs")
        configured = {
            "configured",
            "backup_pending",
            "backup_submitted",
            "awaiting_overwrite",
            "overwrite_confirmed",
            "restore_pending",
            "restore_submitted",
            "awaiting_recovered",
            "verified",
        }
        if phase in configured and (self.backup_id is None or self.job_id is None):
            raise ValueError("Configured phases require backup and job IDs")
        backed_up = {
            "awaiting_overwrite",
            "overwrite_confirmed",
            "restore_pending",
            "restore_submitted",
            "awaiting_recovered",
            "verified",
        }
        if phase in backed_up and (self.result_id is None or not self.backup_success_status):
            raise ValueError("A verified backup result is required")
        overwritten = {
            "overwrite_confirmed",
            "restore_pending",
            "restore_submitted",
            "awaiting_recovered",
            "verified",
        }
        if phase in overwritten and self.console_evidence.get("overwrite") != self.digest(
            "overwritten"
        ):
            raise ValueError("Overwrite console evidence is required")
        if phase in {"backup_pending", "backup_submitted"} | backed_up:
            if self.backup_requested_at is None or self.backup_requested_at.utcoffset() is None:
                raise ValueError("An aware backup request timestamp is required")
        if phase in {"restore_pending", "restore_submitted", "awaiting_recovered", "verified"}:
            if self.restore_requested_at is None or self.restore_requested_at.utcoffset() is None:
                raise ValueError("An aware restore request timestamp is required")
        if (
            phase in {"restore_submitted", "awaiting_recovered", "verified"}
            and self.restore_id is None
        ):
            raise ValueError("A restore ID is required")
        if phase in {"awaiting_recovered", "verified"} and not self.restore_success_status:
            raise ValueError("Explicit restore completion evidence is required")
        if phase == "verified" and (
            not self.recovery_verified
            or self.console_evidence.get("recovered") != self.digest("original")
        ):
            raise ValueError("Recovered console evidence is required")
        if self.recovery_verified and phase not in {
            "verified",
            "cleaning",
            "api_cleaned",
            "cleaned",
        }:
            raise ValueError("Recovery cannot be verified in this phase")
        if phase == "cleaned" and (
            not self.artifact_cleanup_verified
            or self.console_evidence.get("artifacts_absent") != "operator_console"
        ):
            raise ValueError("Provider artifact evidence is required")
        return self

    @property
    def instance_name(self) -> str:
        return f"sdk-recovery-{self.run_id}"

    @property
    def backup_name(self) -> str:
        return f"{self.instance_name}-backup"

    @property
    def job_name(self) -> str:
        return f"{self.instance_name}-job"

    @property
    def marker_path(self) -> str:
        return f"/var/tmp/{self.instance_name}.txt"

    def marker(self, kind: Literal["original", "overwritten"]) -> str:
        return f"mtncloud-recovery:{self.run_id}:{kind}\n"

    def digest(self, kind: Literal["original", "overwritten"]) -> str:
        return hashlib.sha256(self.marker(kind).encode()).hexdigest()


class StateStore:
    """Exclusive command lock and atomic 0600 JSON; no automatic write replay."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise RecoveryError("State paths must not be symbolic links")
        lock = self.path.with_name(self.path.name + ".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise RecoveryError(
                "Another command or a stale lock exists; inspect before removing the lock"
            ) from exc
        try:
            os.close(fd)
            yield
        finally:
            lock.unlink()

    def load(self) -> RecoveryState:
        if self.path.is_symlink() or self.path.stat().st_size > 65536:
            raise RecoveryError("Invalid state file")
        if os.name == "posix" and self.path.stat().st_mode & 0o077:
            raise RecoveryError("State must be private (chmod 600)")
        try:
            return RecoveryState.model_validate_json(self.path.read_text())
        except (ValidationError, UnicodeError) as exc:
            raise RecoveryError("Invalid recovery state; input details are withheld") from exc

    def save(self, state: RecoveryState) -> None:
        # Revalidate mutable fields, including values assigned after API reads.
        payload = RecoveryState.model_validate(state.model_dump()).model_dump_json(indent=2)
        if len(payload.encode()) > 65536:
            raise RecoveryError("Recovery state exceeds its size limit")
        fd, name = tempfile.mkstemp(prefix=".recovery-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(payload + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            if hasattr(os, "O_DIRECTORY"):
                directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def _enabled(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes"}


def require_live(*, mutation: bool = False) -> None:
    if not _enabled("MTN_CLOUD_RUN_LIVE_TESTS"):
        raise RecoveryError("Set MTN_CLOUD_RUN_LIVE_TESTS=1 for live recovery commands")
    if mutation and not _enabled("MTN_CLOUD_ALLOW_MUTATIONS"):
        raise RecoveryError("Set MTN_CLOUD_ALLOW_MUTATIONS=1 for resource mutations")


def _api_url(client: MtnCloudClient) -> str:
    value = client.settings.api_url
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise RecoveryError("Recovery requires a credential-free HTTPS API URL")
    return value


def _identity(client: MtnCloudClient) -> tuple[int, int]:
    user = client.whoami()
    account_id = user.account_id
    nested = user.account.get("id") if isinstance(user.account, dict) else None
    if account_id is not None and nested is not None and account_id != nested:
        raise RecoveryError("Conflicting account identity")
    account_id = account_id if account_id is not None else nested
    if type(user.id) is not int or user.id <= 0 or type(account_id) is not int or account_id <= 0:
        raise RecoveryError("Explicit user and account IDs are required")
    return user.id, account_id


def initialize(client: MtnCloudClient, store: StateStore, placement: Placement) -> RecoveryState:
    require_live()
    if store.path.exists():
        raise RecoveryError("State already exists; resume it rather than replacing it")
    api_url = _api_url(client)
    user_id, account_id = _identity(client)
    run_id = uuid4().hex
    options = placement.model_dump()
    options["resource_pool"] = placement.resource_pool
    resolved = client.instances.provision(f"sdk-recovery-{run_id}", dry_run=True, **options)
    if not isinstance(resolved, dict):
        raise RecoveryError("Expected read-only provisioning resolution")
    expected = {
        "group_id": placement.group,
        "zone_id": placement.zone,
        "layout": placement.layout,
        "plan": placement.plan,
        "resource_pool_id": placement.resource_pool,
        "type": placement.type_code,
    }
    if any(resolved.get(key) != value for key, value in expected.items()):
        raise RecoveryError("Provisioning resolution does not match explicit selectors")
    state = RecoveryState(
        run_id=run_id,
        api_url=api_url,
        user_id=user_id,
        account_id=account_id,
        cloud_name=resolved["cloud"],
        placement=placement,
        phase="planned",
    )
    store.save(state)
    return state


class RecoveryRunner:
    def __init__(self, client: MtnCloudClient, store: StateStore, state: RecoveryState) -> None:
        self.client, self.store, self.state = client, store, state

    def bound(self, *, mutation: bool = False) -> None:
        require_live(mutation=mutation)
        if _api_url(self.client) != self.state.api_url or _identity(self.client) != (
            self.state.user_id,
            self.state.account_id,
        ):
            raise RecoveryError("Recovery state belongs to a different API, user or account")

    def save(self, phase: Phase | None = None) -> None:
        if phase is not None:
            self.state.phase = phase
        self.store.save(self.state)

    def expect(self, *phases: Phase) -> None:
        if self.state.phase not in phases:
            raise RecoveryError(
                "Command is not allowed in this phase; inspect status/reconcile first"
            )

    def instance(self) -> Instance:
        state = self.state
        if state.instance_id is None:
            raise RecoveryError("No recorded instance ID")
        item = self.client.instances.get(state.instance_id)
        if (
            item.id != state.instance_id
            or item.name != state.instance_name
            or item.group_id != state.placement.group
            or item.cloud_id != state.placement.zone
            or item.description != f"SDK recovery {state.run_id}"
        ):
            raise RecoveryError("Instance identity or run ownership does not match")
        return item

    def backup(self) -> Backup:
        state = self.state
        if state.backup_id is None:
            raise RecoveryError("No recorded backup ID")
        item = self.client.backups.get(state.backup_id)
        if (
            item.id != state.backup_id
            or item.name != state.backup_name
            or item.instance_id != state.instance_id
            or item.container_id != state.container_id
        ):
            raise RecoveryError("Backup identity or run ownership does not match")
        return item

    def provision(self) -> None:
        self.bound(mutation=True)
        self.expect("planned")
        state, p = self.state, self.state.placement
        request = InstanceCreate(
            name=state.instance_name,
            cloud=state.cloud_name,
            type=p.type_code,
            group_id=p.group,
            layout=p.layout,
            plan=p.plan,
            resource_pool_id=p.resource_pool,
            description=f"SDK recovery {state.run_id}",
            create_backup=False,
            network_interfaces=[InstanceNetwork(network_id=f"network-{p.network_id}")],
            volumes=[InstanceVolume(name="root", size=p.root_volume_size_gb)],
        )
        state.pending_write = "provision"
        self.save("provision_pending")
        item = self.client.instances.create(request)
        state.instance_id = item.id
        state.pending_write = None
        self.save("instance_created")

    def reconcile(self) -> None:
        self.bound()
        state = self.state
        if state.phase == "provision_pending":
            matches = [
                item
                for item in self.client.instances.list_all(name=state.instance_name)
                if item.name == state.instance_name
            ]
            if len(matches) != 1:
                raise RecoveryError(
                    "No unique instance found; the write is unresolved and will not be replayed"
                )
            state.instance_id = matches[0].id
            self.instance()
            state.pending_write = None
            self.save("instance_created")
        elif state.phase == "config_pending":
            self.instance()
            backup_matches = [
                item
                for item in self.client.backups.list_all(phrase=state.backup_name)
                if item.name == state.backup_name
            ]
            if len(backup_matches) != 1:
                raise RecoveryError(
                    "No unique backup found; the write is unresolved and will not be replayed"
                )
            state.backup_id = backup_matches[0].id
            self.save()
            self.capture_job(self.backup())
            state.pending_write = None
            self.save("configured")
        elif state.phase in {"backup_pending", "restore_pending"}:
            self.observe()
        else:
            raise RecoveryError("No unresolved submission to reconcile")

    def capture_job(self, backup: Backup) -> None:
        self.state.job_discovery_pending = True
        self.save()
        job_id = backup.job.get("id") if isinstance(backup.job, dict) else None
        if type(job_id) is not int or job_id <= 0:
            raise RecoveryError("Created backup has no explicit job identity")
        self.state.job_id = job_id
        self.state.job_discovery_pending = True
        self.save()
        self.manual_job()
        self.state.job_discovery_pending = False

    def manual_job(self) -> None:
        job_id = self.state.job_id
        if job_id is None:
            raise RecoveryError("No recorded job ID")
        job = self.client.backups.get_job(job_id)
        if (
            job.id != job_id
            or job.name != self.state.job_name
            or job.backups is None
            or {item.id for item in job.backups} != {self.state.backup_id}
        ):
            raise RecoveryError("Job is not exclusively owned by this experiment")
        if (
            not {"schedule", "cron_expression"}.issubset(job.model_fields_set)
            or job.schedule is not None
            or job.cron_expression is not None
        ):
            raise RecoveryError("Job must explicitly report no schedule or cron expression")

    def submit_backup(self) -> None:
        self.bound(mutation=True)
        self.expect("original_confirmed", "configured")
        state = self.state
        self.instance()
        if state.phase == "original_confirmed":
            if state.instance_id is None or state.container_id is None:
                raise RecoveryError("Incomplete instance/workload identity")
            request = BackupInstanceCreate(
                name=state.backup_name,
                instance_id=state.instance_id,
                container_id=state.container_id,
                backup_type="openstackSnapshot",
                job_name=state.job_name,
                retention_count=1,
            )
            checked = self.client.backups.validate_create(request)
            defaults = checked.backup_settings
            if (
                not checked.success
                or checked.errors
                or defaults is None
                or "default_backup_schedule" not in defaults.model_fields_set
                or defaults.default_backup_schedule is not None
                or defaults.default_synthetic_full_backups_enabled is not False
            ):
                raise RecoveryError(
                    "Validation must explicitly establish unscheduled account defaults"
                )
            state.pending_write = "config"
            self.save("config_pending")
            item = self.client.backups.create(request)
            state.backup_id = item.id
            state.job_discovery_pending = True
            state.pending_write = None
            self.save()  # Keep the ID even if job inspection fails.
            self.capture_job(self.backup())
            self.save("configured")
        self.backup()
        self.manual_job()
        state.before_result_ids = [
            item.id for item in self.client.backups.list_all_results(state.backup_id)
        ]
        state.backup_requested_at = datetime.now(timezone.utc).replace(microsecond=0)
        state.pending_write = "backup"
        self.save("backup_pending")
        if state.backup_id is None:
            raise RecoveryError("Incomplete backup identity")
        self.client.backups.execute(state.backup_id)
        state.pending_write = None
        self.save("backup_submitted")

    def submit_restore(self) -> None:
        self.bound(mutation=True)
        self.expect("overwrite_confirmed")
        state = self.state
        self.instance()
        self.backup()
        self.manual_job()
        if state.backup_id is None or state.result_id is None or state.instance_id is None:
            raise RecoveryError("Incomplete restore source identity")
        state.before_restore_ids = [
            item.id
            for item in self.client.backups.list_all_restores(
                backup_id=state.backup_id, backup_result_id=state.result_id
            )
        ]
        state.restore_requested_at = datetime.now(timezone.utc).replace(microsecond=0)
        state.pending_write = "restore"
        self.save("restore_pending")
        item = self.client.backups.restore_existing(
            state.result_id, backup_id=state.backup_id, instance_id=state.instance_id
        )
        state.restore_id = item.id
        state.pending_write = None
        self.save("restore_submitted")

    @staticmethod
    def fresh(value: datetime | None, boundary: datetime | None) -> bool:
        return (
            value is not None
            and boundary is not None
            and value.utcoffset() is not None
            and boundary.utcoffset() is not None
            and value >= boundary
        )

    def observe(
        self, *, success_status: str | None = None, failure_status: str | None = None
    ) -> None:
        self.bound()
        state = self.state
        if success_status is not None and (
            not success_status.strip() or success_status == failure_status
        ):
            raise RecoveryError("Choose distinct, nonempty provider status labels")
        if state.phase == "instance_created":
            item = self.instance()
            self.record("instance", item.id, item.status)
            if item.status.lower() == "running":
                if len(item.container_ids) != 1:
                    raise RecoveryError("This experiment requires one explicit workload ID")
                state.container_id = item.container_ids[0]
                self.save("awaiting_original")
            return
        if state.phase in {"backup_pending", "backup_submitted"}:
            self.instance()
            self.backup()
            candidates = [
                item.id
                for item in self.client.backups.list_all_results(state.backup_id)
                if item.id not in state.before_result_ids
                and item.backup_id in (None, state.backup_id)
                and item.instance_id in (None, state.instance_id)
            ]
            if len(candidates) > 100:
                raise RecoveryError("Too many candidate results to correlate safely")
            matches: list[BackupResult] = []
            for candidate_id in candidates:
                try:
                    detail = self.client.backups.get_result(candidate_id, backup_id=state.backup_id)
                except NotFoundError:
                    continue
                if (
                    detail.id == candidate_id
                    and detail.backup_id == state.backup_id
                    and detail.instance_id == state.instance_id
                    and detail.container_id == state.container_id
                    and self.fresh(detail.start_date, state.backup_requested_at)
                ):
                    matches.append(detail)
            if not matches:
                return
            if len(matches) != 1:
                raise RecoveryError("Ambiguous backup execution evidence")
            result = matches[0]
            state.result_id = result.id
            state.pending_write = None
            self.save("backup_submitted")
            self.record("backup_result", result.id, result.status)
            if result.status == failure_status and failure_status is not None:
                raise RecoveryError(
                    "Backup reached the selected failure status; cleanup is available"
                )
            if (
                success_status is not None
                and result.status == success_status
                and self.fresh(result.end_date, result.start_date)
            ):
                self.manual_job()
                state.backup_success_status = success_status
                self.save("awaiting_overwrite")
            return
        if state.phase in {"restore_pending", "restore_submitted"}:
            self.instance()
            self.backup()
            if state.restore_id is None:
                restore_candidates = [
                    item.id
                    for item in self.client.backups.list_all_restores(
                        backup_id=state.backup_id, backup_result_id=state.result_id
                    )
                    if item.id not in state.before_restore_ids
                    and item.backup_id in (None, state.backup_id)
                    and item.backup_result_id in (None, state.result_id)
                ]
                if len(restore_candidates) > 100:
                    raise RecoveryError("Too many candidate restores to correlate safely")
                restore_matches = []
                for candidate_id in restore_candidates:
                    try:
                        detail_restore = self.client.backups.get_restore(
                            candidate_id,
                            backup_id=state.backup_id,
                            backup_result_id=state.result_id,
                        )
                    except NotFoundError:
                        continue
                    if (
                        detail_restore.id == candidate_id
                        and detail_restore.backup_id == state.backup_id
                        and detail_restore.backup_result_id == state.result_id
                        and detail_restore.instance is not None
                        and detail_restore.instance.id == state.instance_id
                        and detail_restore.restore_to_new is False
                        and self.fresh(detail_restore.start_date, state.restore_requested_at)
                    ):
                        restore_matches.append(detail_restore)
                if not restore_matches:
                    return
                if len(restore_matches) != 1:
                    raise RecoveryError("Ambiguous restore submission evidence")
                state.restore_id = restore_matches[0].id
            restored = self.client.backups.get_restore(
                state.restore_id, backup_id=state.backup_id, backup_result_id=state.result_id
            )
            if (
                restored.instance is None
                or restored.instance.id != state.instance_id
                or restored.restore_to_new is not False
                or not self.fresh(restored.start_date, state.restore_requested_at)
            ):
                raise RecoveryError("Restore detail does not match the fresh submission")
            state.pending_write = None
            self.save("restore_submitted")
            self.record("restore", restored.id, restored.status)
            if restored.status == failure_status and failure_status is not None:
                raise RecoveryError(
                    "Restore reached the selected failure status; cleanup is available"
                )
            if (
                success_status is not None
                and restored.status == success_status
                and self.fresh(restored.end_date, restored.start_date)
            ):
                state.restore_success_status = success_status
                self.save("awaiting_recovered")
            return
        raise RecoveryError("No submitted operation is awaiting observation")

    def record(self, kind: str, resource_id: int, status: str | None) -> None:
        if status is not None and (len(status) > 128 or any(ord(char) < 32 for char in status)):
            raise RecoveryError("Provider status is not a safe scalar label")
        observation: dict[str, str | int | None] = {
            "kind": kind,
            "id": resource_id,
            "status": status,
        }
        if not self.state.observations or self.state.observations[-1] != observation:
            self.state.observations = [*self.state.observations[-63:], observation]
        self.save()

    def confirm(self, checkpoint: str, digest: str) -> None:
        self.bound()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise RecoveryError("Enter the SHA-256 printed inside the VM")
        phases: dict[str, tuple[Phase, Phase, Literal["original", "overwritten"]]] = {
            "original": ("awaiting_original", "original_confirmed", "original"),
            "overwrite": ("awaiting_overwrite", "overwrite_confirmed", "overwritten"),
            "recovered": ("awaiting_recovered", "verified", "original"),
        }
        before, after, marker = phases[checkpoint]
        self.expect(before)
        self.instance()
        if checkpoint == "overwrite":
            self.manual_job()
        if digest.lower() != self.state.digest(marker):
            raise RecoveryError("Console hash does not match the expected test marker")
        self.state.console_evidence[checkpoint] = digest.lower()
        if checkpoint == "recovered":
            self.state.recovery_verified = True
        self.save(after)

    def cleanup(self) -> None:
        self.bound(mutation=True)
        self.expect(
            "instance_created",
            "awaiting_original",
            "original_confirmed",
            "configured",
            "backup_submitted",
            "awaiting_overwrite",
            "overwrite_confirmed",
            "restore_submitted",
            "awaiting_recovered",
            "verified",
            "cleaning",
            "api_cleaned",
            "config_pending",
            "backup_pending",
            "restore_pending",
        )
        state = self.state
        if state.pending_write is not None:
            raise RecoveryError("Unresolved submission; reconcile before cleanup")
        self.save("cleaning")
        state.cleanup_errors = []
        if state.job_discovery_pending and state.job_id is None:
            try:
                jobs = [
                    item
                    for item in self.client.backups.list_all_jobs()
                    if item.name == state.job_name
                ]
                if len(jobs) > 1:
                    raise RecoveryError("Ambiguous generated job identity")
                if jobs:
                    state.job_id = jobs[0].id
                    self.save()
            except Exception as exc:
                state.cleanup_errors.append(f"job-discovery:{type(exc).__name__}")
        # Only recorded and explicitly bound resources are eligible. Continue
        # independent cleanup stages after failures, preserving evidence.
        if state.backup_id is not None:
            backup_id = state.backup_id
            try:
                missing = False
                try:
                    self.backup()
                except NotFoundError:
                    missing = True
                listed = self.client.backups.list_all_results(state.backup_id)
                state.cleanup_result_ids = sorted(
                    set(
                        state.cleanup_result_ids
                        + [item.id for item in listed]
                        + ([state.result_id] if state.result_id is not None else [])
                    )
                )
                self.save()
                for result_id in state.cleanup_result_ids:
                    try:
                        detail = self.client.backups.get_result(result_id, backup_id=backup_id)
                    except NotFoundError:
                        continue
                    if (
                        detail.id != result_id
                        or detail.backup_id != state.backup_id
                        or detail.instance_id != state.instance_id
                    ):
                        raise RecoveryError("Unverified backup artifact ownership")
                    try:
                        self.client.backups.delete_result(result_id, backup_id=backup_id)
                    except NotFoundError:
                        pass
                    self.require_absent(
                        partial(self.client.backups.get_result, result_id, backup_id=backup_id)
                    )
                if self.client.backups.list_all_results(state.backup_id):
                    raise RecoveryError("Backup results remain after deletion")
                if not missing:
                    try:
                        self.client.backups.delete(state.backup_id)
                    except NotFoundError:
                        pass  # Verify with a GET even when DELETE returned 404.
                self.require_absent(lambda: self.client.backups.get(backup_id))
            except Exception as exc:
                state.cleanup_errors.append(f"backup:{type(exc).__name__}")
        if state.job_id is not None:
            job_id = state.job_id
            try:
                try:
                    job = self.client.backups.get_job(state.job_id)
                except NotFoundError:
                    job = None
                if job is not None:
                    if (
                        job.id != state.job_id
                        or job.name != state.job_name
                        or job.backups is None
                        or job.backups
                    ):
                        raise RecoveryError("Job membership is not explicitly empty")
                    try:
                        self.client.backups.delete_job(state.job_id)
                    except NotFoundError:
                        pass
                self.require_absent(lambda: self.client.backups.get_job(job_id))
                state.job_discovery_pending = False
            except Exception as exc:
                state.cleanup_errors.append(f"job:{type(exc).__name__}")
        if state.instance_id is not None:
            try:
                try:
                    owned_instance = self.instance()
                except NotFoundError:
                    owned_instance = None
                if owned_instance is not None:
                    try:
                        self.client.instances.delete(state.instance_id, force=True)
                    except NotFoundError:
                        pass
                self.client.instances.wait_until_deleted(
                    state.instance_id, timeout=60, poll_interval=5
                )
            except Exception as exc:
                state.cleanup_errors.append(f"instance:{type(exc).__name__}")
        if state.job_discovery_pending and state.job_id is None:
            # Only establish absence after configuration cleanup, and never
            # equate missing response metadata with a missing job.
            try:
                if state.backup_id is None:
                    raise RecoveryError("Unresolved backup identity")
                resolved_backup_id = state.backup_id
                self.require_absent(lambda: self.client.backups.get(resolved_backup_id))
                if any(item.name == state.job_name for item in self.client.backups.list_all_jobs()):
                    raise RecoveryError("Generated job is still visible")
                state.job_discovery_pending = False
            except Exception as exc:
                state.cleanup_errors.append(f"job-discovery:{type(exc).__name__}")
        self.save("api_cleaned" if not state.cleanup_errors else "cleaning")
        if state.cleanup_errors:
            raise RecoveryError("Cleanup is incomplete; inspect state and retry cleanup")

    @staticmethod
    def require_absent(read: Callable[[], Any]) -> None:
        try:
            read()
        except NotFoundError:
            return
        raise RecoveryError("Resource remains visible after delete acknowledgement")

    def confirm_artifacts(self) -> None:
        self.bound()
        self.expect("api_cleaned")
        self.state.artifact_cleanup_verified = True
        self.state.console_evidence["artifacts_absent"] = "operator_console"
        self.save("cleaned")


def summary(state: RecoveryState) -> dict[str, Any]:
    document: dict[str, Any] = {
        "run_id": state.run_id,
        "phase": state.phase,
        "pending_write": state.pending_write,
        "job_discovery_pending": state.job_discovery_pending,
        "instance_name": state.instance_name,
        "instance_id": state.instance_id,
        "backup_id": state.backup_id,
        "job_id": state.job_id,
        "result_id": state.result_id,
        "restore_id": state.restore_id,
        "observations": state.observations,
        "cleanup_errors": state.cleanup_errors,
        "recovery_verified": state.recovery_verified,
        "artifact_cleanup_verified": state.artifact_cleanup_verified,
    }
    if state.phase in {"awaiting_original", "awaiting_overwrite", "awaiting_recovered"}:
        kind: Literal["original", "overwritten"] = (
            "overwritten" if state.phase == "awaiting_overwrite" else "original"
        )
        document["marker_path"] = state.marker_path
        document["console_commands"] = (
            [
                f"printf '%s\\n' '{state.marker(kind).strip()}' > {state.marker_path}",
                "sync",
                f"sha256sum {state.marker_path}",
            ]
            if state.phase != "awaiting_recovered"
            else [f"sha256sum {state.marker_path}"]
        )
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(".mtncloud-recovery/recovery.json"))
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Resolve explicit placement using GET only; save a plan.")
    for name in ("group", "zone", "plan", "layout", "network-id"):
        init.add_argument(f"--{name}", required=True, type=int)
    init.add_argument("--resource-pool", required=True)
    init.add_argument("--type-code", required=True)
    init.add_argument("--root-volume-size-gb", type=int, default=10)
    for name in ("status", "provision", "backup", "restore", "reconcile", "cleanup"):
        sub.add_parser(name)
    observe = sub.add_parser(
        "observe", help="GET current evidence; terminal labels must be explicitly supplied."
    )
    observe.add_argument("--success-status")
    observe.add_argument("--failure-status")
    confirm = sub.add_parser("confirm", help="Record a SHA-256 observed through the web console.")
    confirm.add_argument("checkpoint", choices=("original", "overwrite", "recovered"))
    confirm.add_argument("--sha256", required=True)
    artifacts = sub.add_parser(
        "confirm-artifacts", help="Attest that provider artifacts are absent after API cleanup."
    )
    artifacts.add_argument("--absent", action="store_true", required=True)
    args = parser.parse_args(argv)
    store = StateStore(args.state)
    try:
        with store.locked():
            if args.command == "status":
                print(json.dumps(summary(store.load()), indent=2))
                return 0
            require_live(mutation=args.command in {"provision", "backup", "restore", "cleanup"})
            with MtnCloudClient(settings=ClientSettings(timeout=30, max_retries=0)) as client:
                if args.command == "init":
                    placement = Placement.model_validate(
                        {name: getattr(args, name) for name in Placement.model_fields}
                    )
                    state = initialize(client, store, placement)
                else:
                    state = store.load()
                    runner = RecoveryRunner(client, store, state)
                    if args.command == "observe":
                        runner.observe(
                            success_status=args.success_status, failure_status=args.failure_status
                        )
                    elif args.command == "confirm":
                        runner.confirm(args.checkpoint, args.sha256)
                    elif args.command == "confirm-artifacts":
                        runner.confirm_artifacts()
                    else:
                        getattr(
                            runner,
                            {"backup": "submit_backup", "restore": "submit_restore"}.get(
                                args.command, args.command
                            ),
                        )()
                print(json.dumps(summary(state), indent=2))
                return 0
    except (MtnCloudError, ValueError, OSError) as exc:
        print(
            json.dumps(
                {
                    "error": type(exc).__name__,
                    "message": str(exc)
                    if isinstance(exc, RecoveryError)
                    else "Recovery command did not complete; inspect saved status before resubmitting.",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
