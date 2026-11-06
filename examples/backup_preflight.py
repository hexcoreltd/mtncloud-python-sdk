"""Discover backup types; opt in to non-persisting instance validation.

    uv run python examples/backup_preflight.py
    uv run python examples/backup_preflight.py --validate --instance-id 100 \
        --container-id 200 --backup-type openstackSnapshot

No backup configuration, execution or restore is submitted by this example.
"""

import argparse
from uuid import uuid4

from mtn_cloud import MtnCloudClient, MtnCloudError
from mtn_cloud.models import BackupInstanceCreate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="POST non-persisting validation.")
    parser.add_argument("--instance-id", type=int)
    parser.add_argument("--container-id", type=int)
    parser.add_argument("--backup-type")
    args = parser.parse_args()
    if args.validate and (
        args.instance_id is None
        or args.instance_id <= 0
        or args.container_id is None
        or args.container_id <= 0
        or not args.backup_type
        or not args.backup_type.strip()
    ):
        parser.error("--validate requires positive instance/container IDs and a backup type code")
    if not args.validate and any(
        value is not None for value in (args.instance_id, args.container_id, args.backup_type)
    ):
        parser.error("instance options require --validate")
    try:
        with MtnCloudClient() as cloud:
            if args.validate:
                checked = cloud.backups.validate_create(
                    BackupInstanceCreate(
                        name=f"sdk-preflight-{uuid4().hex}",
                        instance_id=args.instance_id,
                        container_id=args.container_id,
                        backup_type=args.backup_type,
                    )
                )
                print(
                    {
                        "success": checked.success,
                        "error_count": len(checked.errors),
                        "offered_type_codes": [item.code for item in checked.backup_types]
                        if checked.backup_types is not None
                        else None,
                    }
                )
                return 0 if checked.success and not checked.errors else 1
            for item in cloud.backups.list_all_types():
                print(
                    {
                        "id": item.id,
                        "code": item.code,
                        "active": item.active,
                        "restore_existing_enabled": item.restore_existing_enabled,
                        "restore_new_enabled": item.restore_new_enabled,
                    }
                )
    except (MtnCloudError, ValueError) as exc:
        print(f"Backup discovery failed: {type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
